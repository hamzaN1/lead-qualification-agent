"""Data contracts.

`Signals` is what the LLM extracts from a free-text enquiry. Every field is required but
may be "unknown"/null, which is what strict structured outputs need, so the model must
commit to an explicit "I don't know" rather than silently guessing.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, EmailStr, Field

Emirate = Literal[
    "Dubai", "Abu Dhabi", "Sharjah", "Ajman", "Ras Al Khaimah", "Umm Al Quwain", "Fujairah",
    "outside_uae",
]  # fmt: skip
PropertyType = Literal[
    "warehouse", "factory", "school", "hotel", "office", "retail", "residential_building",
    "residential_villa", "other",
]  # fmt: skip
Tier = Literal["hot", "warm", "cold", "disqualified"]

SIGNAL_FIELDS = [
    "emirate", "property_type", "ownership", "monthly_bill_aed", "roof_area_sqm", "timeline",
    "decision_role", "is_relevant",
]  # fmt: skip


class LeadIn(BaseModel):
    """An inbound enquiry, e.g. from a website form, WhatsApp or an n8n/Zapier webhook."""

    name: str = Field(min_length=1)
    email: EmailStr
    company: str | None = None
    job_title: str | None = None
    phone: str | None = None
    message: str = Field(min_length=1)
    source: str = "website_form"


class Signals(BaseModel):
    emirate: Emirate | None = Field(description="Where the building is. null if not stated.")
    property_type: PropertyType | None = Field(description="Kind of building. null if unclear.")
    ownership: Literal["owner", "tenant", "unknown"] = Field(
        description="Does the enquirer's company own the building?"
    )
    monthly_bill_aed: float | None = Field(
        description="Typical monthly electricity bill in AED. Convert yearly to monthly. null if not stated."
    )
    roof_area_sqm: float | None = Field(
        description="Usable roof area in square metres. null if not stated."
    )
    timeline: Literal["now", "this_quarter", "this_year", "exploring", "unknown"]
    decision_role: Literal["decision_maker", "influencer", "no_authority", "unknown"] = Field(
        description="decision_maker: owner, CEO, CFO, GM, MD, director. influencer: manager or engineer "
        "who recommends. no_authority: intern, student, or says they can't decide."
    )
    is_relevant: bool = Field(
        description="False for spam, job applications, vendors selling to us, or unrelated requests."
    )
    questions: list[str] = Field(description="Questions the enquirer asked, in their words.")
    summary: str = Field(description="One sentence: who they are and what they want.")


class Enrichment(BaseModel):
    company_match: str | None = None
    industry: str | None = None
    employees: int | None = None
    emirate: str | None = None
    facilities: str | None = None
    free_email: bool = False


class ScoreLine(BaseModel):
    factor: str
    value: str
    points: int


class Qualification(BaseModel):
    tier: Tier
    score: int
    lines: list[ScoreLine]
    reasons: list[str] = []  # why disqualified, if so


class Draft(BaseModel):
    subject: str = Field(description="Under 70 characters. No 'Re:' or 'Fwd:'.")
    body: str = Field(description="Plain-text email body, signed by the sales engineer.")
