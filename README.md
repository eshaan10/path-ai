# Path AI

Agentic codebase understanding: ingest a GitHub repo and answer natural-language
questions about its architecture, with file/line citations.

**Status: Phase 6 — file-level 3D workspace.** Parsing, embeddings, hybrid
retrieval, a citing agent, and a Three.js graph that opens at file granularity
and drills into symbols on demand.

```
repo URL ──► clone (shallow, temp dir)
         ──► walk file tree, filter to Python/TS/JS source
         ──► tree-sitter parse: functions, classes, imports, call sites
         ──► networkx DiGraph: nodes = files/symbols/external packages
                               edges = "calls" / "imports"
         ──► Postgres: repos / files / symbols / edges / call_sites
         ──► chunk by symbol ──► voyage-code-3 ──► pgvector
         ──► POST /retrieve: vector similarity blended with graph adjacency
         ──► POST /ask: Claude answers from those chunks, citing file:line
         ──► Next.js UI: 3D force graph (primary) + chat drawer + drill-down
```

Every symbol carries `file`, `start_line`, `end_line`; every edge carries *every*
`file:line` where the relationship is written. That is the citation substrate
Phase 3 draws on.

## Layout

| Path | Role |
| --- | --- |
| [backend/ingest/](backend/ingest/) | [clone.py](backend/ingest/clone.py) — shallow clone + URL validation; [walk.py](backend/ingest/walk.py) — file-tree walk and filtering |
| [backend/graph/](backend/graph/) | [parser.py](backend/graph/parser.py) — tree-sitter extraction; [resolve.py](backend/graph/resolve.py) — import/call resolution; [builder.py](backend/graph/builder.py) — networkx assembly |
| [backend/db/](backend/db/) | [models.py](backend/db/models.py) — SQLAlchemy schema; [writer.py](backend/db/writer.py) — persist/load; `migrations/` — Alembic |
| [backend/api/](backend/api/) | [main.py](backend/api/main.py) — FastAPI app |
| [backend/pipeline.py](backend/pipeline.py) | Orchestrates the whole flow |
| [backend/embed/](backend/embed/) | [chunker.py](backend/embed/chunker.py) — symbol-level chunking; [embedder.py](backend/embed/embedder.py) — Voyage + offline fallback; [indexer.py](backend/embed/indexer.py) — embed & store; [retriever.py](backend/embed/retriever.py) — hybrid ranking |
| [backend/agent/](backend/agent/) | [tools.py](backend/agent/tools.py) — semantic + structural tools; [prompts.py](backend/agent/prompts.py) — grounding/citation rules; [loop.py](backend/agent/loop.py) — agent loop |
| [frontend/](frontend/) | Next.js app — [app/page.tsx](frontend/app/page.tsx) onboarding; [app/repo/[id]](frontend/app/repo/) workspace; [components/](frontend/components/) chat, graph, source drawer |

## Setup

Requires Python 3.11+ and Docker.

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
pip install -e .                     # optional; scripts work without it

docker compose up -d --wait          # start Postgres
alembic upgrade head                 # create the schema
```

### Local Postgres via Docker

[docker-compose.yml](docker-compose.yml) defines a `pgvector/pgvector:pg15` service
(postgres:15 plus the pgvector extension) —
container `pathai-postgres`, database `pathai`, user/password
`postgres`/`postgres`, host port 5432 — storing data in the named volume
`pathai_pgdata`.

```bash
docker compose up -d --wait   # start (--wait blocks until the healthcheck passes)
docker compose ps             # check status
docker compose logs -f postgres
docker compose down           # stop; data survives in the named volume
docker compose down -v        # stop AND delete the volume — wipes the database
```

After a `down -v` (or any fresh volume) re-run `alembic upgrade head`.

Connect with `psql` directly:

```bash
docker exec -it pathai-postgres psql -U postgres -d pathai
```

`DATABASE_URL` defaults to
`postgresql+psycopg://postgres:postgres@localhost:5432/pathai`, matching the
compose service. Set it in the environment to point elsewhere — see
[.env.example](.env.example). It is defined once, in
[backend/config.py](backend/config.py); `alembic.ini`'s `sqlalchemy.url` is a
placeholder that [migrations/env.py](backend/db/migrations/env.py) overrides
from that setting.

> The container binds host port 5432. If a local Homebrew Postgres is running,
> stop it first (`brew services stop postgresql@15`) or the bind will fail.

## Run

```bash
uvicorn backend.api.main:app --reload
```

| Endpoint | Purpose |
| --- | --- |
| `POST /ingest` | `{"repo_url": ..., "embed": true}` → run the pipeline, return a summary |
| `GET /graph/{repo_id}` | The persisted graph as JSON. `?kind=calls\|imports`, `?include_external=false`, `?include_call_sites=false`, `?min_confidence=high` |
| `POST /retrieve` | `{"repo_id": 1, "question": "...", "mode": "hybrid"\|"vector"}` → ranked, cited chunks |
| `POST /ask` | `{"repo_id": 1, "question": "...", "history": [...]}` → answer + citations + retrieval path |
| `POST /ingest/start` | Kick off ingestion on a worker thread → job id |
| `GET /ingest/status/{job_id}` | Poll stage + counters (files, symbols, edges, chunks) |
| `GET /source` | `?repo_id&path&start_line&end_line` → numbered source lines for a citation |
| `GET /repos` | List ingested repos (to find a `repo_id`) |
| `GET /health` | Liveness |

```bash
curl -X POST localhost:8000/ingest -H 'content-type: application/json' \
  -d '{"repo_url":"https://github.com/kennethreitz/records","embed":true}'

curl -X POST localhost:8000/retrieve -H 'content-type: application/json' \
  -d '{"repo_id":1,"question":"how does the database connection get opened","top_k":5}'
```

Re-ingesting the same `(url, commit_sha)` replaces the previous snapshot rather
than duplicating it. **Embeddings belong to that snapshot**, so re-ingesting
without `embed: true` discards them and `/retrieve` returns 409 until you
re-embed. The ingest log warns when this happens.

## Phase 2: embeddings and retrieval

Set `VOYAGE_API_KEY` in `.env` (see [.env.example](.env.example)). Without it
the code falls back to a lexical hashing embedder that keeps the pipeline
runnable offline but is **not** semantically meaningful.

**Chunking** is by symbol, not fixed window — each chunk is one function,
method, or class, so every retrieval hit is directly citable as
`file:start-end`. Chunks carry the signature and any docstring/leading comment.
Symbols over `PATHAI_MAX_CHUNK_CHARS` split on line boundaries with a small
overlap. Files that declare no symbols get one whole-file chunk, so config and
entry points stay reachable.

**Hybrid retrieval** blends two signals per chunk rather than concatenating two
lists:

```
score = vector_similarity + graph_boost * max over seeds(seed_similarity * decay^hops * relation_weight)
```

Graph-adjacent candidates are scored with their *real* vector similarity, so a
neighbour that also reads well outranks one that is merely nearby. Call edges
(`calls`/`called_by`) carry full weight; import edges are file-level and so
apply to every symbol in the file, and are damped to ~0.45 to stop them
flooding results. Symbol↔file containment is a zero-cost hop — a change of
granularity, not a step through the architecture.

Tunable via env: `PATHAI_GRAPH_BOOST`, `PATHAI_GRAPH_HOP_DECAY`,
`PATHAI_GRAPH_MAX_HOPS`, `PATHAI_GRAPH_SEEDS`.

```bash
python scripts/retrieval_eval.py ReturnTrack   # hybrid vs pure vector, side by side
```

> Rate limits default to Voyage **tier 1** (payment method on file): 2000 RPM /
> 3M TPM for voyage-code-3, with `PATHAI_EMBED_RPM`/`PATHAI_EMBED_TPM` set just
> under that. Tiers 2 and 3 are 2x and 3x — raise them there. Requests are also
> capped at `PATHAI_EMBED_MAX_REQUEST_TOKENS` (100K), independent of the
> per-minute budget, because a single request over ~120K tokens is rejected
> regardless of remaining TPM.

## Phase 3: the answering agent

`POST /ask` runs Claude (`claude-opus-5`, adaptive thinking) over the repo with
seven tools, and returns the answer plus the citations it actually used.

**Semantic vs structural routing.** "How does X work" goes through
`search_code` (hybrid retrieval). "What calls X", "what does X import" are
*exact* questions, so they run as graph queries (`find_callers`,
`find_callees`, `find_imports`) — routing them through vector similarity would
turn a fact into a guess. `find_symbol`, `read_symbol`, and `repo_overview`
round out the set.

The system prompt requires every claim to come from a tool result, every claim
to carry a `file:line`, **all** call sites to be cited when an edge has several
(the Phase 1.5 payoff), and an explicit "the retrieved context doesn't cover
this" when the tools don't answer the question. Low-confidence edges must be
named as unverified rather than asserted.

The response carries `answer`, `citations` (with full `call_sites`),
`retrieval` (which tool produced what, for debugging), and
`low_confidence_caveats`. Pass prior turns in `history` for follow-ups like
"what calls that?".

```bash
python scripts/agent_eval.py [repo-name ...]   # transcripts across all repos
```

Set `ANTHROPIC_API_KEY` in `.env`; `/ask` returns 503 without it.

## End-to-end test

```bash
python scripts/smoke_test.py [repo_url]
```

Runs the pipeline, prints symbol counts, sample symbols with citations, sample
`calls`/`imports` edges, and top external packages — then reloads the graph from
Postgres and asserts the persisted counts match the in-memory graph.

Verified against:

| Repo | Files | Symbols | Edges | Notes |
| --- | --- | --- | --- | --- |
| `kennethreitz/records` | 8 | 102 | 118 | Python; 134 call sites; 30.7% call resolution |
| `sindresorhus/ky` | 53 | 378 | 422 | TypeScript; 1404 call sites |
| `eshaan10/ReturnTrack` | 34 | 81 | 139 | Next.js/TSX; 240 call sites; mixed source + assets |
| `eshaan10/kappasigmairvine` | 0 | 0 | 0 | Static HTML/CSS — no parseable source |

## Graph model

**Nodes**

| Kind | Id format | Example |
| --- | --- | --- |
| `file` | repo-relative path | `source/core/Ky.ts` |
| `symbol` | `path::QualifiedName` | `records.py::Record.export` |
| `module` | `py:<pkg>` / `npm:<pkg>` | `npm:react` |

**Edges** — `imports` (file → file/module) and `calls` (symbol/file → symbol).
Repeated relationships collapse into one edge with a `weight`, but **every**
occurrence is kept in `call_sites`, so `GET()` called at seven lines yields one
edge and seven citations. Each edge and each site carries a `confidence`.

**Confidence.** Resolution has no type information, so it is rated rather than
asserted. A bare `foo()` is a *name lookup*, so it can only reach a definition
declared at module level or in an enclosing scope of the call site. A dotted
`obj.foo()` is *member access*, which lexical scope says nothing about.

| Level | Meaning |
| --- | --- |
| `high` | Unique, lexically visible definition — or `self.foo()` resolving inside the enclosing class |
| `medium` | Unique by name, but the receiver type or cross-file uniqueness is unverified |
| `low` | Name matched only by falling back past scope (callback parameters, factory-returned exports), or several candidates |

Low-confidence edges are kept for recall and flagged, never silently promoted.
Filter with `GET /graph/{id}?min_confidence=high`.

## Resolution heuristics and their limits

Phase 1 has no type information, so resolution is deliberately heuristic and
everything unresolved is *counted and reported*, never guessed at. Call sites
resolve in decreasing order of confidence: same file → an imported file →
a repo-wide match, but only if it is a unique top-level definition. A dotted
call (`x.foo()`) only matches methods/classes; a bare call (`foo()`) only
matches free functions/classes.

Known limitations, all intentional for this phase:

- **Call resolution runs ~15–30%.** The remainder are calls into the standard
  library and third-party packages (`len`, `append`, `mapped_column`), which have
  no in-repo definition to point at. Resolution against in-repo symbols is the
  number that matters.
- Dynamic dispatch, re-exports (`export * from`), and TS path aliases beyond
  `@/` and `~/` are not followed.
- JSX element usage (`<Button />`) is not recorded as a call edge.
- Files over 1 MB, and `.d.ts` / `.min.js` / bundled output, are skipped.
- `.prisma`, `.sql`, and `package.json` are not parsed, so the data model is
  invisible to the graph — a real blind spot for architecture questions.
- Import-derived retrieval links are file-level: every symbol in an imported
  file inherits the link. Damping limits the noise but does not remove it.

## Phase 4: the frontend

```bash
cd frontend
npm install
cp .env.local.example .env.local     # NEXT_PUBLIC_API_URL=http://localhost:8000
npm run dev                          # http://localhost:3000
```

The backend must allow the frontend's origin:

```bash
PATHAI_CORS_ORIGINS=http://localhost:3000 uvicorn backend.api.main:app --reload
```

**Landing** takes a GitHub URL, starts a background job, and polls
`/ingest/status` — a stage stepper plus live file/symbol/edge counters and an
embedding progress bar, then routes to the workspace.

**Workspace** is chat on the left, graph on the right. Answers render
`file:line` references as clickable chips; clicking one opens a slide-over with
the *real source* (from `GET /source`, padded with context lines) rather than a
GitHub link. Low-confidence claims get amber chips and a dedicated warning block
— deliberately not the same treatment as an ordinary citation. A collapsible
"how I got this" shows every tool call, its arguments, and whether it was a
graph query or semantic retrieval.

**Graph** is the workspace — a 3D force-directed scene rendered with Three.js
via `react-force-graph-3d`. Chat is a collapsible drawer over it.

*Library choice:* the brief mentioned react-three-fiber, but r3f is a renderer
binding, not a layout engine — pairing it with the instruction to use an
existing 3D force-graph library rather than hand-rolling physics pointed at
`react-force-graph-3d`, which wraps Three.js and d3-force together. The cost is
that the scene is imperative Three.js rather than r3f's declarative JSX.

**File-level by default.** The graph opens as one node per *file*, wired by
import relationships — MarketEdge is 30 nodes instead of 392 symbols. Clicking a
file expands it into its symbols; everything else stays collapsed, and call
edges that cross into a collapsed file aggregate onto that file's node. Isolated
and singly-connected nodes are hidden by default (`o` reveals them) and the
force layout pulls loose nodes tight against their one connection instead of
flinging them to the rim.

**Progressive disclosure.** Symbol labels are invisible at file zoom and fade in
as the camera closes. File labels are ranked by centrality — hubs stay legible
from a distance, the rest fade up as you approach, so a dense cluster doesn't
render as overlapping text.

**Topographic encoding.** `GET /graph/{id}` returns `centrality` per node —
weighted PageRank over the filtered graph, computed per request (see
[compute_centrality](backend/db/writer.py)). Elevation (`fy`) is pinned to
centrality, so the force simulation only lays out X/Z and the topography can't
drift. Centrality also drives sphere radius and emissive intensity, so
importance survives a top-down viewing angle. Edge brightness encodes
confidence (amber = low/unverified), tube thickness encodes call-site count,
and links are curved so parallel runs stay distinguishable.

PageRank rather than raw degree: a symbol called once by something important
outranks one called five times by leaves.

| Interaction | |
| --- | --- |
| Orbit / zoom / pan | drag, scroll, right-drag — damped so motion decelerates |
| Hover node / edge | info card: kind, file:line, centrality, in/out degree — or relation, confidence, call sites |
| Click node | highlight neighbours, dim the rest, open a detail panel with **Explain this** |
| Search | `/` to focus, jump to any symbol by name |
| Isolate | `i` — trim the scene to a node and its neighbours (essential on ky) |
| Shortest path | select a node → `path` → pick a second (click or search) |
| Reset | `⎵` |
| Legend | `l` |
| Loose nodes | `o` toggles isolated / singly-connected nodes |
| Pin a card | shift-click a node to keep its card while hovering elsewhere |

An answer's cited nodes rise, brighten, and the camera flies to frame them.

### Browser walkthrough

```bash
cd frontend && node walkthrough.mjs      # 2D flow: ingest → ask → citation
cd frontend && node walkthrough3d.mjs    # 3D: orbit/zoom/search/isolate/path + video
```

Both drive a real Chromium. `walkthrough3d.mjs` records **video** (WebGL runs on
SwiftShader in headless, so its frame rate is a floor, not representative).

## Deployment

Both halves are packaged but **not deployed** — this machine has no cloud
credentials.

| Artifact | Target |
| --- | --- |
| [Dockerfile](Dockerfile) | Backend image; runs `alembic upgrade head` then uvicorn. Includes `git` (ingestion shells out to `git clone`). |
| [render.yaml](render.yaml) | Render web service + managed Postgres 16 (pgvector available) |
| [fly.toml](fly.toml) | Fly.io alternative |
| [frontend/vercel.json](frontend/vercel.json) | Vercel; set `NEXT_PUBLIC_API_URL` to the API origin |

The image is verified to build and run:

```bash
docker build -t pathai-api .
docker run -p 8000:8000 -e DATABASE_URL=... -e VOYAGE_API_KEY=... -e ANTHROPIC_API_KEY=... pathai-api
```

Set `PATHAI_CORS_ORIGINS` to the deployed frontend origin (and/or
`PATHAI_CORS_ORIGIN_REGEX` for preview URLs).

> Ingestion jobs live in memory, so they do not survive a restart and a second
> API replica cannot see them. Fine for one node; swap in a real queue before
> scaling out.

## Not in this phase

Agent / LLM answer generation ([backend/agent/](backend/agent/)) and the
Next.js frontend ([frontend/](frontend/)) are placeholders. Phase 2 ends at
ranked, cited retrieval — nothing generates prose from these results yet.
