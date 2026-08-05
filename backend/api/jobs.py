"""In-process job registry for background ingestion.

`POST /ingest` runs the whole pipeline synchronously, which is fine for a
script but leaves a browser staring at a spinner with no idea whether anything
is happening. This runs the same pipeline on a worker thread and publishes
stage-by-stage progress that the UI can poll.

Deliberately in-memory: jobs do not survive a restart, and a second API process
would not see them. That is the right trade for a single-node demo; the swap is
a real queue (Celery/RQ/arq) with the same public shape.
"""

from __future__ import annotations

import logging
import threading
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

log = logging.getLogger(__name__)

# Ordered so the UI can render a stepper without hardcoding the list.
STAGES = ["queued", "cloning", "parsing", "graph", "persisting", "embedding", "done"]


@dataclass
class IngestJob:
    id: str
    repo_url: str
    embed: bool
    stage: str = "queued"
    message: str = "Waiting to start"
    files_parsed: int = 0
    symbols: int = 0
    edges: int = 0
    chunks_embedded: int = 0
    chunks_total: int = 0
    repo_id: int | None = None
    error: str | None = None
    summary: dict | None = None
    started_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    finished_at: str | None = None

    @property
    def done(self) -> bool:
        return self.stage == "done" or self.error is not None

    def to_dict(self) -> dict:
        payload = asdict(self)
        payload["done"] = self.done
        payload["stages"] = STAGES
        return payload


class JobRegistry:
    def __init__(self) -> None:
        self._jobs: dict[str, IngestJob] = {}
        self._lock = threading.Lock()

    def create(self, repo_url: str, embed: bool) -> IngestJob:
        job = IngestJob(id=uuid.uuid4().hex[:12], repo_url=repo_url, embed=embed)
        with self._lock:
            self._jobs[job.id] = job
        return job

    def get(self, job_id: str) -> IngestJob | None:
        with self._lock:
            return self._jobs.get(job_id)

    def update(self, job_id: str, **fields) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            for key, value in fields.items():
                setattr(job, key, value)

    def run(self, job: IngestJob) -> None:
        """Execute the pipeline on a worker thread, publishing progress."""
        thread = threading.Thread(target=self._run, args=(job,), daemon=True)
        thread.start()

    def _run(self, job: IngestJob) -> None:
        # Imported here so the module stays importable without a DB present.
        from backend.db.session import session_scope
        from backend.pipeline import ingest_repo

        def progress(**fields) -> None:
            self.update(job.id, **fields)

        try:
            with session_scope() as session:
                result = ingest_repo(
                    job.repo_url, session=session, embed=job.embed, progress=progress
                )
                summary = result.summary()
                self.update(
                    job.id,
                    stage="done",
                    message="Ready",
                    repo_id=result.repo_id,
                    summary=summary,
                    finished_at=datetime.now(timezone.utc).isoformat(),
                )
        except Exception as exc:  # surfaced to the UI rather than swallowed
            log.exception("ingest job %s failed", job.id)
            self.update(
                job.id,
                error=str(exc),
                message="Ingestion failed",
                finished_at=datetime.now(timezone.utc).isoformat(),
            )


registry = JobRegistry()
