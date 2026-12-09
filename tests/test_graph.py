from datetime import datetime

import httpx
import pytest

from leadflow.delivery import HubSpotCRM, assessment_slots, follow_up_date
from leadflow.drafting import DraftContext, check_draft
from leadflow.schemas import Draft, Enrichment, LeadIn, Qualification, Signals
from leadflow.service import InvalidDecision
from leadflow.store import Stage

from .conftest import COLD, HOT, NOW, VILLA, WARM, ScriptedWriter, make_service


def test_hot_lead_pauses_for_approval_then_sends(service):
    rec, created = service.submit(HOT)
    assert created and rec.stage == Stage.AWAITING_APPROVAL and rec.tier == "hot"
    assert service.mailer.sent == []  # nothing goes out without a human
    draft = rec.j("draft_json")
    assert "Thursday 10 December at 10:00" in draft["body"]  # proposed slots
    assert rec.j("draft_problems_json") == []

    rec = service.decide(rec.id, "approve")
    assert rec.stage == Stage.SENT and not rec.edited_by_human
    assert service.mailer.sent[0]["to"] == HOT.email
    assert rec.follow_up_at == datetime(2026, 12, 11, 9, 0)  # 2 working days


def test_human_edit_is_what_gets_sent(service):
    rec, _ = service.submit(WARM)
    assert rec.tier == "warm"
    rec = service.decide(rec.id, "edit", subject="Your Reem Island roof", body="Hi John, ...")
    assert service.mailer.sent[0]["subject"] == "Your Reem Island roof"
    assert rec.edited_by_human and rec.j("sent_json")["body"] == "Hi John, ..."


def test_reject_sends_nothing(service):
    rec, _ = service.submit(WARM)
    rec = service.decide(rec.id, "reject", reason="Already talking to them")
    assert rec.stage == Stage.REJECTED and rec.reject_reason == "Already talking to them"
    assert service.mailer.sent == []


def test_cold_and_disqualified_leads_never_get_a_draft(service):
    cold, _ = service.submit(COLD)
    villa, _ = service.submit(VILLA)
    assert (cold.stage, cold.tier) == (Stage.NURTURE, "cold") and cold.draft_json is None
    assert (villa.stage, villa.tier) == (Stage.DISQUALIFIED, "disqualified")


def test_parallel_enrich_and_extract_both_reach_scoring(service):
    rec, _ = service.submit(HOT)
    assert rec.j("enrichment_json")["company_match"] == "Gulf Star Trading LLC"
    assert rec.j("signals_json")["monthly_bill_aed"] == 64000


def test_failed_checks_trigger_rewrites(settings):
    bad = Draft(
        subject="Re: solar", body="Hi Hassan, we guarantee 70% savings at AED 1,999 per kWp."
    )
    good_body = ("Hi Hassan,\n\nThanks for contacting us about Gulf Star's warehouse. Could we visit "
                 "on Thursday 10 December at 10:00? Book here: https://cal.example.com/sahel-solar/"
                 "site-assessment\n\nRania")  # fmt: skip
    writer = ScriptedWriter(bad, Draft(subject="Solar for Gulf Star", body=good_body))
    service = make_service(settings, writer=writer)
    rec, _ = service.submit(HOT)
    assert rec.rewrites == 1 and rec.j("draft_problems_json") == []
    feedback = writer.feedback[1]
    assert any("guarantee" in f for f in feedback) and any("AED 1,999" in f for f in feedback)
    assert any("70%" in f for f in feedback) and any("reply or forward" in f for f in feedback)
    assert rec.prompt_tokens == 200  # both writer calls accounted for


def test_rewrites_are_capped_and_problems_reach_the_human(settings):
    bad = Draft(subject="Solar", body="We guarantee results.")
    service = make_service(settings, writer=ScriptedWriter(bad))
    rec, _ = service.submit(HOT)
    assert rec.stage == Stage.AWAITING_APPROVAL and rec.rewrites == settings.max_rewrites
    assert any("guarantee" in p for p in rec.j("draft_problems_json"))


def test_pending_approval_survives_a_restart(settings, tmp_path):
    settings.database_url = f"sqlite:///{tmp_path / 'app.db'}"
    first = make_service(settings)
    rec, _ = first.submit(HOT)
    del first  # "restart": a brand-new service reads the same checkpoint and database

    second = make_service(settings)
    rec = second.decide(rec.id, "approve")
    assert rec.stage == Stage.SENT and second.mailer.sent[0]["to"] == HOT.email


def test_decisions_are_validated(service):
    rec, _ = service.submit(COLD)
    with pytest.raises(InvalidDecision):
        service.decide(rec.id, "approve")  # not awaiting approval
    hot, _ = service.submit(HOT)
    with pytest.raises(InvalidDecision):
        service.decide(hot.id, "edit", subject="only a subject")
    with pytest.raises(InvalidDecision):
        service.decide(hot.id, "launch")


def test_resubmitting_the_same_lead_is_ignored(service):
    first, created = service.submit(HOT)
    again, created_again = service.submit(HOT)
    assert created and not created_again and again.id == first.id


def test_a_crashing_node_marks_the_lead_failed(settings):
    class Boom:
        name = "boom"

        def extract(self, lead):
            raise TimeoutError("model timed out")

    service = make_service(settings, extractor=Boom())
    rec, _ = service.submit(HOT)
    assert rec.stage == Stage.FAILED and "timed out" in rec.error


def test_slots_skip_the_weekend_and_follow_ups_count_working_days():
    fri = datetime(2026, 12, 11, 16, 0)
    assert [s.weekday() for s in assessment_slots(fri)] == [0, 1, 2]  # Mon, Tue, Wed
    assert follow_up_date(fri, "warm") == datetime(2026, 12, 18, 9, 0)


def test_checker_catches_unpublished_numbers_and_missing_cta():
    q = Qualification(tier="warm", score=50, lines=[])
    s = Signals(emirate="Dubai", property_type="office", ownership="owner", monthly_bill_aed=None,
                roof_area_sqm=None, timeline="unknown", decision_role="unknown", is_relevant=True,
                questions=[], summary="")  # fmt: skip
    ctx = DraftContext(LeadIn(name="Ana Silva", email="a@b.ae", company="Acme", message="x"), s,
                       Enrichment(), q, [], "Rania", "Sales", "https://book.example",
                       "Typical payback is 4 to 6 years. From AED 2,400 per kWp. 25% to 40%.")  # fmt: skip
    ok = Draft(subject="Solar for Acme", body="Hi Ana, Acme could cover 25% to 40%... free site "
               "assessment: https://book.example")  # fmt: skip
    assert check_draft(ok, ctx) == []
    bad = Draft(subject="Solar", body="Hello, Acme saves 60% from AED 1,500 per kWp.")
    problems = " | ".join(check_draft(bad, ctx))
    for expected in ("greet Ana", "60%", "AED 1,500", "site assessment", "booking link"):
        assert expected in problems


def test_hubspot_upsert_and_note():
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append((req.url.path, req.headers["Authorization"]))
        if req.url.path.endswith("batch/upsert"):
            return httpx.Response(200, json={"results": [{"id": "901"}]})
        return httpx.Response(201, json={"id": "n1"})

    crm = HubSpotCRM("tok", client=httpx.Client(transport=httpx.MockTransport(handler),
                                                headers={"Authorization": "Bearer tok"}))  # fmt: skip
    crm.sync({"name": "Ana Silva", "email": "a@b.ae"}, "contacted", "Warm lead", NOW)
    assert [c[0] for c in calls] == [
        "/crm/v3/objects/contacts/batch/upsert",
        "/crm/v3/objects/notes",
    ]
