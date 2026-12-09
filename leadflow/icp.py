"""Explainable lead scoring against the ideal customer profile (ICP).

The LLM only extracts facts from the enquiry. The score is computed here from a
config file, so every point can be traced to a factor and the rules can be changed by
the sales team without a deploy or a prompt change.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from .schemas import Enrichment, Qualification, ScoreLine, Signals

LABELS = {
    "now": "Ready now", "this_quarter": "This quarter", "this_year": "This year",
    "exploring": "Just exploring", "decision_maker": "Decision maker", "influencer": "Influencer",
    "no_authority": "No authority", "owner": "Owner", "tenant": "Tenant",
}  # fmt: skip


def _label(v) -> str:
    if v is None or v == "unknown":
        return "Unknown"
    return LABELS.get(v, str(v).replace("_", " ").capitalize())


@dataclass
class ICP:
    config: dict

    @classmethod
    def load(cls, path: Path) -> ICP:
        return cls(json.loads(Path(path).read_text(encoding="utf-8")))

    def _band(self, key: str, value: float | None) -> int:
        f = self.config["factors"][key]
        if value is None:
            return f["unknown"]
        for threshold, points in f["bands"]:
            if value >= threshold:
                return points
        return 0

    def _pick(self, key: str, value: str | None) -> int:
        f = self.config["factors"][key]
        if value in (None, "unknown"):
            return f["unknown"]
        return f["points"].get(value, f["unknown"])

    def score(self, s: Signals, e: Enrichment) -> Qualification:
        f = self.config["factors"]
        lines = [
            ScoreLine(factor=f["monthly_bill_aed"]["label"],
                      value=f"AED {s.monthly_bill_aed:,.0f}" if s.monthly_bill_aed else "Unknown",
                      points=self._band("monthly_bill_aed", s.monthly_bill_aed)),
            ScoreLine(factor=f["roof_area_sqm"]["label"],
                      value=f"{s.roof_area_sqm:,.0f} sqm" if s.roof_area_sqm else "Unknown",
                      points=self._band("roof_area_sqm", s.roof_area_sqm)),
            ScoreLine(factor=f["property_type"]["label"], value=_label(s.property_type),
                      points=self._pick("property_type", s.property_type)),
            ScoreLine(factor=f["ownership"]["label"], value=_label(s.ownership),
                      points=self._pick("ownership", s.ownership)),
            ScoreLine(factor=f["timeline"]["label"], value=_label(s.timeline),
                      points=self._pick("timeline", s.timeline)),
            ScoreLine(factor=f["decision_role"]["label"], value=_label(s.decision_role),
                      points=self._pick("decision_role", s.decision_role)),
        ]  # fmt: skip
        c = f["company"]
        if e.company_match:
            big = (e.employees or 0) >= 200
            lines.append(ScoreLine(factor=c["label"],
                                   value=f"{e.company_match} ({e.employees} staff)",
                                   points=c["known_large"] if big else c["known"]))  # fmt: skip
        if e.free_email:
            lines.append(ScoreLine(factor="Email", value="Personal email address",
                                   points=c["free_email"]))  # fmt: skip

        total = sum(line.points for line in lines)
        reasons = self.disqualifiers(s, e)
        if reasons:
            tier = "disqualified"
        elif total >= self.config["tiers"]["hot"]:
            tier = "hot"
        elif total >= self.config["tiers"]["warm"]:
            tier = "warm"
        else:
            tier = "cold"
        return Qualification(tier=tier, score=total, lines=lines, reasons=reasons)

    def disqualifiers(self, s: Signals, e: Enrichment) -> list[str]:
        reasons = []
        if not s.is_relevant:
            reasons.append("Not a solar enquiry (spam, job application or vendor pitch).")
        if s.property_type in self.config["disqualify_property_types"]:
            reasons.append("Private villa: refer to our residential partner.")
        if s.emirate == "outside_uae":
            reasons.append("Building is outside the UAE.")
        return reasons
