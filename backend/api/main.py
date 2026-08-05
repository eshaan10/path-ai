"""Path AI HTTP API (Phase 1: ingestion + graph retrieval)."""

from __future__ import annotations

import logging

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.config import settings
from backend.db.models import Chunk, File, Repo, Symbol
from backend.db.session import get_session
from backend.db.writer import compute_centrality, load_graph
from backend.agent.loop import AgentUnavailable, ask
from backend.api.jobs import registry
from backend.embed.retriever import retrieve
from backend.ingest.clone import CloneError, normalize_repo_url
from backend.pipeline import ingest_repo

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

app = FastAPI(
    title="Path AI",
    version="0.1.0",
    summary="Ingest a GitHub repo, retrieve over it, and answer questions with citations.",
)

# The Next.js frontend is served from a different origin in every deployment
# shape (localhost:3000 in dev, a vercel.app domain in prod), so the allowed
# origins are configuration rather than a constant.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_origin_regex=settings.cors_origin_regex,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


class IngestRequest(BaseModel):
    repo_url: str = Field(..., examples=["https://github.com/eshaan10/kappasigmairvine"])
    embed: bool = Field(
        False, description="Also chunk and embed the repo for retrieval (Phase 2)"
    )


class RetrieveRequest(BaseModel):
    repo_id: int
    question: str = Field(..., examples=["how does authentication work"])
    top_k: int = Field(10, ge=1, le=50)
    mode: str = Field("hybrid", description="'hybrid' (vector + graph) or 'vector'")
    include_content: bool = Field(False, description="Include the chunk text in results")


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.post("/ingest")
def ingest(payload: IngestRequest, session: Session = Depends(get_session)) -> dict:
    """Clone, parse, build the graph, and persist it. Returns a summary.

    Runs synchronously — fine for Phase 1's small repos; this becomes a job
    queue once repo sizes grow.
    """
    try:
        result = ingest_repo(payload.repo_url, session=session, embed=payload.embed)
    except CloneError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logging.exception("ingest failed for %s", payload.repo_url)
        raise HTTPException(status_code=500, detail=f"ingest failed: {exc}") from exc
    return result.summary()


@app.get("/graph/{repo_id}")
def get_graph(
    repo_id: int,
    session: Session = Depends(get_session),
    kind: str | None = Query(None, description="Filter edges to 'calls' or 'imports'"),
    include_external: bool = Query(True, description="Include external package nodes"),
    include_call_sites: bool = Query(True, description="Include every file:line per edge"),
    min_confidence: str | None = Query(
        None, description="Drop edges below this confidence: 'high', 'medium', or 'low'"
    ),
) -> dict:
    """Return the persisted graph for a repo as JSON."""
    document = load_graph(session, repo_id, include_call_sites=include_call_sites)
    if document is None:
        raise HTTPException(status_code=404, detail=f"repo {repo_id} not found")

    if min_confidence is not None:
        ranks = {"low": 0, "medium": 1, "high": 2}
        if min_confidence not in ranks:
            raise HTTPException(status_code=400, detail="min_confidence must be high|medium|low")
        floor = ranks[min_confidence]
        document["edges"] = [
            e for e in document["edges"] if ranks.get(e.get("confidence", "high"), 2) >= floor
        ]

    if kind is not None:
        if kind not in {"calls", "imports"}:
            raise HTTPException(status_code=400, detail="kind must be 'calls' or 'imports'")
        document["edges"] = [e for e in document["edges"] if e["kind"] == kind]

    if not include_external:
        external = {n["id"] for n in document["nodes"] if n["node_kind"] == "module"}
        document["nodes"] = [n for n in document["nodes"] if n["id"] not in external]
        document["edges"] = [
            e for e in document["edges"] if e["source"] not in external and e["target"] not in external
        ]

    # Computed after filtering so centrality reflects the graph actually shown.
    compute_centrality(document["nodes"], document["edges"])
    return document


@app.post("/retrieve")
def retrieve_chunks(payload: RetrieveRequest, session: Session = Depends(get_session)) -> dict:
    """Rank code chunks for a natural-language question, with citations.

    Phase 2 ends here: ranked, cited retrieval. No answer is generated.
    """
    if payload.mode not in {"hybrid", "vector"}:
        raise HTTPException(status_code=400, detail="mode must be 'hybrid' or 'vector'")

    repo = session.get(Repo, payload.repo_id)
    if repo is None:
        raise HTTPException(status_code=404, detail=f"repo {payload.repo_id} not found")

    indexed = session.scalar(
        select(func.count(Chunk.id)).where(Chunk.repo_id == payload.repo_id)
    )
    if not indexed:
        raise HTTPException(
            status_code=409,
            detail=f"repo {payload.repo_id} has no embeddings; re-ingest with embed=true",
        )

    try:
        return retrieve(
            session,
            repo_id=payload.repo_id,
            question=payload.question,
            top_k=payload.top_k,
            mode=payload.mode,
            include_content=payload.include_content,
        )
    except Exception as exc:
        logging.exception("retrieval failed for repo %s", payload.repo_id)
        raise HTTPException(status_code=500, detail=f"retrieval failed: {exc}") from exc


class HistoryTurn(BaseModel):
    role: str = Field(..., description="'user' or 'assistant'")
    content: str


class AskRequest(BaseModel):
    repo_id: int
    question: str = Field(..., examples=["what calls the export function"])
    history: list[HistoryTurn] = Field(
        default_factory=list, description="Prior turns, for follow-up questions"
    )


@app.post("/ask")
def ask_question(payload: AskRequest, session: Session = Depends(get_session)) -> dict:
    """Answer a natural-language question about a repo, with citations.

    Returns the answer, the citations it actually used (with full call-site
    lists), which tools produced them, and any low-confidence structural claims.
    """
    repo = session.get(Repo, payload.repo_id)
    if repo is None:
        raise HTTPException(status_code=404, detail=f"repo {payload.repo_id} not found")

    indexed = session.scalar(
        select(func.count(Chunk.id)).where(Chunk.repo_id == payload.repo_id)
    )
    if not indexed:
        raise HTTPException(
            status_code=409,
            detail=f"repo {payload.repo_id} has no embeddings; re-ingest with embed=true",
        )

    try:
        answer = ask(
            session,
            repo_id=payload.repo_id,
            question=payload.question,
            history=[t.model_dump() for t in payload.history],
        )
    except AgentUnavailable as exc:
        # 503: the request was fine, the model backend is not usable right now.
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        logging.exception("ask failed for repo %s", payload.repo_id)
        raise HTTPException(status_code=500, detail=f"ask failed: {exc}") from exc

    return {"repo_id": payload.repo_id, "question": payload.question, **answer.to_dict()}


class StartIngestRequest(BaseModel):
    repo_url: str = Field(..., examples=["https://github.com/eshaan10/ReturnTrack"])
    embed: bool = Field(True, description="Embed for retrieval (needed for /ask)")


@app.post("/ingest/start")
def start_ingest(payload: StartIngestRequest) -> dict:
    """Kick off ingestion on a worker thread and return a job id to poll."""
    try:
        normalize_repo_url(payload.repo_url)
    except CloneError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    job = registry.create(payload.repo_url, payload.embed)
    registry.run(job)
    return job.to_dict()


@app.get("/ingest/status/{job_id}")
def ingest_status(job_id: str) -> dict:
    """Poll an ingestion job's stage and counters."""
    job = registry.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"job {job_id} not found")
    return job.to_dict()


@app.get("/source")
def get_source(
    repo_id: int,
    path: str,
    start_line: int = Query(1, ge=1),
    end_line: int | None = Query(None, ge=1),
    context: int = Query(6, ge=0, le=50, description="Extra lines around the span"),
    session: Session = Depends(get_session),
) -> dict:
    """Real source text for a citation span, with surrounding context.

    Backs the citation drill-down: a call site at `route.ts:64` is a single
    line, which is unreadable alone, so the span is padded by `context` lines
    and every line is returned numbered for rendering.
    """
    file = session.scalars(
        select(File).where(File.repo_id == repo_id, File.path == path)
    ).first()
    if file is None:
        file = session.scalars(
            select(File).where(File.repo_id == repo_id, File.path.ilike(f"%{path}"))
        ).first()
    if file is None:
        raise HTTPException(status_code=404, detail=f"{path!r} not found in repo {repo_id}")
    if file.content is None:
        raise HTTPException(
            status_code=409,
            detail="Source text was not stored for this repo; re-ingest to enable drill-down.",
        )

    lines = file.content.splitlines()
    end_line = end_line or start_line
    lo = max(1, start_line - context)
    hi = min(len(lines), end_line + context)

    symbols = session.scalars(
        select(Symbol)
        .where(Symbol.repo_id == repo_id, Symbol.file_id == file.id)
        .order_by(Symbol.start_line)
    ).all()
    enclosing = [
        s.qualified_name
        for s in symbols
        if s.start_line <= start_line <= s.end_line
    ]

    return {
        "repo_id": repo_id,
        "file": file.path,
        "language": file.language,
        "line_count": len(lines),
        "highlight": {"start_line": start_line, "end_line": end_line},
        "range": {"start_line": lo, "end_line": hi},
        "enclosing_symbols": enclosing,
        "lines": [
            {"number": n, "text": lines[n - 1], "highlighted": start_line <= n <= end_line}
            for n in range(lo, hi + 1)
        ],
    }


@app.get("/repos")
def list_repos(session: Session = Depends(get_session)) -> dict:
    """List ingested repos, so callers can find a repo_id for /graph."""
    repos = session.scalars(select(Repo).order_by(Repo.ingested_at.desc())).all()
    return {
        "repos": [
            {
                "id": r.id,
                "url": r.url,
                "commit_sha": r.commit_sha,
                "status": r.status,
                "ingested_at": r.ingested_at.isoformat() if r.ingested_at else None,
                "stats": r.stats,
            }
            for r in repos
        ]
    }
