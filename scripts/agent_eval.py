#!/usr/bin/env python
"""Run the answering agent across repos and print transcripts.

    python scripts/agent_eval.py [repo-name-substring ...]

Each question prints the answer, the citations the answer actually used, which
tools produced them, and any low-confidence structural caveats.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select  # noqa: E402

from backend.agent.loop import ask  # noqa: E402
from backend.db.models import Repo  # noqa: E402
from backend.db.session import session_scope  # noqa: E402

# A mix of semantic ("how does X work"), structural ("what calls Y"), an
# unanswerable one, and — for ReturnTrack — one that lands on the known
# low-confidence sendReminder -> emailFor edge.
QUESTIONS: dict[str, list[str | tuple[str, list[dict]]]] = {
    "records": [
        "how does the database connection get opened and closed",
        "what calls the export function",
        "what does the records module import",
        "how does the rate limiting and request throttling work",
    ],
    "ky": [
        "how does the retry logic decide whether to retry a request",
        "what calls the delay function",
        "what does source/core/Ky.ts import",
    ],
    "ReturnTrack": [
        "how does authentication work in the API routes",
        "how does sendReminder get the user's email address",
        "what calls computeDeadlines",
        "what payment provider does this app use for checkout",
    ],
}

FOLLOWUP = {
    "ReturnTrack": (
        "how are return deadlines computed",
        "what calls that function?",
    )
}


def _rule(title: str, char: str = "=") -> None:
    print(f"\n{char * 100}\n{title}\n{char * 100}")


def _show(question: str, result) -> None:
    print(f"\nQ: {question}")
    print("-" * 100)
    print(result.answer)

    if result.citations:
        print("\n  Citations used:")
        for c in result.citations:
            extra = f"  [{c['confidence']}]" if c.get("confidence") else ""
            sites = f"  ({len(c['call_sites'])} call sites)" if c.get("call_sites") else ""
            print(
                f"    {c['file']}:{c['start_line']}-{c['end_line']}"
                f"  {c.get('symbol') or ''}{extra}{sites}"
            )
    else:
        print("\n  Citations used: (none)")

    print("\n  Retrieval path:")
    for call in result.retrieval_path:
        print(f"    {call['tool']}({call['arguments']}) -> {call['results']} results  [{call['method']}]")

    if result.caveats:
        print("\n  Low-confidence caveats surfaced:")
        for caveat in result.caveats:
            print(f"    {caveat['edge']}  [{caveat['confidence']}]")

    print(f"\n  ({result.iterations} model turns, {result.usage['input_tokens']} in / "
          f"{result.usage['output_tokens']} out tokens)")


def main(argv: list[str]) -> int:
    logging.basicConfig(level=logging.WARNING)
    wanted = argv or list(QUESTIONS)

    for needle in wanted:
        with session_scope() as session:
            repo = session.scalars(
                select(Repo).where(Repo.url.ilike(f"%{needle}%")).order_by(Repo.id.desc())
            ).first()
            if repo is None:
                print(f"No ingested repo matching {needle!r}")
                continue

            _rule(f"{repo.name}  ({repo.url})")
            for question in QUESTIONS.get(needle, []):
                result = ask(session, repo.id, question)
                result.retrieval_path = result.tool_calls  # alias for printing
                _show(question, result)

            if needle in FOLLOWUP:
                first, second = FOLLOWUP[needle]
                _rule(f"{repo.name} — FOLLOW-UP CHAIN", "-")
                first_result = ask(session, repo.id, first)
                first_result.retrieval_path = first_result.tool_calls
                _show(first, first_result)

                history = [
                    {"role": "user", "content": first},
                    {"role": "assistant", "content": first_result.answer},
                ]
                second_result = ask(session, repo.id, second, history=history)
                second_result.retrieval_path = second_result.tool_calls
                _show(f"{second}   (with history)", second_result)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
