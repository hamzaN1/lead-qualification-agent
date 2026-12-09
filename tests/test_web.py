from fastapi.testclient import TestClient

from leadflow.web.app import create_app

from .conftest import COLD, HOT, WARM

AUTH = ("admin", "pw")


def test_webhook_runs_the_agent_in_the_background(client, service):
    resp = client.post("/webhooks/lead", json=HOT.model_dump())
    assert resp.status_code == 202
    lead_id = resp.json()["id"]
    body = client.get(f"/api/leads/{lead_id}", auth=AUTH).json()
    assert body["stage"] == "awaiting_approval" and body["tier"] == "hot"
    assert body["qualification"]["score"] == sum(
        line["points"] for line in body["qualification"]["lines"]
    )


def test_webhook_rejects_bad_payloads_and_checks_secret(settings, service):
    settings.webhook_secret = "s"
    c = TestClient(create_app(settings, service))
    assert c.post("/webhooks/lead", json=HOT.model_dump()).status_code == 401
    ok = c.post("/webhooks/lead", json=HOT.model_dump(), headers={"X-Webhook-Secret": "s"})
    assert ok.status_code == 202
    bad = c.post("/webhooks/lead", json={"name": "x", "email": "not-an-email", "message": "hi"},
                 headers={"X-Webhook-Secret": "s"})  # fmt: skip
    assert bad.status_code == 422


def test_api_decision(client):
    lead_id = client.post("/webhooks/lead", json=WARM.model_dump()).json()["id"]
    resp = client.post(f"/api/leads/{lead_id}/decision", auth=AUTH, json={"action": "approve"})
    assert resp.status_code == 200 and resp.json()["stage"] == "sent"
    again = client.post(f"/api/leads/{lead_id}/decision", auth=AUTH, json={"action": "approve"})
    assert again.status_code == 409


def test_desk_opens_the_hottest_lead_first(client):
    client.post("/webhooks/lead", json=WARM.model_dump())
    client.post("/webhooks/lead", json=HOT.model_dump())
    page = client.get("/desk", auth=AUTH)
    assert page.status_code == 200 and "Hassan Al Mansoori" in page.text
    assert "1 of 2 to approve" in page.text
    assert "Monthly electricity bill" in page.text and "+30" in page.text


def test_desk_edit_then_send(client, service):
    lead_id = client.post("/webhooks/lead", json=HOT.model_dump()).json()["id"]
    draft = service.get(lead_id).j("draft_json")
    edited = draft["body"].replace("Best regards", "Speak soon")
    resp = client.post(f"/desk/leads/{lead_id}/decision", auth=AUTH,
                       data={"action": "approve", "subject": draft["subject"], "body": edited})  # fmt: skip
    assert resp.status_code == 200
    rec = service.get(lead_id)
    assert rec.stage == "sent" and rec.edited_by_human
    assert "Speak soon" in service.mailer.sent[0]["body"]


def test_add_lead_by_hand_and_list(client):
    resp = client.post("/desk/new", auth=AUTH, data=COLD.model_dump(exclude_none=True))
    assert resp.status_code == 200 and "nurture list" in resp.text
    assert "Tom" in client.get("/desk/all", auth=AUTH).text


def test_desk_requires_login(client):
    assert client.get("/desk").status_code == 401
