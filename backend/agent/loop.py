"""The agent loop: question -> tool calls -> cited answer.

A manual loop rather than the SDK tool runner, because every tool call has to be
bound to this request's DB session and repo id, and because the loop accumulates
citation and provenance state as it goes — both of which are awkward to thread
through the runner's module-level tool decorators.
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from backend.agent.prompts import SYSTEM_PROMPT
from backend.agent.tools import TOOL_SCHEMAS, Citation, RepoTools, ToolCallRecord
from backend.config import settings

log = logging.getLogger(__name__)

MAX_ITERATIONS = 12

# `path/to/file.ts:12` or `path/to/file.ts:12-40`, as written in the answer.
_CITATION_RE = re.compile(
    r"(?P<file>[\w\-./\[\]@]+\.(?:py|pyi|ts|tsx|js|jsx|mjs|cjs)):(?P<start>\d+)(?:-(?P<end>\d+))?"
)


class AgentUnavailable(RuntimeError):
    """The model could not be reached — no key, no credit, or rate limited.

    Distinct from an agent that ran and failed to answer: the UI should tell
    the user to fix their account rather than showing a broken conversation.
    """


@dataclass
class AgentAnswer:
    answer: str
    citations: list[dict] = field(default_factory=list)
    tool_calls: list[dict] = field(default_factory=list)
    caveats: list[dict] = field(default_factory=list)
    model: str = ""
    iterations: int = 0
    usage: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "answer": self.answer,
            "citations": self.citations,
            "retrieval": self.tool_calls,
            "low_confidence_caveats": self.caveats,
            "model": self.model,
            "iterations": self.iterations,
            "usage": self.usage,
        }


def _client():
    import anthropic

    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        raise AgentUnavailable(
            "ANTHROPIC_API_KEY is not set; add it to .env to use the /ask endpoint."
        )
    return anthropic.Anthropic(api_key=api_key)


def _cited_spans(answer: str) -> set[tuple[str, int, int | None]]:
    spans = set()
    for match in _CITATION_RE.finditer(answer):
        start = int(match["start"])
        end = int(match["end"]) if match["end"] else None
        spans.add((match["file"], start, end))
    return spans


def _select_used_citations(answer: str, pool: dict[str, Citation]) -> list[dict]:
    """Return the citations the answer actually references.

    The pool is everything the tools surfaced; this narrows it to what was used,
    so the response isn't padded with retrieved-but-unused spans.
    """
    used: list[dict] = []
    seen: set[str] = set()
    # Sort with a total order: `end` is None for a bare `file:line`, which is
    # not comparable to an int, so normalize before sorting.
    for file, start, end in sorted(_cited_spans(answer), key=lambda s: (s[0], s[1], s[2] or 0)):
        for citation in pool.values():
            if citation.file != file and not citation.file.endswith("/" + file):
                continue
            # A bare `file:line` matches any span containing that line.
            covers = citation.start_line <= start <= max(citation.end_line, citation.start_line)
            exact = citation.start_line == start and (end is None or citation.end_line == end)
            if (exact or covers) and citation.key() not in seen:
                seen.add(citation.key())
                used.append(citation.to_dict())
    return used


def ask(
    session: Session,
    repo_id: int,
    question: str,
    history: list[dict] | None = None,
    max_iterations: int = MAX_ITERATIONS,
) -> AgentAnswer:
    """Answer `question` about `repo_id`, citing the repo.

    `history` is prior `{"role": "user"|"assistant", "content": str}` turns, so a
    follow-up like "what calls that?" can resolve against the previous answer.
    """
    import anthropic as _anthropic

    client = _client()
    tools = RepoTools(session, repo_id)

    messages: list[dict] = []
    for turn in history or []:
        role = turn.get("role")
        content = (turn.get("content") or "").strip()
        if role in {"user", "assistant"} and content:
            messages.append({"role": role, "content": content})
    messages.append({"role": "user", "content": question})

    usage = {"input_tokens": 0, "output_tokens": 0}
    iterations = 0
    response = None

    def _create(**kwargs):
        """Translate account-level API failures into a clear, actionable error."""
        try:
            return client.messages.create(**kwargs)
        except _anthropic.BadRequestError as exc:
            message = str(exc)
            if "credit balance is too low" in message:
                raise AgentUnavailable(
                    "The Anthropic account is out of credit. Top up at "
                    "console.anthropic.com → Plans & Billing to re-enable /ask."
                ) from exc
            raise
        except _anthropic.AuthenticationError as exc:
            raise AgentUnavailable("The Anthropic API key is invalid.") from exc
        except _anthropic.RateLimitError as exc:
            raise AgentUnavailable(
                "Rate limited by the Anthropic API — retry in a moment."
            ) from exc

    while iterations < max_iterations:
        iterations += 1
        response = _create(
            model=settings.agent_model,
            max_tokens=settings.agent_max_tokens,
            thinking={"type": "adaptive"},
            system=SYSTEM_PROMPT,
            tools=TOOL_SCHEMAS,
            messages=messages,
        )
        usage["input_tokens"] += response.usage.input_tokens
        usage["output_tokens"] += response.usage.output_tokens

        if response.stop_reason == "refusal":
            return AgentAnswer(
                answer="The request was declined by the model's safety system.",
                model=response.model,
                iterations=iterations,
                usage=usage,
            )

        if response.stop_reason != "tool_use":
            break

        messages.append({"role": "assistant", "content": response.content})
        results = []
        for block in response.content:
            if block.type != "tool_use":
                continue
            log.info("agent tool: %s %s", block.name, block.input)
            results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": block.id,
                    "content": tools.dispatch(block.name, dict(block.input)),
                }
            )
        messages.append({"role": "user", "content": results})

    answer = ""
    if response is not None:
        answer = "\n".join(b.text for b in response.content if b.type == "text").strip()

    if not answer and response is not None and response.stop_reason == "tool_use":
        # The loop hit its ceiling mid-exploration. Rather than returning a
        # canned failure, make one more call with tools disabled so the model
        # has to answer from what it already gathered — a partial answer with
        # real citations beats "I could not produce an answer".
        log.info("tool budget exhausted after %d turns; forcing a final answer", iterations)
        messages.append({"role": "assistant", "content": response.content})
        messages.append({
            "role": "user",
            "content": [
                *(
                    {
                        "type": "tool_result",
                        "tool_use_id": b.id,
                        "content": tools.dispatch(b.name, dict(b.input)),
                    }
                    for b in response.content
                    if b.type == "tool_use"
                ),
                {
                    "type": "text",
                    "text": (
                        "You have reached the tool-call limit. Answer now from what "
                        "you have already gathered. If it is incomplete, say which "
                        "part you could not verify."
                    ),
                },
            ],
        })
        final = _create(
            model=settings.agent_model,
            max_tokens=settings.agent_max_tokens,
            thinking={"type": "adaptive"},
            system=SYSTEM_PROMPT,
            tools=TOOL_SCHEMAS,
            tool_choice={"type": "none"},
            messages=messages,
        )
        usage["input_tokens"] += final.usage.input_tokens
        usage["output_tokens"] += final.usage.output_tokens
        iterations += 1
        response = final
        answer = "\n".join(b.text for b in final.content if b.type == "text").strip()

    if not answer:
        answer = "I could not produce an answer for this question."

    return AgentAnswer(
        answer=answer,
        citations=_select_used_citations(answer, tools.citations),
        tool_calls=[_record_to_dict(r) for r in tools.calls],
        caveats=_dedupe_caveats(tools.low_confidence),
        model=response.model if response is not None else settings.agent_model,
        iterations=iterations,
        usage=usage,
    )


def _record_to_dict(record: ToolCallRecord) -> dict:
    return {
        "tool": record.name,
        "arguments": record.arguments,
        "results": record.result_count,
        "method": record.detail,
    }


def _dedupe_caveats(caveats: list[dict]) -> list[dict]:
    seen: set[str] = set()
    out: list[dict] = []
    for caveat in caveats:
        if caveat["edge"] not in seen:
            seen.add(caveat["edge"])
            out.append(caveat)
    return out
