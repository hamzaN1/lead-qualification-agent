from __future__ import annotations

from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from leadflow.config import Settings
from leadflow.delivery import OutboxMailer
from leadflow.drafting import TemplateWriter
from leadflow.extract import RuleExtractor
from leadflow.llm import Usage
from leadflow.schemas import Draft, LeadIn
from leadflow.service import LeadService
from leadflow.web.app import create_app

NOW = datetime(2026, 12, 9, 9, 0)  # Wednesday

HOT = LeadIn(
    name="Hassan Al Mansoori", email="hassan@gulfstar-trading.ae", company="Gulf Star Trading LLC",
    job_title="Managing Director", source="website_form",
    message="Need solar on our Jebel Ali warehouse ASAP. DEWA bills hit AED 64,000 last month. "
    "The roof is 4,200 m2 and we own the building. What is the payback?",
)  # fmt: skip
WARM = LeadIn(
    name="John Peters", email="john.peters@harborview.ae", company="Harbor View Properties LLC",
    job_title="Asset Manager", message="We own an office building on Reem Island with about "
    "1,200 sqm of flat roof. ADDC bill is roughly AED 45,000 a month. Exploring options.",
)  # fmt: skip
COLD = LeadIn(
    name="Tom", email="tom1984@outlook.com", message="Interested in solar. Please send info."
)
VILLA = LeadIn(
    name="Sara", email="sara.k@gmail.com", message="How much for solar on my villa in Dubai?"
)


class ScriptedWriter:
    """Returns the given drafts in order, then repeats the last one."""

    name = "scripted"

    def __init__(self, *drafts: Draft):
        self.drafts = list(drafts)
        self.feedback: list = []

    def write(self, ctx, feedback=None, previous=None):
        self.feedback.append(feedback)
        d = self.drafts.pop(0) if len(self.drafts) > 1 else self.drafts[0]
        return d, Usage(100, 50)


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        _env_file=None,
        database_url="sqlite://",
        checkpoint_path=str(tmp_path / "cp.sqlite"),
        openai_api_key="",
        extractor="rules",
        writer="template",
        admin_username="admin",
        admin_password="pw",
        webhook_secret="",
    )


def make_service(settings, **kw) -> LeadService:
    kw.setdefault("extractor", RuleExtractor())
    kw.setdefault("writer", TemplateWriter())
    kw.setdefault("mailer", OutboxMailer())
    return LeadService(settings, now=lambda: NOW, **kw)


@pytest.fixture
def service(settings) -> LeadService:
    return make_service(settings)


@pytest.fixture
def client(settings, service) -> TestClient:
    return TestClient(create_app(settings, service))
