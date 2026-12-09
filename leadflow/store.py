"""Lead records for listing and reporting.

LangGraph's checkpointer holds the full state of each run (so a paused approval survives
a restart); this table is a queryable projection of it for the UI, API and CRM.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

from pydantic import NaiveDatetime
from sqlalchemy.pool import StaticPool
from sqlmodel import Field, Session, SQLModel, create_engine


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class Stage(StrEnum):
    PROCESSING = "processing"
    AWAITING_APPROVAL = "awaiting_approval"
    SENT = "sent"  # approved by a person and emailed
    NURTURE = "nurture"  # cold: newsletter / later
    DISQUALIFIED = "disqualified"
    REJECTED = "rejected"  # a person decided not to send
    FAILED = "failed"


class LeadRecord(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    thread_id: str = Field(index=True, unique=True)
    email: str = Field(index=True)
    name: str
    company: str | None = None
    source: str = "website_form"
    stage: str = Field(default=Stage.PROCESSING, index=True)
    tier: str | None = None
    score: int | None = None

    lead_json: str
    signals_json: str | None = None
    enrichment_json: str | None = None
    qualification_json: str | None = None
    draft_json: str | None = None  # latest machine draft
    sent_json: str | None = None  # what was actually sent (after human edits)
    draft_problems_json: str = "[]"
    rewrites: int = 0
    edited_by_human: bool = False
    reject_reason: str | None = None
    error: str | None = None

    extractor: str | None = None
    writer: str | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0

    follow_up_at: NaiveDatetime | None = None
    created_at: NaiveDatetime = Field(default_factory=utcnow)
    decided_at: NaiveDatetime | None = None

    def j(self, field: str):
        raw = getattr(self, field)
        return json.loads(raw) if raw else None


def make_engine(url: str):
    kwargs: dict = {}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
        if url in ("sqlite://", "sqlite:///:memory:"):
            kwargs["poolclass"] = StaticPool
        else:
            Path(url.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(url, **kwargs)
    SQLModel.metadata.create_all(engine)
    return engine


def sessions(engine):
    return lambda: Session(engine, expire_on_commit=False)
