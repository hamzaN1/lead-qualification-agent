import pytest

from leadflow.directory import CompanyDirectory
from leadflow.extract import RuleExtractor
from leadflow.icp import ICP
from leadflow.schemas import Enrichment, LeadIn, Signals

icp = ICP.load("data/icp.json")
directory = CompanyDirectory.load("data/companies.json")


def sig(**kw) -> Signals:
    base = dict(emirate="Dubai", property_type="warehouse", ownership="owner",
                monthly_bill_aed=60000, roof_area_sqm=3000, timeline="now",
                decision_role="decision_maker", is_relevant=True, questions=[], summary="")  # fmt: skip
    base.update(kw)
    return Signals(**base)


def test_score_is_the_sum_of_explained_lines():
    q = icp.score(sig(), Enrichment())
    assert q.tier == "hot" and q.score == sum(line.points for line in q.lines) == 100
    assert {line.factor for line in q.lines} >= {
        "Monthly electricity bill",
        "Roof area",
        "Timeline",
    }


@pytest.mark.parametrize(
    ("changes", "tier"),
    [
        ({}, "hot"),
        ({"timeline": "exploring", "decision_role": "influencer", "monthly_bill_aed": 8000}, "warm"),
        ({"property_type": "office", "ownership": "tenant", "monthly_bill_aed": None,
          "roof_area_sqm": None, "timeline": "unknown", "decision_role": "unknown"}, "cold"),
        ({"property_type": "residential_villa"}, "disqualified"),
        ({"emirate": "outside_uae"}, "disqualified"),
        ({"is_relevant": False}, "disqualified"),
    ],
)  # fmt: skip
def test_tiers(changes, tier):
    assert icp.score(sig(**changes), Enrichment()).tier == tier


def test_disqualified_leads_say_why():
    q = icp.score(sig(property_type="residential_villa"), Enrichment())
    assert "residential partner" in q.reasons[0]


def test_free_email_costs_points_and_big_known_company_adds():
    free = icp.score(sig(), Enrichment(free_email=True))
    big = icp.score(sig(), Enrichment(company_match="X", employees=500))
    assert free.score == 95 and big.score == 105


def test_enrichment_by_domain_then_by_name():
    by_domain = directory.enrich(LeadIn(name="a", email="a@bluedhow.ae", message="x"))
    by_name = directory.enrich(
        LeadIn(name="a", email="a@gmail.com", company="Blue Dhow Logistics", message="x")
    )
    unknown = directory.enrich(LeadIn(name="a", email="a@nowhere.ae", message="x"))
    assert by_domain.company_match == by_name.company_match == "Blue Dhow Logistics LLC"
    assert by_name.free_email and not by_domain.free_email and unknown.company_match is None


@pytest.mark.parametrize(
    ("message", "field", "value"),
    [
        ("Our DEWA bill is around AED 85k per month", "monthly_bill_aed", 85000),
        ("We pay roughly AED 900,000 a year to DEWA", "monthly_bill_aed", 75000),
        ("Electricity is AED 55,000 a month, roof 1,500 sqm", "monthly_bill_aed", 55000),
        ("around 40,000 sq ft of roof", "roof_area_sqm", 3716),
        ("We rent a unit in a mall", "ownership", "tenant"),
        ("Please find my CV attached for any vacancy", "is_relevant", False),
    ],
)
def test_rule_extractor(message, field, value):
    s, _ = RuleExtractor().extract(LeadIn(name="a", email="a@x.ae", message=message))
    assert getattr(s, field) == value
