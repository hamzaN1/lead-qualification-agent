"""Writing outreach drafts and checking them before a human sees them.

The checker is deterministic: it catches the mistakes that make AI-written sales email
dangerous (invented prices or percentages, promises we can't keep, a missing call to
action) and sends the draft back for a rewrite with the exact problems listed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from .llm import LLM, Usage
from .schemas import Draft, Enrichment, LeadIn, Qualification, Signals

FORBIDDEN = ["guarantee", "guaranteed", "risk-free", "risk free", "100%", "free installation",
             "no-brainer", "act now", "limited time"]  # fmt: skip
MAX_WORDS = 180


@dataclass
class DraftContext:
    lead: LeadIn
    signals: Signals
    enrichment: Enrichment
    qualification: Qualification
    slots: list[datetime]
    sender_name: str
    sender_title: str
    booking_link: str
    offer: str

    @property
    def first_name(self) -> str:
        return self.lead.name.split()[0]

    @property
    def company(self) -> str | None:
        return self.lead.company or self.enrichment.company_match

    def slot_labels(self) -> list[str]:
        return [f"{s:%A} {s.day} {s:%B} at {s:%H:%M}" for s in self.slots]


def check_draft(draft: Draft, ctx: DraftContext) -> list[str]:
    """Problems with a draft, in words a writer (human or model) can act on."""
    problems = []
    body, low = draft.body, draft.body.lower()
    words = len(body.split())
    if words > MAX_WORDS:
        problems.append(f"Too long: {words} words. Keep it under {MAX_WORDS}.")
    if len(draft.subject) > 70:
        problems.append("Subject is longer than 70 characters.")
    if re.match(r"\s*(re|fwd?)\s*:", draft.subject, re.I):
        problems.append("Subject pretends to be a reply or forward.")
    if ctx.first_name.lower() not in low:
        problems.append(f"Doesn't greet {ctx.first_name} by name.")
    if ctx.company and ctx.company.split()[0].lower() not in low:
        problems.append(f"Doesn't mention their company, {ctx.company}.")

    offer_low = ctx.offer.lower()
    for amount in re.findall(r"aed\s?[\d,]+(?:\.\d+)?", low):
        if amount.replace(" ", "") not in offer_low.replace(" ", ""):
            problems.append(f"Mentions {amount.upper()}, which isn't in our published pricing.")
    for pct in set(re.findall(r"\d+(?:\.\d+)?\s?%", body)):
        if pct.replace(" ", "") not in ctx.offer.replace(" ", ""):
            problems.append(f"Claims {pct}, which isn't a figure we publish.")
    for phrase in FORBIDDEN:
        if phrase in low:
            problems.append(f"Uses '{phrase}', which we can't promise.")

    tier = ctx.qualification.tier
    if tier == "hot" and not any(
        label.split(" at ")[0].split()[0].lower() in low for label in ctx.slot_labels()
    ):
        problems.append("Doesn't offer any of the proposed site-assessment times.")
    if tier == "warm" and "assessment" not in low:
        problems.append("Doesn't invite them to a free site assessment.")
    if ctx.booking_link not in body:
        problems.append("Missing the booking link.")
    return problems


WRITE_SYSTEM = """You write first-reply sales emails for Sahel Solar, a UAE commercial rooftop solar
installer. You are writing as {sender}, {title}.

Write like a competent engineer, not a marketer: specific, plain, warm, short.
- Under 150 words. Greet them by first name. Mention their company and building.
- Answer their questions only with facts from the OFFER below. Never invent prices, percentages,
  savings or timelines. If a question needs a site visit to answer, say so.
- Never use: guarantee, risk-free, 100%, act now, limited time.
- Hot leads: propose the given site-assessment times and include the booking link.
- Warm leads: offer a free site assessment and include the booking link; no pressure.
- Sign off with the sender's name and title. No placeholders like [Name].

OFFER:
{offer}
"""


class Writer(Protocol):
    name: str

    def write(self, ctx: DraftContext, feedback: list[str] | None = None,
              previous: Draft | None = None) -> tuple[Draft, Usage]: ...  # fmt: skip


def brief(ctx: DraftContext) -> str:
    s, e, q = ctx.signals, ctx.enrichment, ctx.qualification
    lines = [
        f"Lead: {ctx.lead.name}, {ctx.lead.job_title or 'title unknown'} at {ctx.company or 'unknown company'}",
        f"Tier: {q.tier} (score {q.score})",
        f"What they want: {s.summary}",
        f"Building: {s.property_type or 'unknown'} in {s.emirate or e.emirate or 'unknown emirate'}, "
        f"roof {s.roof_area_sqm or 'unknown'} sqm, bill AED {s.monthly_bill_aed or 'unknown'}/month",
        f"Their questions: {'; '.join(s.questions) or 'none'}",
        f"Original message: {ctx.lead.message}",
        f"Booking link: {ctx.booking_link}",
    ]
    if q.tier == "hot":
        lines.append("Propose these times: " + "; ".join(ctx.slot_labels()))
    if e.facilities:
        lines.append(f"Known about the company: {e.industry}, {e.facilities}")
    return "\n".join(lines)


class LLMWriter:
    def __init__(self, llm: LLM):
        self.llm = llm
        self.name = llm.name

    def write(self, ctx, feedback=None, previous=None) -> tuple[Draft, Usage]:
        system = WRITE_SYSTEM.format(
            sender=ctx.sender_name, title=ctx.sender_title, offer=ctx.offer
        )
        user = brief(ctx)
        if feedback and previous:
            user += (
                "\n\nYour previous draft:\nSubject: "
                + previous.subject
                + "\n\n"
                + previous.body
                + "\n\nAn automated check found these problems. Fix all of them:\n"
                + "\n".join(f"- {f}" for f in feedback)
            )
        return self.llm.structured(Draft, system, user)


class TemplateWriter:
    """Deterministic writer so the full flow runs without an API key."""

    name = "template"

    def write(self, ctx, feedback=None, previous=None) -> tuple[Draft, Usage]:
        s = ctx.signals
        where = f" in {s.emirate}" if s.emirate and s.emirate != "outside_uae" else ""
        building = (s.property_type or "building").replace("_", " ")
        company = ctx.company or "your company"
        if ctx.qualification.tier == "hot":
            times = "\n".join(f"- {label}" for label in ctx.slot_labels())
            ask = (f"Could one of our engineers visit for a site assessment? I can do:\n{times}\n\n"
                   f"Or pick another time here: {ctx.booking_link}")  # fmt: skip
        else:
            ask = ("When you're ready, we can do a free site assessment: an engineer checks the roof "
                   f"and your last 12 months of bills, and we send a proposal within 10 working days. "
                   f"You can book a time here: {ctx.booking_link}")  # fmt: skip
        body = (
            f"Hi {ctx.first_name},\n\nThanks for getting in touch about solar for {company}'s "
            f"{building}{where}. Commercial systems usually cover 25% to 40% of a building's daytime "
            f"consumption, with a typical payback of 4 to 6 years on a direct purchase. We also offer "
            f"a lease with no upfront cost for systems above 100 kWp.\n\n{ask}\n\n"
            f"Best regards,\n{ctx.sender_name}\n{ctx.sender_title}"
        )
        return Draft(subject=f"Solar for {company}"[:70], body=body), Usage()
