"""HTTP layer: lead webhook, JSON API and the outreach desk UI."""

from __future__ import annotations

import logging
import secrets
from pathlib import Path
from typing import Annotated

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    FastAPI,
    Form,
    Header,
    HTTPException,
    Request,
)
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
from sqlmodel import col, func, select

from ..config import Settings, get_settings
from ..drafting import MAX_WORDS
from ..schemas import LeadIn
from ..service import InvalidDecision, LeadService
from ..store import LeadRecord, Stage

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
TIER_ORDER = {"hot": 0, "warm": 1, "cold": 2, "disqualified": 3}


def svc(request: Request) -> LeadService:
    return request.app.state.service


# ------------------------------------------------------------------ webhook + API
api = APIRouter(tags=["leads"])


def check_webhook_secret(
    request: Request, x_webhook_secret: Annotated[str | None, Header()] = None
):
    expected = svc(request).settings.webhook_secret
    if expected and not (x_webhook_secret and secrets.compare_digest(x_webhook_secret, expected)):
        raise HTTPException(401, "Invalid or missing X-Webhook-Secret")


class Accepted(BaseModel):
    id: int
    duplicate: bool
    status_url: str


@api.post("/webhooks/lead", status_code=202, response_model=Accepted,
          dependencies=[Depends(check_webhook_secret)])  # fmt: skip
def receive_lead(request: Request, lead: LeadIn, background: BackgroundTasks):
    """Accept an enquiry from a website form, Typeform, n8n, Zapier, etc. The agent runs in
    the background; warm and hot leads then wait for approval in the outreach desk."""
    rec, created = svc(request).create(lead)
    if created:
        background.add_task(svc(request).run, rec.id)
    return Accepted(id=rec.id, duplicate=not created, status_url=f"/api/leads/{rec.id}")


class LeadOut(BaseModel):
    id: int
    name: str
    email: str
    company: str | None
    stage: str
    tier: str | None
    score: int | None
    qualification: dict | None
    signals: dict | None
    enrichment: dict | None
    draft: dict | None
    draft_problems: list[str]
    sent: dict | None
    follow_up_at: str | None
    error: str | None

    @classmethod
    def of(cls, r: LeadRecord) -> LeadOut:
        return cls(id=r.id, name=r.name, email=r.email, company=r.company, stage=r.stage,
                   tier=r.tier, score=r.score, qualification=r.j("qualification_json"),
                   signals=r.j("signals_json"), enrichment=r.j("enrichment_json"),
                   draft=r.j("draft_json"), draft_problems=r.j("draft_problems_json") or [],
                   sent=r.j("sent_json"),
                   follow_up_at=r.follow_up_at.isoformat() if r.follow_up_at else None,
                   error=r.error)  # fmt: skip


class DecisionIn(BaseModel):
    action: str  # approve | edit | reject
    subject: str | None = None
    body: str | None = None
    reason: str | None = None


def require_user(request: Request, creds: Annotated[HTTPBasicCredentials, Depends(HTTPBasic())]):
    s = svc(request).settings
    if not (secrets.compare_digest(creds.username.encode(), s.admin_username.encode())
            and secrets.compare_digest(creds.password.encode(), s.admin_password.encode())):  # fmt: skip
        raise HTTPException(401, "Unauthorized", headers={"WWW-Authenticate": "Basic"})


@api.get("/api/leads", response_model=list[LeadOut], dependencies=[Depends(require_user)])
def list_leads(request: Request, stage: Stage | None = None, limit: int = 100):
    with svc(request).sessions() as s:
        q = select(LeadRecord).order_by(col(LeadRecord.id).desc()).limit(min(limit, 500))
        if stage:
            q = q.where(LeadRecord.stage == stage)
        return [LeadOut.of(r) for r in s.exec(q)]


@api.get("/api/leads/{lead_id}", response_model=LeadOut, dependencies=[Depends(require_user)])
def get_lead(request: Request, lead_id: int):
    try:
        return LeadOut.of(svc(request).get(lead_id))
    except KeyError as exc:
        raise HTTPException(404, "Lead not found") from exc


@api.post("/api/leads/{lead_id}/decision", response_model=LeadOut,
          dependencies=[Depends(require_user)])  # fmt: skip
def decide(request: Request, lead_id: int, body: DecisionIn):
    """Resume a paused run: approve the draft, send an edited version, or reject."""
    try:
        rec = svc(request).decide(lead_id, body.action, subject=body.subject, body=body.body,
                                  reason=body.reason)  # fmt: skip
    except KeyError as exc:
        raise HTTPException(404, "Lead not found") from exc
    except InvalidDecision as exc:
        raise HTTPException(409, str(exc)) from exc
    return LeadOut.of(rec)


# ------------------------------------------------------------------------ desk UI
desk = APIRouter(prefix="/desk", dependencies=[Depends(require_user)], include_in_schema=False)


def _counts(s) -> dict:
    return dict(s.exec(select(LeadRecord.stage, func.count()).group_by(LeadRecord.stage)).all())


def _waiting(s) -> list[LeadRecord]:
    rows = list(s.exec(select(LeadRecord).where(LeadRecord.stage == Stage.AWAITING_APPROVAL)))
    return sorted(rows, key=lambda r: (TIER_ORDER.get(r.tier, 9), -(r.score or 0), r.id))


@desk.get("", response_class=HTMLResponse)
def desk_home(request: Request):
    with svc(request).sessions() as s:
        waiting = _waiting(s)
        counts = _counts(s)
    if waiting:
        return RedirectResponse(f"/desk/leads/{waiting[0].id}", status_code=303)
    return templates.TemplateResponse(request, "empty.html", {"counts": counts, "nav": "desk"})


@desk.get("/leads/{lead_id}", response_class=HTMLResponse)
def desk_lead(request: Request, lead_id: int, error: str | None = None):
    service = svc(request)
    try:
        rec = service.get(lead_id)
    except KeyError as exc:
        raise HTTPException(404) from exc
    with service.sessions() as s:
        waiting = _waiting(s)
        counts = _counts(s)
    ids = [r.id for r in waiting]
    pos = ids.index(rec.id) if rec.id in ids else None
    return templates.TemplateResponse(
        request, "lead.html",
        {"r": rec, "lead": rec.j("lead_json"), "q": rec.j("qualification_json"),
         "sig": rec.j("signals_json"), "enr": rec.j("enrichment_json"),
         "draft": rec.j("sent_json") or rec.j("draft_json"), "problems": rec.j("draft_problems_json") or [],
         "counts": counts, "waiting": waiting, "pos": pos,
         "next_id": ids[pos + 1] if pos is not None and pos + 1 < len(ids) else None,
         "prev_id": ids[pos - 1] if pos else None, "max_words": MAX_WORDS,
         "tiers": service.deps.icp.config["tiers"], "error": error, "nav": "desk"},
    )  # fmt: skip


@desk.post("/leads/{lead_id}/decision")
def desk_decide(
    request: Request,
    lead_id: int,
    action: Annotated[str, Form()],
    subject: Annotated[str, Form()] = "",
    body: Annotated[str, Form()] = "",
    reason: Annotated[str, Form()] = "",
):
    service = svc(request)
    rec = service.get(lead_id)
    if action == "approve":
        draft = rec.j("draft_json") or {}
        body = body.replace("\r\n", "\n")
        if subject.strip() != draft.get("subject") or body.strip() != draft.get("body", "").strip():
            action = "edit"  # the person changed the text: send their version
    try:
        service.decide(lead_id, action, subject=subject.strip() or None,
                       body=body.strip() or None, reason=reason or None)  # fmt: skip
    except InvalidDecision as exc:
        return desk_lead(request, lead_id, error=str(exc))
    with service.sessions() as s:
        waiting = _waiting(s)
    return RedirectResponse(f"/desk/leads/{waiting[0].id}" if waiting else "/desk", status_code=303)


@desk.get("/all", response_class=HTMLResponse)
def all_leads(request: Request, stage: str | None = None):
    with svc(request).sessions() as s:
        q = select(LeadRecord).order_by(col(LeadRecord.id).desc()).limit(300)
        if stage:
            q = q.where(LeadRecord.stage == stage)
        rows = list(s.exec(q))
        counts = _counts(s)
    return templates.TemplateResponse(request, "all.html",
                                      {"rows": rows, "counts": counts, "stage": stage, "nav": "all"})  # fmt: skip


@desk.get("/new", response_class=HTMLResponse)
def new_lead_form(request: Request):
    with svc(request).sessions() as s:
        counts = _counts(s)
    return templates.TemplateResponse(request, "new.html", {"counts": counts, "nav": "new"})


@desk.post("/new")
def new_lead(
    request: Request,
    name: Annotated[str, Form()],
    email: Annotated[str, Form()],
    message: Annotated[str, Form()],
    company: Annotated[str, Form()] = "",
    job_title: Annotated[str, Form()] = "",
):
    lead = LeadIn(name=name, email=email, message=message, company=company or None,
                  job_title=job_title or None, source="manual")  # fmt: skip
    rec, _ = svc(request).submit(lead)
    return RedirectResponse(f"/desk/leads/{rec.id}", status_code=303)


def create_app(settings: Settings | None = None, service: LeadService | None = None) -> FastAPI:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    settings = settings or get_settings()
    app = FastAPI(title="Lead Qualification Agent", version="0.1.0",
                  description="Qualify inbound leads, draft outreach, approve before sending.")  # fmt: skip
    app.state.service = service or LeadService(settings)
    app.include_router(api)
    app.include_router(desk)

    @app.get("/", include_in_schema=False)
    def root():
        return RedirectResponse("/desk")

    @app.get("/health", tags=["meta"])
    def health():
        d = app.state.service.deps
        return {"status": "ok", "extractor": d.extractor.name, "writer": d.writer.name,
                "mailer": app.state.service.mailer.name, "crm": app.state.service.crm.name}  # fmt: skip

    return app
