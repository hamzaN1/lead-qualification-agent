"""Application service: start a lead's run, resume it with a human decision, wire deps."""

from __future__ import annotations

import logging
import sqlite3
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command
from sqlmodel import col, select

from .config import Settings
from .delivery import CRM, HubSpotCRM, Mailer, NullCRM, OutboxMailer, SMTPMailer
from .directory import CompanyDirectory
from .drafting import LLMWriter, TemplateWriter, Writer
from .extract import Extractor, LLMExtractor, RuleExtractor
from .graph import Deps, build_graph
from .icp import ICP
from .llm import LLM, OpenAILLM
from .schemas import LeadIn
from .store import LeadRecord, Stage, make_engine, sessions, utcnow

log = logging.getLogger(__name__)
DUPLICATE_WINDOW = timedelta(days=7)


class InvalidDecision(ValueError):
    pass


class LeadService:
    def __init__(
        self,
        settings: Settings,
        *,
        llm: LLM | None = None,
        extractor: Extractor | None = None,
        writer: Writer | None = None,
        mailer: Mailer | None = None,
        crm: CRM | None = None,
        now: Callable[[], datetime] | None = None,
        checkpointer=None,
    ):
        self.settings = settings
        self.engine = make_engine(settings.database_url)
        self.sessions = sessions(self.engine)
        tz = ZoneInfo(settings.timezone)
        self.now = now or (lambda: datetime.now(tz).replace(tzinfo=None, microsecond=0))

        if llm is None and settings.openai_api_key:
            llm = OpenAILLM(settings.openai_api_key, settings.openai_model)
        if extractor is None:
            extractor = (
                LLMExtractor(llm) if llm and settings.extractor == "openai" else RuleExtractor()
            )
        if writer is None:
            writer = LLMWriter(llm) if llm and settings.writer == "openai" else TemplateWriter()
        if llm is None and "openai" in (settings.extractor, settings.writer):
            log.warning("No OPENAI_API_KEY: using keyword rules and the template writer")

        self.mailer = mailer or (
            SMTPMailer(settings.smtp_host, settings.smtp_port, settings.smtp_user,
                       settings.smtp_password, settings.mail_from)
            if settings.smtp_host else OutboxMailer()
        )  # fmt: skip
        self.crm = crm or (
            HubSpotCRM(settings.hubspot_token) if settings.hubspot_token else NullCRM()
        )

        if checkpointer is None:
            if settings.database_url == "sqlite://":
                checkpointer = InMemorySaver()
            else:
                Path(settings.checkpoint_path).parent.mkdir(parents=True, exist_ok=True)
                conn = sqlite3.connect(settings.checkpoint_path, check_same_thread=False)
                checkpointer = SqliteSaver(conn)
        self.deps = Deps(
            extractor=extractor,
            writer=writer,
            directory=CompanyDirectory.load(settings.companies_path),
            icp=ICP.load(settings.icp_path),
            mailer=self.mailer,
            crm=self.crm,
            sessions=self.sessions,
            now=self.now,
            offer=Path(settings.offer_path).read_text(encoding="utf-8"),
            sender_name=settings.sender_name,
            sender_title=settings.sender_title,
            booking_link=settings.booking_link,
            max_rewrites=settings.max_rewrites,
        )
        self.graph = build_graph(self.deps, checkpointer)

    # ---------------------------------------------------------------- intake
    def create(self, lead: LeadIn) -> tuple[LeadRecord, bool]:
        """Store a new lead. Returns (record, created). The same email within 7 days returns
        the existing lead, so double-submitted forms don't produce two emails."""
        with self.sessions() as s:
            recent = s.exec(
                select(LeadRecord)
                .where(LeadRecord.email == lead.email.lower(),
                       LeadRecord.created_at >= utcnow() - DUPLICATE_WINDOW,
                       LeadRecord.stage != Stage.FAILED)
                .order_by(col(LeadRecord.id).desc())
            ).first()  # fmt: skip
            if recent:
                return recent, False
            rec = LeadRecord(thread_id=uuid.uuid4().hex, email=lead.email.lower(), name=lead.name,
                             company=lead.company, source=lead.source,
                             lead_json=lead.model_dump_json())  # fmt: skip
            s.add(rec)
            s.commit()
            s.refresh(rec)
            return rec, True

    def run(self, record_id: int) -> LeadRecord:
        """Run a lead's graph until it finishes or pauses for approval."""
        rec = self.get(record_id)
        try:
            self.graph.invoke({"record_id": rec.id, "lead": rec.j("lead_json"), "rewrites": 0},
                              self._config(rec))  # fmt: skip
        except Exception as exc:  # noqa: BLE001 - one bad lead must not stop intake
            log.exception("lead %s failed", rec.id)
            self._fail(rec.id, exc)
        return self.get(record_id)

    def submit(self, lead: LeadIn) -> tuple[LeadRecord, bool]:
        rec, created = self.create(lead)
        return (self.run(rec.id) if created else rec), created

    # -------------------------------------------------------------- decision
    def decide(self, record_id: int, action: str, *, subject: str | None = None,
               body: str | None = None, reason: str | None = None) -> LeadRecord:  # fmt: skip
        if action not in ("approve", "edit", "reject"):
            raise InvalidDecision(f"Unknown action '{action}'")
        rec = self.get(record_id)
        if rec.stage != Stage.AWAITING_APPROVAL:
            raise InvalidDecision(f"This lead is '{rec.stage}', not awaiting approval.")
        if action == "edit" and not (subject and body):
            raise InvalidDecision("An edit needs both a subject and a body.")
        resume = {"action": action, "subject": subject, "body": body, "reason": reason}
        try:
            self.graph.invoke(Command(resume=resume), self._config(rec))
        except Exception as exc:  # noqa: BLE001
            log.exception("lead %s failed after decision", rec.id)
            self._fail(rec.id, exc)
        return self.get(record_id)

    def get(self, record_id: int) -> LeadRecord:
        with self.sessions() as s:
            rec = s.get(LeadRecord, record_id)
        if rec is None:
            raise KeyError(record_id)
        return rec

    def state(self, record_id: int) -> dict:
        """The graph's checkpointed state for a lead (for debugging and the API)."""
        return self.graph.get_state(self._config(self.get(record_id))).values

    def _config(self, rec: LeadRecord) -> dict:
        return {"configurable": {"thread_id": rec.thread_id}}

    def _fail(self, record_id: int, exc: Exception) -> None:
        with self.sessions() as s:
            rec = s.get(LeadRecord, record_id)
            rec.stage, rec.error = Stage.FAILED, f"{type(exc).__name__}: {exc}"
            s.add(rec)
            s.commit()
