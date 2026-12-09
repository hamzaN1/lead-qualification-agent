"""Evaluate signal extraction, lead tiering and (optionally) draft quality.

    python -m evals.run_eval                        # keyword-rules baseline, offline
    python -m evals.run_eval --extractor openai     # LLM extraction
    python -m evals.run_eval --extractor openai --drafts   # also write and check drafts

Expected tiers are computed by scoring the *labelled* facts with the same ICP rules, so tier
accuracy measures extraction quality, not the scoring rules themselves.

The metric that matters most is **hot leads missed**: a hot lead scored as warm or cold
waits days for a reply instead of getting a call within the hour.
"""

from __future__ import annotations

import argparse
import json
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

from leadflow.config import Settings
from leadflow.delivery import assessment_slots
from leadflow.directory import CompanyDirectory
from leadflow.drafting import DraftContext, LLMWriter, TemplateWriter, check_draft
from leadflow.extract import LLMExtractor, RuleExtractor
from leadflow.icp import ICP
from leadflow.llm import OpenAILLM, Usage
from leadflow.schemas import SIGNAL_FIELDS, LeadIn, Signals

DATA = Path(__file__).with_name("leads.jsonl")
TIERS = ["hot", "warm", "cold", "disqualified"]
NOW = datetime(2026, 12, 9, 9, 0)
PRICES = {"gpt-4.1-mini": (0.40, 1.60), "gpt-4.1": (2.00, 8.00), "gpt-4o-mini": (0.15, 0.60)}


def same(field: str, truth, pred) -> bool:
    if truth is None or pred is None:
        return truth is None and pred is None
    if field in ("monthly_bill_aed", "roof_area_sqm"):
        return abs(float(truth) - float(pred)) <= 0.1 * float(truth)  # within 10%
    return truth == pred


def full_signals(partial: dict) -> Signals:
    return Signals(**partial, questions=[], summary="")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--extractor", choices=["rules", "openai"], default="rules")
    ap.add_argument("--model")
    ap.add_argument(
        "--drafts", action="store_true", help="also write and check drafts for warm/hot"
    )
    ap.add_argument("--fail-on-missed-hot", action="store_true")
    ap.add_argument("--out", type=Path, default=Path("evals/results"))
    args = ap.parse_args()

    settings = Settings(**({"openai_model": args.model} if args.model else {}))
    icp, directory = ICP.load(settings.icp_path), CompanyDirectory.load(settings.companies_path)
    offer = Path(settings.offer_path).read_text(encoding="utf-8")
    llm = None
    if args.extractor == "openai" or args.drafts:
        if not settings.openai_api_key:
            print("OPENAI_API_KEY is required for --extractor openai / --drafts")
            return 2
        llm = OpenAILLM(settings.openai_api_key, settings.openai_model)
    extractor = LLMExtractor(llm) if args.extractor == "openai" else RuleExtractor()
    writer = LLMWriter(llm) if llm else TemplateWriter()

    rows = [
        json.loads(line) for line in DATA.read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    field_hits: Counter = Counter()
    confusion: Counter = Counter()
    results, usage, seconds = [], Usage(), 0.0
    drafts = {"written": 0, "clean_first_try": 0, "clean_after_rewrites": 0, "problems": Counter()}

    for row in rows:
        lead = LeadIn(**row["lead"])
        enrichment = directory.enrich(lead)
        started = time.perf_counter()
        pred, u = extractor.extract(lead)
        seconds += time.perf_counter() - started
        usage = usage + u
        truth = full_signals(row["expected"])

        def fill(s: Signals, e=enrichment) -> Signals:  # same emirate fallback as the graph
            if s.emirate is None and e.emirate:
                return s.model_copy(update={"emirate": e.emirate})
            return s

        expected_q = icp.score(fill(truth), enrichment)
        got_q = icp.score(fill(pred), enrichment)
        hits = {f: same(f, getattr(truth, f), getattr(pred, f)) for f in SIGNAL_FIELDS}
        field_hits.update(f for f, ok in hits.items() if ok)
        confusion[(expected_q.tier, got_q.tier)] += 1
        result = {"id": row["id"], "expected": expected_q.tier, "got": got_q.tier,
                  "expected_score": expected_q.score, "score": got_q.score,
                  "wrong_fields": [f for f, ok in hits.items() if not ok]}  # fmt: skip

        if args.drafts and got_q.tier in ("hot", "warm"):
            ctx = DraftContext(lead, fill(pred), enrichment, got_q,
                               assessment_slots(NOW) if got_q.tier == "hot" else [],
                               settings.sender_name, settings.sender_title,
                               settings.booking_link, offer)  # fmt: skip
            draft, u = writer.write(ctx)
            usage = usage + u
            problems = check_draft(draft, ctx)
            drafts["written"] += 1
            drafts["clean_first_try"] += not problems
            for _ in range(settings.max_rewrites):
                if not problems:
                    break
                draft, u = writer.write(ctx, feedback=problems, previous=draft)
                usage = usage + u
                problems = check_draft(draft, ctx)
            drafts["clean_after_rewrites"] += not problems
            drafts["problems"].update(p.split(":")[0].split(",")[0] for p in problems)
            result["draft_problems"] = problems
        results.append(result)
        mark = "✓" if result["expected"] == result["got"] else "✗"
        print(f"{mark} {row['id']}  expected {result['expected']:<12} got {result['got']:<12} "
              f"{', '.join(result['wrong_fields'])}")  # fmt: skip

    n = len(rows)
    pct = lambda a, b: f"{100 * a / b:.0f}%" if b else "n/a"  # noqa: E731
    exp_hot = [r for r in results if r["expected"] == "hot"]
    got_hot = [r for r in results if r["got"] == "hot"]
    missed_hot = [r for r in exp_hot if r["got"] != "hot"]
    false_hot = [r for r in got_hot if r["expected"] != "hot"]
    wrong_dq = [
        r for r in results if (r["expected"] == "disqualified") != (r["got"] == "disqualified")
    ]
    price = PRICES.get(settings.openai_model) if llm else None
    cost = (
        (usage.prompt_tokens * price[0] + usage.completion_tokens * price[1]) / 1e6
        if price
        else None
    )

    md = [f"# Eval: `{extractor.name}`", "", f"{n} labelled enquiries.", "",
          "| Metric | Value |", "|---|---|",
          f"| Tier accuracy | {pct(sum(r['expected'] == r['got'] for r in results), n)} |",
          f"| **Hot leads missed** | {len(missed_hot)} of {len(exp_hot)} |",
          f"| Leads wrongly marked hot | {len(false_hot)} |",
          f"| Wrong fit decision (disqualified vs not) | {len(wrong_dq)} |",
          f"| Avg extraction time | {seconds / n * 1000:.0f} ms |",
          f"| Tokens (in / out) | {usage.prompt_tokens:,} / {usage.completion_tokens:,} |",
          f"| Est. cost per 1,000 leads | {'$%.2f' % (1000 * cost / n) if cost is not None else 'n/a'} |",
          "", "## Extraction accuracy by field", "", "| Field | Accuracy |", "|---|---|"]  # fmt: skip
    md += [f"| {f} | {pct(field_hits[f], n)} |" for f in SIGNAL_FIELDS]
    md += ["", "## Tier confusion (rows: expected, columns: got)", "",
           "| | " + " | ".join(TIERS) + " |", "|---|" + "---|" * len(TIERS)]  # fmt: skip
    md += [
        f"| **{e}** | " + " | ".join(str(confusion[(e, g)] or "") for g in TIERS) + " |"
        for e in TIERS
    ]
    if args.drafts:
        md += ["", "## Drafts", "", "| | |", "|---|---|",
               f"| Drafts written | {drafts['written']} |",
               f"| Passed checks first time | {pct(drafts['clean_first_try'], drafts['written'])} |",
               f"| Passed after up to {settings.max_rewrites} rewrites | "
               f"{pct(drafts['clean_after_rewrites'], drafts['written'])} |"]  # fmt: skip
        if drafts["problems"]:
            md += [
                "",
                "Remaining problems: "
                + ", ".join(f"{k} ({v})" for k, v in drafts["problems"].most_common()),
            ]
    if missed_hot:
        md += ["", "## Hot leads missed", ""]
        md += [f"- {r['id']}: scored {r['score']} ({r['got']}), expected {r['expected_score']}; "
               f"misread {', '.join(r['wrong_fields']) or 'nothing'}" for r in missed_hot]  # fmt: skip
    report = "\n".join(md) + "\n"

    args.out.mkdir(parents=True, exist_ok=True)
    slug = extractor.name.replace(":", "-")
    (args.out / f"{slug}.md").write_text(report, encoding="utf-8")
    (args.out / f"{slug}.json").write_text(
        json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    print("\n" + report)
    if args.fail_on_missed_hot and missed_hot:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
