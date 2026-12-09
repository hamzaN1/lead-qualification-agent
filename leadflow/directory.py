"""Company enrichment from a local directory.

In production this would call Clearbit/Apollo/a CRM; the interface is the same. A local
JSON directory keeps the project runnable offline and the evals deterministic.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .schemas import Enrichment, LeadIn

FREE_EMAIL = {
    "gmail.com", "yahoo.com", "hotmail.com", "outlook.com", "live.com", "icloud.com",
    "aol.com", "proton.me", "protonmail.com", "gmx.com", "yandex.com",
}  # fmt: skip


def _norm(s: str) -> str:
    s = re.sub(r"\b(llc|l\.l\.c|fze|fz-llc|co|ltd|est)\b\.?", " ", s.casefold())
    return " ".join(re.sub(r"[^\w\s]", " ", s).split())


class CompanyDirectory:
    def __init__(self, companies: list[dict]):
        self.companies = companies
        self.by_domain = {d: c for c in companies for d in c["domains"]}
        self.by_name = {_norm(c["name"]): c for c in companies}

    @classmethod
    def load(cls, path: Path) -> CompanyDirectory:
        return cls(json.loads(Path(path).read_text(encoding="utf-8")))

    def enrich(self, lead: LeadIn) -> Enrichment:
        domain = lead.email.rsplit("@", 1)[-1].lower()
        match = self.by_domain.get(domain)
        if match is None and lead.company:
            match = self.by_name.get(_norm(lead.company))
        if match is None:
            return Enrichment(free_email=domain in FREE_EMAIL)
        return Enrichment(
            company_match=match["name"],
            industry=match["industry"],
            employees=match["employees"],
            emirate=match["emirate"],
            facilities=match["facilities"],
            free_email=domain in FREE_EMAIL,
        )
