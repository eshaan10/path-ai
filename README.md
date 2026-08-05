# Path AI

Agentic codebase understanding: ingest a public GitHub repo, build a call and
import graph from it, and answer natural-language questions about its
architecture with `file:line` citations you can click through to real source.

```
repo URL ──► clone (shallow, temp dir)
         ──► walk file tree, filter to Python / TS / JS source
         ──► tree-sitter parse: functions, classes, imports, call sites
         ──► networkx DiGraph: nodes = files / symbols / external packages
                               edges = "calls" / "imports"
         ──► Postgres: repos / files / symbols / edges / call_sites / chunks
         ──► chunk by symbol ──► voyage-code-3 ──► pgvector
         ──► POST /retrieve : vector similarity blended with graph adjacency
         ──► POST /ask      : Claude answers from those chunks, citing file:line
         ──► Next.js UI     : 3D file-level graph + chat drawer + source drawer
```

Every symbol carries `file`, `start_line`, `end_line`; every edge carries
**every** `file:line` where the relationship is written. That is the citation
substrate the agent and the UI both draw on.

![file-level view](docs/media/marketedge-file-level.png)

## Layout

| Path | Role |
| --- | --- |
| [backend/ingest/](backend/ingest/) | [clone.py](backend/ingest/clone.py) — shallow clone + URL validation; [walk.py](backend/ingest/walk.py) — file-tree walk and filtering |
| [backend/graph/](backend/graph/) | [parser.py](backend/graph/parser.py) — tree-sitter extraction; [resolve.py](backend/graph/resolve.py) — import/call resolution + confidence; [builder.py](backend/graph/builder.py) — networkx assembly |
| [backend/db/](backend/db/) | [models.py](backend/db/models.py) — SQLAlchemy schema; [writer.py](backend/db/writer.py) — persist/load + PageRank centrality; `migrations/` — Alembic |
| [backend/embed/](backend/embed/) | [chunker.py](backend/embed/chunker.py) — symbol-level chunking; [embedder.py](backend/embed/embedder.py) — Voyage + offline fallback; [indexer.py](backend/embed/indexer.py) — embed & store; [retriever.py](backend/embed/retriever.py) — hybrid ranking |
| [backend/agent/](backend/agent/) | [tools.py](backend/agent/tools.py) — semantic + structural tools; [prompts.py](backend/agent/prompts.py) — grounding/citation rules; [loop.py](backend/agent/loop.py) — agent loop |
| [backend/api/](backend/api/) | [main.py](backend/api/main.py) — FastAPI app; [jobs.py](backend/api/jobs.py) — background ingestion with progress |
| [backend/pipeline.py](backend/pipeline.py) | Orchestrates clone → parse → graph → persist → embed |
| [frontend/](frontend/) | Next.js app — [app/page.tsx](frontend/app/page.tsx) onboarding; [app/repo/[id]](frontend/app/repo/) workspace; [lib/scene.ts](frontend/lib/scene.ts) file/symbol scene model; [components/](frontend/components/) graph, chat, source drawer |
| [scripts/](scripts/) | `smoke_test.py`, `retrieval_eval.py`, `agent_eval.py` |

## Setup

Requires Python 3.11+, Node 20+, and Docker.

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
pip install -e .                     # optional; scripts work without it

cp .env.example .env                 # add VOYAGE_API_KEY and ANTHROPIC_API_KEY
docker compose up -d --wait          # start Postgres + pgvector
alembic upgrade head                 # create the schema
```

```bash
# backend
PATHAI_CORS_ORIGINS=http://localhost:3000 uvicorn backend.api.main:app --reload

# frontend
cd frontend && npm install
cp .env.local.example .env.local     # NEXT_PUBLIC_API_URL=http://localhost:8000
npm run dev                          # http://localhost:3000
```

### Local Postgres via Docker

[docker-compose.yml](docker-compose.yml) defines a `pgvector/pgvector:pg15`
service (postgres:15 plus the pgvector extension) — container
`pathai-postgres`, database `pathai`, user/password `postgres`/`postgres`, host
port 5432 — storing data in the named volume `pathai_pgdata`.

```bash
docker compose up -d --wait   # --wait blocks until the healthcheck passes
docker compose logs -f postgres
docker compose down           # stop; data survives in the named volume
docker compose down -v        # stop AND delete the volume — wipes the database
docker exec -it pathai-postgres psql -U postgres -d pathai
```

After a `down -v` (or any fresh volume) re-run `alembic upgrade head`.

`DATABASE_URL` is defined once, in [backend/config.py](backend/config.py);
`alembic.ini`'s `sqlalchemy.url` is a placeholder that
[migrations/env.py](backend/db/migrations/env.py) overrides from that setting.

> The container binds host port 5432. If a local Homebrew Postgres is running,
> stop it first (`brew services stop postgresql@15`) or the bind will fail.

> Alembic autogenerate cannot reflect pgvector index types and will emit a
> `drop_index` for the HNSW index unless told otherwise —
> [migrations/env.py](backend/db/migrations/env.py) filters it out via
> `include_object`. Dropping it silently degrades every similarity search to a
> sequential scan.

## API

| Endpoint | Purpose |
| --- | --- |
| `POST /ingest` | `{"repo_url": ..., "embed": true}` → run the pipeline synchronously, return a summary |
| `POST /ingest/start` | Same, on a worker thread → job id |
| `GET /ingest/status/{job_id}` | Poll stage + counters (files, symbols, edges, chunks embedded) |
| `GET /graph/{repo_id}` | The persisted graph as JSON, with per-node centrality. `?kind=calls\|imports`, `?include_external=`, `?include_call_sites=`, `?min_confidence=` |
| `POST /retrieve` | `{"repo_id", "question", "mode": "hybrid"\|"vector"}` → ranked, cited chunks |
| `POST /ask` | `{"repo_id", "question", "history": [...]}` → answer + citations + retrieval path |
| `GET /source` | `?repo_id&path&start_line&end_line` → numbered source lines for a citation |
| `GET /repos` | List ingested repos (to find a `repo_id`) |
| `GET /health` | Liveness |

```bash
curl -X POST localhost:8000/ingest -H 'content-type: application/json' \
  -d '{"repo_url":"https://github.com/kennethreitz/records","embed":true}'

curl -X POST localhost:8000/ask -H 'content-type: application/json' \
  -d '{"repo_id":1,"question":"how does the database connection get opened"}'
```

Re-ingesting the same `(url, commit_sha)` replaces the previous snapshot rather
than duplicating it. **Embeddings belong to that snapshot**, so re-ingesting
without `embed: true` discards them and `/retrieve` and `/ask` return 409 until
you re-embed. The ingest log warns when this happens.

## Graph model

| Node kind | Id format | Example |
| --- | --- | --- |
| `file` | repo-relative path | `source/core/Ky.ts` |
| `symbol` | `path::QualifiedName` | `records.py::Record.export` |
| `module` | `py:<pkg>` / `npm:<pkg>` | `npm:react` |

**Edges** — `imports` (file → file/module) and `calls` (symbol/file → symbol).
Repeated relationships collapse into one edge with a `weight`, but **every**
occurrence is kept in `call_sites`, so `GET()` called at seven lines yields one
edge and seven citations.

### Confidence

Resolution has no type information, so it is rated rather than asserted. A bare
`foo()` is a *name lookup*, so it can only reach a definition declared at module
level or in an enclosing scope of the call site. A dotted `obj.foo()` is *member
access*, which lexical scope says nothing about.

| Level | Meaning |
| --- | --- |
| `high` | Unique, lexically visible definition — or `self.foo()` resolving inside the enclosing class |
| `medium` | Unique by name, but the receiver type or cross-file uniqueness is unverified |
| `low` | Name matched only by falling back past scope (callback parameters, factory-returned exports), or several candidates |

Low-confidence edges are kept for recall and flagged, never silently promoted.
Filter with `GET /graph/{id}?min_confidence=high`. The agent is required to name
them as unverified, and the UI gives them amber styling rather than the normal
citation treatment.

### Import resolution

Module paths are matched against a **suffix index**: every file registers each
trailing fragment of its path, so `backend/marketedge/db/models.py` also
registers `marketedge/db/models.py`, `db/models.py`, and `models.py`. An import
therefore resolves regardless of where the package root sits — `src/`,
`backend/`, or a monorepo package directory. The shallowest path wins when a
suffix is ambiguous.

This matters more than it sounds: before it existed, a repo whose packages lived
under `backend/` resolved **zero** internal imports and rendered as a
disconnected dust cloud.

### Known limits

- **Call resolution runs ~15–41%.** The remainder are calls into the standard
  library and third-party packages (`len`, `append`, `mapped_column`), which have
  no in-repo definition to point at. Resolution against in-repo symbols is the
  number that matters.
- Dynamic dispatch and re-exports (`export * from`) are not followed.
- JSX element usage (`<Button />`) is not recorded as a call edge.
- Files over 1 MB, and `.d.ts` / `.min.js` / bundled output, are skipped.
- `.prisma`, `.sql`, and `package.json` are not parsed, so the data model is
  invisible to the graph — a real blind spot for architecture questions.
- Import-derived retrieval links are file-level: every symbol in an imported
  file inherits the link. Damping limits the noise but does not remove it.

## Embeddings and retrieval

**Chunking** is by symbol, not fixed window — each chunk is one function,
method, or class, so every retrieval hit is directly citable as
`file:start-end`. Chunks carry the signature and any docstring or leading
comment. Symbols over `PATHAI_MAX_CHUNK_CHARS` split on line boundaries with a
small overlap. Files that declare no symbols get one whole-file chunk, so config
and entry points stay reachable.

**Hybrid retrieval** blends two signals per chunk rather than concatenating two
lists:

```
score = vector_similarity + graph_boost * max over seeds(seed_similarity * decay^hops * relation_weight)
```

Graph-adjacent candidates are scored with their *real* vector similarity, so a
neighbour that also reads well outranks one that is merely nearby. Call edges
carry full weight; import edges are file-level and so apply to every symbol in
the file, and are damped to ~0.45 to stop them flooding results. Symbol↔file
containment is a zero-cost hop — a change of granularity, not a step through the
architecture.

```bash
python scripts/retrieval_eval.py ReturnTrack   # hybrid vs pure vector, side by side
```

## The answering agent

`POST /ask` runs Claude (`claude-opus-5`, adaptive thinking) over the repo with
seven tools and returns the answer plus the citations it actually used.

**Semantic vs structural routing.** "How does X work" goes through `search_code`
(hybrid retrieval). "What calls X", "what does X import" are *exact* questions,
so they run as graph queries (`find_callers`, `find_callees`, `find_imports`) —
routing them through vector similarity would turn a fact into a guess.
`find_symbol`, `read_symbol` (symbols *and* whole files), and `repo_overview`
round out the set.

The system prompt requires every claim to come from a tool result, every claim
to carry a `file:line`, **all** call sites to be cited when an edge has several,
and an explicit "the retrieved context doesn't cover this" when the tools don't
answer the question.

The response carries `answer`, `citations` (with full `call_sites`), `retrieval`
(which tool produced what, for debugging), and `low_confidence_caveats`. Pass
prior turns in `history` for follow-ups like "what calls that?".

```bash
python scripts/agent_eval.py [repo-name ...]   # transcripts across all repos
```

Account-level failures are translated into an actionable **503** rather than a
generic 500 — missing key, invalid key, exhausted credit, or rate limit.

## The frontend

The **graph is the workspace**; chat is a collapsible drawer over it, and source
opens in a slide-over.

**Landing** takes a GitHub URL, starts a background job, and polls
`/ingest/status` — a stage stepper plus live file/symbol/edge counters and an
embedding progress bar, then routes to the workspace.

**Chat** renders `file:line` references as clickable chips; clicking one opens
the *real source* (from `GET /source`, padded with context lines) rather than a
GitHub link. Low-confidence claims get amber chips and a dedicated warning
block. A collapsible "how I got this" shows every tool call, its arguments, and
whether it was a graph query or semantic retrieval.

### The 3D graph

A force-directed Three.js scene via `react-force-graph-3d`.

> *Library choice:* r3f is a renderer binding, not a layout engine — pairing it
> with "use an existing 3D force-graph library rather than hand-rolling physics"
> pointed at `react-force-graph-3d`, which wraps Three.js and d3-force together.
> The cost is that the scene is imperative Three.js rather than r3f's
> declarative JSX.

**File-level by default.** The graph opens as one node per *file*, wired by
import relationships — a 392-symbol repo becomes 30 nodes. Clicking a file
expands it into its symbols; everything else stays collapsed, and call edges
crossing into a collapsed file aggregate onto that file's node. Isolated and
singly-connected nodes are hidden by default (`o` reveals them), and the layout
pulls loose nodes tight against their one connection instead of flinging them to
the rim.

![drilled into a file](docs/media/marketedge-drilled.png)

**Progressive disclosure.** Symbol labels are invisible at file zoom and fade in
as the camera closes. File labels are ranked by centrality — hubs stay legible
from a distance, the rest fade up as you approach, so a dense cluster doesn't
render as a pile of overlapping text.

**Topographic encoding.** `GET /graph/{id}` returns `centrality` per node —
weighted PageRank over the filtered graph, computed per request (see
[compute_centrality](backend/db/writer.py)). Elevation is pinned to centrality,
so the simulation only lays out X/Z and the topography can't drift. Centrality
also drives sphere radius and emissive intensity, so importance survives a
top-down viewing angle. Edge brightness encodes confidence (amber =
low/unverified), thickness encodes call-site count, and links are curved so
parallel runs stay distinguishable.

PageRank rather than raw degree: a symbol called once by something important
outranks one called five times by leaves.

| Interaction | |
| --- | --- |
| Orbit / zoom / pan | drag, scroll, right-drag — damped so motion decelerates |
| Hover | card follows the cursor, offset off the node and clamped to the viewport; debounced |
| Pin a card | shift-click, to compare two nodes |
| Click a file | expand into its symbols |
| Click a symbol | highlight neighbours, dim the rest, open a detail panel with **Explain this** |
| Search | `/` to focus; jumps to any file or symbol by name |
| Isolate | `i` — trim the scene to a node and its neighbours |
| Shortest path | select a node → `path` → pick a second (click or search) |
| Loose nodes | `o` toggles isolated / singly-connected nodes |
| Reset camera | `⎵` |
| Legend | `l` — confidence swatches double as edge filters |

Hovering a node dims every edge that doesn't touch it. Nodes carry an idle
glimmer whose depth and speed scale with centrality. An answer's cited nodes
brighten and the camera flies to frame them.

### Browser walkthroughs

```bash
cd frontend
node walkthrough.mjs      # ingest → ask → follow-up → citation → node click
node walkthrough3d.mjs    # orbit / zoom / search / isolate / path, records video
```

Both drive a real Chromium. WebGL runs on SwiftShader in headless, so recorded
frame rates are a floor, not representative. Captures land in
[docs/media/](docs/media/).

> There are **two** canvases on the workspace page — the graph and the minimap.
> `querySelector("canvas")` returns the minimap; select the largest one.

## Verified against

`python scripts/smoke_test.py [repo_url]` runs the pipeline, prints symbol
counts, sample citations and edges, then reloads the graph from Postgres and
asserts the persisted counts match the in-memory graph.

| Repo | Files | Symbols | Edges | Call sites | Internal imports | Call resolution |
| --- | --- | --- | --- | --- | --- | --- |
| `eshaan10/MarketEdge` | 48 | 392 | 779 | 991 | 98 | 41.0% |
| `sindresorhus/ky` | 53 | 378 | 422 | 1404 | 113 | 19.1% |
| `kennethreitz/records` | 8 | 102 | 118 | 134 | 3 | 30.7% |
| `eshaan10/ReturnTrack` | 34 | 81 | 139 | 240 | 27 | 15.2% |
| `eshaan10/kappasigmairvine` | 0 | 0 | 0 | 0 | 0 | — |

The last is a static HTML/CSS site with no parseable source — it ingests
cleanly and produces an empty graph, which is correct rather than a failure.

## Deployment

Both halves are packaged but **not deployed** — the development machine has no
cloud credentials.

| Artifact | Target |
| --- | --- |
| [Dockerfile](Dockerfile) | Backend image; runs `alembic upgrade head` then uvicorn. Includes `git` (ingestion shells out to `git clone`). |
| [render.yaml](render.yaml) | Render web service + managed Postgres 16 |
| [fly.toml](fly.toml) | Fly.io alternative |
| [frontend/vercel.json](frontend/vercel.json) | Vercel; set `NEXT_PUBLIC_API_URL` to the API origin |

The image is verified to build and run:

```bash
docker build -t pathai-api .
docker run -p 8000:8000 -e DATABASE_URL=... -e VOYAGE_API_KEY=... \
  -e ANTHROPIC_API_KEY=... -e PATHAI_CORS_ORIGINS=... pathai-api
```

> Ingestion jobs live in memory, so they do not survive a restart and a second
> API replica cannot see them. Fine for one node; swap in a real queue before
> scaling out.

## Rough edges

Honest list of what is known-imperfect:

- **Label collisions in the mid-density band.** Pinning elevation to centrality
  means similar-centrality nodes are coplanar and project onto each other from a
  fixed angle. Rotating separates them; a static first impression still has
  overlap. A real fix is screen-space label collision detection.
- **Clicking a node doesn't zoom as tightly as it should.** Several approaches
  were tried; `isolate` is the effective workaround.
- **Citation extraction can undercount.** The agent occasionally writes
  `— line 27` under a path header instead of `path:27`, and only the latter is
  extractable. Answers stay correct; a few chips don't render.
- **No streaming on `/ask`.** The composer locks for the full agent turn. The
  fix is SSE.
- **Embedding progress is coarse** — reported per Voyage batch, so a small repo
  jumps in two steps.
