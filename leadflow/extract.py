"""Signal extraction from an enquiry: LLM, or keyword rules as the offline baseline."""

from __future__ import annotations

import re
from typing import Protocol

from .llm import LLM, Usage
from .schemas import LeadIn, Signals

EXTRACT_SYSTEM = """You read inbound enquiries for Sahel Solar, a UAE company that installs rooftop
solar on commercial and industrial buildings. Extract facts for the sales team.

Rules:
- Only extract what the enquiry states or clearly implies. Unknown is a valid answer; never guess.
- monthly_bill_aed: the electricity bill per month in AED. "60k" = 60000. If a yearly figure
  is given, divide by 12. If another currency is given, leave null.
- roof_area_sqm: convert square feet to square metres (1 sq ft = 0.0929 sqm).
- ownership: "owner" only if they say they own the building/land or are the landlord/owners'
  association; "tenant" if they rent or lease the space.
- decision_role: use the job title and wording. Facilities or operations managers are usually
  influencers; owners, partners, CEO/CFO/COO, general/managing directors are decision makers.
- timeline: "now" = urgent or this month; "this_quarter" = within ~3 months.
- is_relevant is false for job applications, suppliers pitching to us, spam or unrelated requests.
- The enquiry may be in Arabic or mixed language; extract the same facts.
"""


class Extractor(Protocol):
    name: str

    def extract(self, lead: LeadIn) -> tuple[Signals, Usage]: ...


def lead_text(lead: LeadIn) -> str:
    return (
        f"Name: {lead.name}\nCompany: {lead.company or '-'}\nJob title: {lead.job_title or '-'}\n"
        f"Email: {lead.email}\nSource: {lead.source}\n\nMessage:\n{lead.message}"
    )


class LLMExtractor:
    def __init__(self, llm: LLM):
        self.llm = llm
        self.name = llm.name

    def extract(self, lead: LeadIn) -> tuple[Signals, Usage]:
        return self.llm.structured(Signals, EXTRACT_SYSTEM, lead_text(lead))


# ------------------------------------------------------------------- baseline
_EMIRATES = {
    "Dubai": [
        "dubai",
        "jebel ali",
        "jafza",
        "al quoz",
        "dip",
        "jlt",
        "al barsha",
        "jvc",
        "dubai south",
    ],
    "Abu Dhabi": ["abu dhabi", "musaffah", "mussafah", "kizad", "reem island"],
    "Sharjah": ["sharjah", "saif zone"],
    "Ajman": ["ajman"],
    "Ras Al Khaimah": ["ras al khaimah", "rak "],
    "Umm Al Quwain": ["umm al quwain", "uaq"],
    "Fujairah": ["fujairah"],
}
_OUTSIDE = ["oman", "muscat", "saudi", "riyadh", "jeddah", "qatar", "doha", "bahrain", "kuwait"]
_PROPERTY = [
    ("residential_villa", ["villa", "my house", "my home"]),
    (
        "warehouse",
        ["warehouse", "logistics", "distribution centre", "distribution center", "cold storage"],
    ),
    ("factory", ["factory", "plant", "manufactur", "workshop"]),
    ("school", ["school", "campus", "nursery", "university"]),
    ("hotel", ["hotel", "resort"]),
    ("residential_building", ["tower", "residential building", "apartments", "owners association"]),
    ("retail", ["mall", "shop", "retail", "supermarket", "showroom"]),
    ("office", ["office"]),
]
_DECISION = ["owner", "ceo", "cfo", "coo", "founder", "managing director", "general manager",
             "partner", "chairman", "director"]  # fmt: skip
_INFLUENCER = ["manager", "engineer", "head of", "supervisor", "coordinator", "officer"]
_NO_AUTH = ["intern", "student", "assistant"]
_IRRELEVANT = ["job", "vacancy", "cv", "resume", "internship", "we are a supplier", "we offer",
               "seo", "backlinks", "partnership proposal", "distributor of panels"]  # fmt: skip

_MONEY = re.compile(
    r"(?:aed|dhs?|dirhams?)?\s*([\d][\d,\.]*)\s*(k|thousand|m|million)?\s*(?:aed|dhs?|dirhams?)?",
    re.I,
)


def _amount(text: str, keywords: list[str]) -> float | None:
    low = text.lower()
    for kw in keywords:
        i = low.find(kw)
        if i < 0:
            continue
        window = text[max(0, i - 60) : i + 80]
        for m in _MONEY.finditer(window):
            raw = m.group(1).replace(",", "").rstrip(".")
            if not raw or not any(ch.isdigit() for ch in raw):
                continue
            try:
                value = float(raw)
            except ValueError:
                continue
            unit = (m.group(2) or "").lower()
            value *= (
                1000 if unit in ("k", "thousand") else 1_000_000 if unit in ("m", "million") else 1
            )
            after = window[m.end() : m.end() + 12].lower()
            if re.match(r"\s*(sqm|sq|m2|m²|square|kw|mw|%)", after):
                continue  # an area or a system size, not money
            if value >= 500:  # ignore stray small numbers like "2 roofs"
                yearly = re.search(r"(per year|a year|annual|yearly|/yr|per annum)", window, re.I)
                return round(value / 12) if yearly else value
    return None


_AREA = re.compile(
    r"([\d][\d,\.]*)\s*(k)?\s*(sqm|sq\.?\s?m|m2|m²|square met|sq\.?\s?ft|sqft|square f)", re.I
)


def _area(text: str) -> float | None:
    m = _AREA.search(text)
    if not m:
        return None
    value = float(m.group(1).replace(",", "").rstrip("."))
    if m.group(2):
        value *= 1000
    if "ft" in m.group(3).lower() or "square f" in m.group(3).lower():
        value *= 0.0929
    return round(value)


class RuleExtractor:
    """Keyword rules: the 'before AI' baseline for the evals, and the offline fallback."""

    name = "rules:keywords"

    def extract(self, lead: LeadIn) -> tuple[Signals, Usage]:
        text = f"{lead.company or ''} {lead.message}"
        low = text.lower()
        title = (lead.job_title or "").lower()

        emirate = next((e for e, kws in _EMIRATES.items() if any(k in low for k in kws)), None)
        if emirate is None and any(k in low for k in _OUTSIDE):
            emirate = "outside_uae"
        prop = next((p for p, kws in _PROPERTY if any(k in low for k in kws)), None)
        ownership = (
            "tenant" if re.search(r"\b(rent|lease|leased|tenant|landlord)\b", low)
            else "owner" if re.search(r"\b(we own|our own|owned by us|own the building|owners)\b", low)
            else "unknown"
        )  # fmt: skip
        if re.search(r"\b(asap|urgent|immediately|this month|right away)\b", low):
            timeline = "now"
        elif re.search(
            r"(this quarter|next \d+ (weeks|months)|within \d+ months|before summer|q[1-4])", low
        ):
            timeline = "this_quarter"
        elif re.search(r"(this year|by year end|next year|20\d\d budget)", low):
            timeline = "this_year"
        elif re.search(r"(exploring|curious|just looking|early stage|research)", low):
            timeline = "exploring"
        else:
            timeline = "unknown"
        if any(k in title for k in _NO_AUTH):
            role = "no_authority"
        elif any(re.search(rf"\b{k}\b", title) for k in _DECISION):
            role = "decision_maker"
        elif any(k in title for k in _INFLUENCER):
            role = "influencer"
        else:
            role = "unknown"

        signals = Signals(
            emirate=emirate,
            property_type=prop,
            ownership=ownership,
            monthly_bill_aed=_amount(
                text, ["bill", "dewa", "addc", "sewa", "fewa", "electricity", "pay"]
            ),
            roof_area_sqm=_area(text),
            timeline=timeline,
            decision_role=role,
            is_relevant=not any(k in low for k in _IRRELEVANT),
            questions=[s.strip() + "?" for s in re.findall(r"([^.?!\n]{8,}?)\?", lead.message)][:3],
            summary=f"{lead.name} from {lead.company or 'an unknown company'}",
        )
        return signals, Usage()
