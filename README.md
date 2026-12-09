# Lead Qualification Agent

A **LangGraph** agent that turns inbound B2B enquiries into qualified, personalised first replies, and **never sends anything without a person approving it**. It reads the enquiry (including Arabic), enriches the company, scores the lead against an ideal customer profile with **explainable points**, drafts a reply grounded in the company's real offer, checks that draft for invented prices and promises, and then **pauses** until a sales rep approves, edits or rejects it.

Built for a fictional Dubai commercial-solar company, Sahel Solar. The pattern fits any B2B inbound funnel.

![CI](https://github.com/hamzaN1/lead-qualification-agent/actions/workflows/ci.yml/badge.svg)
![Python](https://img.shields.io/badge/python-3.11%2B-blue)
![LangGraph](https://img.shields.io/badge/LangGraph-1.x-purple)
![License](https://img.shields.io/badge/license-MIT-green)

<p align="center">
  <img src="docs/desk.png" width="880" alt="Outreach desk: the lead's score with a points breakdown next to the drafted reply and its checks">
  <br><sub>Outreach desk. Every point of the score is explained; the draft has passed the checks and waits for a person to send it.</sub>
</p>

## The graph

```mermaid
graph TD
    START([lead arrives]) --> enrich[enrich company]
    START --> extract[extract facts<br/>LLM, structured output]
    enrich --> score[score against ICP<br/>deterministic points]
    extract --> score
    score -->|not a fit| disqualify
    score -->|cold| nurture
    score -->|warm / hot| draft[draft reply<br/>grounded in offer]
    draft -->|checks failed| draft
    draft -->|clean, or out of rewrites| review{{human review<br/>interrupt}}
    review -->|approve / edit| send[send email<br/>CRM + follow-up]
    review -->|reject| reject
    disqualify --> END([end])
    nurture --> END
    send --> END
    reject --> END
```

`leadflow graph` prints this straight from the compiled graph.

- **Parallel fan-out:** enrichment and extraction don't depend on each other, so they run concurrently and join at `score`.
- **Self-correcting loop:** `draft` loops back to itself while a deterministic checker finds problems: prices or percentages that aren't in the published offer, words like "guarantee", a missing booking link, no greeting by name. Rewrites are capped; whatever is left is shown to the human.
- **Human in the loop:** `review` calls LangGraph's `interrupt()`. The run's state is checkpointed to SQLite and resumes with `Command(resume=…)` when the rep decides, minutes or days later, **even after a restart** (there's a test for this).

## Why the LLM doesn't decide the score

The model does what it's good at: reading messy, multilingual enquiries (`"DEWA ~85k/mo"`, `"900,000 a year"`, `"40,000 sq ft"`, Arabic) and returning structured facts. The score is plain code over [`data/icp.json`](data/icp.json):

| Factor | Points |
|---|---|
| Monthly electricity bill | 0–30 |
| Roof area | 0–20 |
| Building type | 3–15 |
| Owns the building | 0–10 |
| Timeline | 3–15 |
| Decision role | 0–10 |
| Company (directory match / personal email) | −5 to +5 |

**Hot ≥ 70, warm ≥ 45.** Villas, out-of-country buildings and non-enquiries (job applications, vendor pitches, SEO spam) are disqualified with a stated reason. Because of this split:
- every score can be explained to a sales manager line by line;
- sales can change the rules by editing a JSON file, with no prompt changes and no deploy;
- the evals can measure *extraction* separately from *policy*.

## Evaluation

[`evals/leads.jsonl`](evals/leads.jsonl) holds 30 hand-labelled enquiries written to be awkward: Arabic and mixed-language messages, yearly bills, square feet, interns asking for their manager, tenants with big bills, an Omani warehouse, a student, a panel supplier, SEO spam, villa owners.

Expected tiers come from scoring the **labelled** facts with the same rules, so tier accuracy measures extraction alone. The headline metric is **hot leads missed**: a hot lead filed as warm waits days instead of getting a call within the hour.

| | Keyword rules (baseline) | `gpt-4.1-mini` |
|---|---|---|
| Tier accuracy | 90% | _run `make eval-llm`_ |
| **Hot leads missed** | 1 of 11 | _run `make eval-llm`_ |
| Wrong fit decisions | 2 | _run `make eval-llm`_ |
| Drafts passing checks | n/a | _run `make eval-llm`_ |
| Cost per 1,000 leads | $0 | _run `make eval-llm`_ |

Full baseline report: [`evals/results/rules-keywords.md`](evals/results/rules-keywords.md). The baseline's misses are exactly where keyword rules break: the Arabic enquiry from a food factory's general manager (the best lead in the set) scores as cold, and the Arabic villa request isn't recognised as a villa. One caveat: the same person wrote the rules and the eval set, so the baseline is optimistic on the English cases.

## Quickstart

```bash
git clone https://github.com/hamzaN1/lead-qualification-agent.git
cd lead-qualification-agent
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env               # add OPENAI_API_KEY, or set EXTRACTOR=rules WRITER=template
make demo                          # push the 30 sample leads through the agent
leadflow serve                     # http://localhost:8000/desk  (admin / change-me)
```

Without an API key the whole flow still runs, using the keyword extractor and a template writer.

**Send a lead from anywhere** (website form, Typeform, n8n, Zapier, Make):

```bash
curl -X POST localhost:8000/webhooks/lead -H "Content-Type: application/json" -d '{
  "name": "Hassan Al Mansoori", "email": "hassan@gulfstar-trading.ae",
  "company": "Gulf Star Trading LLC", "job_title": "Managing Director",
  "message": "Need solar on our Jebel Ali warehouse ASAP. DEWA bills hit AED 64,000 last month."
}'
# -> 202 {"id": 31, "duplicate": false, "status_url": "/api/leads/31"}
```

**Approve from code** instead of the desk, e.g. a Slack button that calls back:

```bash
curl -u admin:change-me -X POST localhost:8000/api/leads/31/decision \
  -H "Content-Type: application/json" -d '{"action": "approve"}'
```

| Method | Path | |
|---|---|---|
| `POST` | `/webhooks/lead` | New enquiry; returns `202` and runs the agent in the background. Optional `X-Webhook-Secret`. |
| `GET` | `/api/leads?stage=awaiting_approval` | List leads |
| `GET` | `/api/leads/{id}` | Facts, enrichment, score breakdown, draft, check results |
| `POST` | `/api/leads/{id}/decision` | `approve`, `edit` (with `subject` + `body`) or `reject` (with `reason`) |

## Design decisions

- **LangGraph for the control flow, not LangChain for the model calls.** The model layer is a 30-line structured-output wrapper around the OpenAI SDK. That keeps prompts and parsing explicit and lets tests swap in scripted writers. LangGraph earns its place with parallel branches, cycles, `interrupt()` and checkpointing.
- **Approval is a graph state, not a flag in a table.** Because the run is suspended at `review` and checkpointed, the agent picks up exactly where it stopped. Nothing is recomputed, and an approved email is sent exactly once.
- **Two kinds of grounding.** The writer only sees the published offer, and the checker verifies that every `AED` amount and `%` in a draft literally appears in it. An LLM that "helpfully" quotes a discount gets sent back to rewrite.
- **The human's edit wins.** If the rep changes the text, their version is sent and the record notes that it was edited, which shows which drafts needed fixing.
- **Duplicate-safe intake.** The same email within 7 days returns the existing lead, so a double-submitted form never produces two replies.
- **Follow-ups count working days.** The UAE work week is Monday to Friday; hot leads get a follow-up after 2 working days and warm leads after 5. Proposed meeting slots also skip weekends.
- **Integrations are interfaces.** Mail via outbox or SMTP; CRM via the local database or HubSpot (contact upsert + note). Adding Salesforce or Zoho is one class.

<p align="center">
  <img src="docs/all-leads.png" width="760" alt="All leads with score, tier, status and follow-up dates">
</p>

## Project layout

```
leadflow/
├── graph.py       # the LangGraph state machine
├── service.py     # create / run / resume runs, dependency wiring, checkpointer
├── extract.py     # LLM extraction + keyword baseline
├── icp.py         # explainable scoring from data/icp.json
├── directory.py   # company enrichment
├── drafting.py    # LLM + template writers, deterministic draft checker
├── delivery.py    # SMTP/outbox mail, HubSpot CRM, slots and follow-up dates
├── store.py       # lead records for the UI and API
├── web/           # webhook, JSON API, outreach desk (Jinja2)
└── cli.py         # leadflow run / graph / serve
data/              # ICP rules, company directory, offer (all demo data)
evals/             # 30 labelled enquiries + eval runner
```

## Roadmap

- Slack approval: post the draft to a channel with Approve / Edit buttons that resume the graph
- Reply detection: resume a waiting thread when the lead answers, and draft the next step
- A web-search enrichment node for companies not in the directory
- Calendar integration so proposed slots reflect real engineer availability

## License

MIT. Sahel Solar, its customers and all data in this repository are fictional.
