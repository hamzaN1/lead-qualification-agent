"""The lead pipeline as a LangGraph state machine.

    START ─┬─ enrich ──┐
           └─ extract ─┴─ score ─┬─ disqualified ─────────────────────────────┐
                                 ├─ cold ── nurture ──────────────────────────┤
                                 └─ warm/hot ── draft ⟲ (rewrite on failed     │
                                                 checks, max N)                │
                                                  └─ review (interrupt: human) │
                                                      ├─ approve/edit ── send ─┤
                                                      └─ reject ── close ──────┴─ END

* enrich and extract run in parallel (no dependency between them).
* draft loops back to itself while the deterministic checker finds problems.
* review calls `interrupt()`: the run pauses, its state is checkpointed, and it resumes
  when a person approves, edits or rejects, minutes or days later, even after a restart.
"""

from __future__ import annotations

import json
import operator
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from .delivery import CRM, Mailer, assessment_slots, follow_up_date
from .directory import CompanyDirectory
from .drafting import DraftContext, Writer, check_draft
from .extract import Extractor
from .icp import ICP
from .schemas import Draft, Enrichment, LeadIn, Qualification, Signals
from .store import LeadRecord, Stage, utcnow


class LeadState(TypedDict, total=False):
    record_id: int
    lead: dict
    enrichment: dict
    signals: dict
    qualification: dict
    slots: list[str]
    draft: dict
    problems: list[str]
    rewrites: int
    decision: dict
    usage: Annotated[list[dict], operator.add]  # parallel nodes both append


@dataclass
class Deps:
    extractor: Extractor
    writer: Writer
    directory: CompanyDirectory
    icp: ICP
    mailer: Mailer
    crm: CRM
    sessions: Callable
    now: Callable[[], datetime]
    offer: str
    sender_name: str
    sender_title: str
    booking_link: str
    max_rewrites: int = 2


def build_graph(d: Deps, checkpointer: Any):
    def update(state: LeadState, **fields) -> None:
        with d.sessions() as s:
            rec = s.get(LeadRecord, state["record_id"])
            for k, v in fields.items():
                setattr(rec, k, v)
            s.add(rec)
            s.commit()

    def lead_of(state) -> LeadIn:
        return LeadIn(**state["lead"])

    # ---------------------------------------------------------------- nodes
    def enrich(state: LeadState) -> dict:
        e = d.directory.enrich(lead_of(state))
        return {"enrichment": e.model_dump()}

    def extract(state: LeadState) -> dict:
        signals, usage = d.extractor.extract(lead_of(state))
        return {"signals": signals.model_dump(), "usage": [vars(usage)]}

    def score(state: LeadState) -> dict:
        signals, enrichment = Signals(**state["signals"]), Enrichment(**state["enrichment"])
        if signals.emirate is None and enrichment.emirate:
            signals = signals.model_copy(update={"emirate": enrichment.emirate})
        q = d.icp.score(signals, enrichment)
        update(state, tier=q.tier, score=q.score, signals_json=signals.model_dump_json(),
               enrichment_json=enrichment.model_dump_json(),
               qualification_json=q.model_dump_json(), extractor=d.extractor.name)  # fmt: skip
        slots = [s.isoformat() for s in assessment_slots(d.now())] if q.tier == "hot" else []
        return {"signals": signals.model_dump(), "qualification": q.model_dump(), "slots": slots}

    def context(state: LeadState) -> DraftContext:
        return DraftContext(
            lead=lead_of(state), signals=Signals(**state["signals"]),
            enrichment=Enrichment(**state["enrichment"]),
            qualification=Qualification(**state["qualification"]),
            slots=[datetime.fromisoformat(s) for s in state.get("slots", [])],
            sender_name=d.sender_name, sender_title=d.sender_title,
            booking_link=d.booking_link, offer=d.offer,
        )  # fmt: skip

    def draft(state: LeadState) -> dict:
        ctx = context(state)
        previous = Draft(**state["draft"]) if state.get("draft") else None
        feedback = state.get("problems") or None
        new, usage = d.writer.write(ctx, feedback=feedback, previous=previous)
        rewrites = state.get("rewrites", 0) + (1 if previous else 0)
        return {"draft": new.model_dump(), "problems": check_draft(new, ctx),
                "rewrites": rewrites, "usage": [vars(usage)]}  # fmt: skip

    def review(state: LeadState) -> dict:
        update(state, stage=Stage.AWAITING_APPROVAL, draft_json=json.dumps(state["draft"]),
               draft_problems_json=json.dumps(state["problems"]),
               rewrites=state.get("rewrites", 0), writer=d.writer.name,
               **_usage_totals(state))  # fmt: skip
        # Pause here until a person decides. The payload is what the UI shows.
        decision = interrupt({"draft": state["draft"], "problems": state["problems"],
                              "qualification": state["qualification"]})  # fmt: skip
        return {"decision": decision}

    def send(state: LeadState) -> dict:
        dec, lead, tier = state["decision"], state["lead"], state["qualification"]["tier"]
        final = Draft(subject=dec.get("subject") or state["draft"]["subject"],
                      body=dec.get("body") or state["draft"]["body"])  # fmt: skip
        edited = final.model_dump() != state["draft"]
        d.mailer.send(lead["email"], final.subject, final.body)
        follow = follow_up_date(d.now(), tier)
        stage = "meeting_proposed" if tier == "hot" else "contacted"
        d.crm.sync(lead, stage, f"{tier.title()} lead, score {state['qualification']['score']}. "
                   f"Sent: {final.subject}", follow)  # fmt: skip
        update(state, stage=Stage.SENT, sent_json=final.model_dump_json(),
               edited_by_human=edited, follow_up_at=follow, decided_at=utcnow())  # fmt: skip
        return {}

    def nurture(state: LeadState) -> dict:
        d.crm.sync(state["lead"], "nurture", f"Cold lead, score {state['qualification']['score']}.",
                   None)  # fmt: skip
        update(state, stage=Stage.NURTURE, decided_at=utcnow(), **_usage_totals(state))
        return {}

    def disqualify(state: LeadState) -> dict:
        update(state, stage=Stage.DISQUALIFIED, decided_at=utcnow(), **_usage_totals(state))
        return {}

    def reject(state: LeadState) -> dict:
        update(state, stage=Stage.REJECTED, decided_at=utcnow(),
               reject_reason=state["decision"].get("reason") or "Rejected in review")  # fmt: skip
        return {}

    # -------------------------------------------------------------- routing
    def after_score(state: LeadState) -> str:
        tier = state["qualification"]["tier"]
        return {"disqualified": "disqualify", "cold": "nurture"}.get(tier, "draft")

    def after_draft(state: LeadState) -> str:
        if state["problems"] and state.get("rewrites", 0) < d.max_rewrites:
            return "draft"  # try again with the problems as feedback
        return "review"  # clean, or out of rewrites: a human sees the remaining problems

    def after_review(state: LeadState) -> str:
        return "reject" if state["decision"].get("action") == "reject" else "send"

    g = StateGraph(LeadState)
    for name, fn in [("enrich", enrich), ("extract", extract), ("score", score),
                     ("draft", draft), ("review", review), ("send", send),
                     ("nurture", nurture), ("disqualify", disqualify), ("reject", reject)]:  # fmt: skip
        g.add_node(name, fn)
    g.add_edge(START, "enrich")
    g.add_edge(START, "extract")
    g.add_edge(["enrich", "extract"], "score")  # waits for both
    g.add_conditional_edges("score", after_score, ["disqualify", "nurture", "draft"])
    g.add_conditional_edges("draft", after_draft, ["draft", "review"])
    g.add_conditional_edges("review", after_review, ["send", "reject"])
    for terminal in ("send", "nurture", "disqualify", "reject"):
        g.add_edge(terminal, END)
    return g.compile(checkpointer=checkpointer)


def _usage_totals(state: LeadState) -> dict:
    usage = state.get("usage", [])
    return {"prompt_tokens": sum(u.get("prompt_tokens", 0) for u in usage),
            "completion_tokens": sum(u.get("completion_tokens", 0) for u in usage)}  # fmt: skip
