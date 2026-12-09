"""Command line.

leadflow run evals/leads.jsonl     # push a batch of leads through the agent
leadflow graph                     # print the compiled graph as Mermaid
leadflow serve                     # webhook, API and outreach desk
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from .config import get_settings
from .schemas import LeadIn


def cmd_run(args) -> int:
    from .service import LeadService

    service = LeadService(get_settings())
    for line in Path(args.file).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        raw = json.loads(line)
        rec, created = service.submit(LeadIn(**raw.get("lead", raw)))
        flag = "" if created else " (already received)"
        print(
            f"{rec.id:>4}  {rec.name[:24]:<24} {str(rec.tier):<13} {str(rec.score):>4}  {rec.stage}{flag}"
        )
    print("\nOpen the outreach desk to approve drafts: leadflow serve")
    return 0


def cmd_graph(args) -> int:
    from .service import LeadService

    settings = get_settings().model_copy(update={"database_url": "sqlite://"})
    print(LeadService(settings).graph.get_graph().draw_mermaid())
    return 0


def cmd_serve(args) -> int:
    import uvicorn

    uvicorn.run("leadflow.web.app:create_app", factory=True, host=args.host, port=args.port)
    return 0


def main() -> None:
    logging.basicConfig(level=logging.WARNING)
    p = argparse.ArgumentParser(prog="leadflow", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)  # fmt: skip
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="process leads from a JSONL file")
    r.add_argument("file")
    r.set_defaults(fn=cmd_run)
    sub.add_parser("graph", help="print the graph as Mermaid").set_defaults(fn=cmd_graph)
    s = sub.add_parser("serve", help="run the web app")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8000)
    s.set_defaults(fn=cmd_serve)
    args = p.parse_args()
    sys.exit(args.fn(args))


if __name__ == "__main__":
    main()
