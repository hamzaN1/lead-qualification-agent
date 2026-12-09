"""Side effects after approval: send the email, update the CRM, schedule a follow-up.

These only run after a human approved the draft (the graph's interrupt), and each is an
interface so they can be swapped: console/SMTP mail, local/HubSpot CRM.
"""

from __future__ import annotations

import logging
import smtplib
from datetime import datetime, time, timedelta
from email.message import EmailMessage
from typing import Protocol

import httpx

log = logging.getLogger(__name__)


def assessment_slots(now: datetime, count: int = 3) -> list[datetime]:
    """Next working-day slots (UAE work week Mon-Fri), alternating morning and afternoon,
    starting the next working day so sales has time to prepare."""
    slots, day, hours = [], now.date(), [time(10, 0), time(14, 0)]
    while len(slots) < count:
        day += timedelta(days=1)
        if day.weekday() >= 5:  # Saturday, Sunday
            continue
        slots.append(datetime.combine(day, hours[len(slots) % 2]))
    return slots


def follow_up_date(now: datetime, tier: str) -> datetime:
    days = 2 if tier == "hot" else 5
    d = now
    while days:
        d += timedelta(days=1)
        if d.weekday() < 5:
            days -= 1
    return d.replace(hour=9, minute=0, second=0, microsecond=0)


class Mailer(Protocol):
    name: str

    def send(self, to: str, subject: str, body: str) -> str: ...


class OutboxMailer:
    """Keeps sent mail in memory/logs: for local runs, demos and tests."""

    name = "outbox"

    def __init__(self):
        self.sent: list[dict] = []

    def send(self, to: str, subject: str, body: str) -> str:
        self.sent.append({"to": to, "subject": subject, "body": body})
        log.info("[outbox] to=%s subject=%s", to, subject)
        return f"outbox-{len(self.sent)}"


class SMTPMailer:
    name = "smtp"

    def __init__(self, host: str, port: int, user: str, password: str, sender: str):
        self.host, self.port, self.user, self.password, self.sender = (
            host,
            port,
            user,
            password,
            sender,
        )

    def send(self, to: str, subject: str, body: str) -> str:
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = self.sender, to, subject
        msg.set_content(body)
        with smtplib.SMTP(self.host, self.port, timeout=20) as s:
            s.starttls()
            if self.user:
                s.login(self.user, self.password)
            s.send_message(msg)
        return msg.get("Message-ID", "sent")


class CRM(Protocol):
    name: str

    def sync(self, lead: dict, stage: str, note: str, follow_up: datetime | None) -> None: ...


class NullCRM:
    """The app's own database is the CRM of record; this is for external mirrors."""

    name = "none"

    def sync(self, lead, stage, note, follow_up) -> None:
        return None


class HubSpotCRM:
    """Upserts the contact by email and logs a note. Needs a private-app token with
    crm.objects.contacts.write and notes scopes."""

    name = "hubspot"
    base = "https://api.hubapi.com"

    def __init__(self, token: str, client: httpx.Client | None = None):
        self.client = client or httpx.Client(
            timeout=15, headers={"Authorization": f"Bearer {token}"}
        )

    def sync(self, lead: dict, stage: str, note: str, follow_up: datetime | None) -> None:
        first, _, last = lead["name"].partition(" ")
        props = {"email": lead["email"], "firstname": first, "lastname": last,
                 "company": lead.get("company") or "", "jobtitle": lead.get("job_title") or "",
                 "lifecyclestage": "salesqualifiedlead" if stage != "nurture" else "lead"}  # fmt: skip
        r = self.client.post(
            f"{self.base}/crm/v3/objects/contacts/batch/upsert",
            json={"inputs": [{"id": lead["email"], "idProperty": "email", "properties": props}]},
        )
        r.raise_for_status()
        contact_id = r.json()["results"][0]["id"]
        body = note + (f"\nFollow up: {follow_up:%Y-%m-%d}" if follow_up else "")
        self.client.post(
            f"{self.base}/crm/v3/objects/notes",
            json={
                "properties": {"hs_note_body": body,
                               "hs_timestamp": datetime.now().isoformat(timespec="seconds")},
                "associations": [{"to": {"id": contact_id},
                                  "types": [{"associationCategory": "HUBSPOT_DEFINED",
                                             "associationTypeId": 202}]}],
            },
        ).raise_for_status()  # fmt: skip
