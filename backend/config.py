"""Runtime configuration for Path AI.

Everything is env-driven so the same code runs locally and in CI.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

# Load the project-root .env before any setting is read. Real environment
# variables win, so a shell export still overrides the file.
load_dotenv(Path(__file__).resolve().parent.parent / ".env", override=False)

# Matches the `postgres` service in docker-compose.yml, which is the supported
# way to run the local database. Override with DATABASE_URL for anything else.
DEFAULT_DATABASE_URL = "postgresql+psycopg://postgres:postgres@localhost:5432/pathai"


def _default_database_url() -> str:
    return DEFAULT_DATABASE_URL


def _voyage_api_key() -> str | None:
    # VOAYAGE_API_KEY is a known misspelling in circulation; accept it so a
    # typo'd .env still works, but prefer the correct spelling.
    return os.environ.get("VOYAGE_API_KEY") or os.environ.get("VOAYAGE_API_KEY") or None


@dataclass(frozen=True)
class Settings:
    database_url: str = os.environ.get("DATABASE_URL") or _default_database_url()

    # Ingestion guardrails. Repos are untrusted input; keep the blast radius small.
    clone_depth: int = int(os.environ.get("PATHAI_CLONE_DEPTH", "1"))
    clone_timeout_seconds: int = int(os.environ.get("PATHAI_CLONE_TIMEOUT", "120"))
    max_file_bytes: int = int(os.environ.get("PATHAI_MAX_FILE_BYTES", str(1_000_000)))
    max_files: int = int(os.environ.get("PATHAI_MAX_FILES", "5000"))

    sql_echo: bool = os.environ.get("PATHAI_SQL_ECHO", "").lower() in {"1", "true"}

    # --- Phase 2: embeddings ---
    voyage_api_key: str | None = _voyage_api_key()
    embedding_model: str = os.environ.get("PATHAI_EMBED_MODEL", "voyage-code-3")
    # Must match the vector column width in the migration. voyage-code-3
    # supports 256/512/1024/2048; 1024 is its default.
    embedding_dimension: int = int(os.environ.get("PATHAI_EMBED_DIM", "1024"))
    embedding_batch_size: int = int(os.environ.get("PATHAI_EMBED_BATCH", "128"))
    # Voyage tier 1 (payment method on file) allows 2000 RPM / 3M TPM for
    # voyage-code-3; tiers 2 and 3 are 2x and 3x that. These sit under tier 1
    # so retries and a concurrent process cannot push us over.
    embedding_rpm: int = int(os.environ.get("PATHAI_EMBED_RPM", "1500"))
    embedding_tpm: int = int(os.environ.get("PATHAI_EMBED_TPM", "2000000"))
    # Per-request ceiling, independent of the per-minute budget: voyage-code-3
    # rejects a single request over ~120K tokens no matter how much TPM is left.
    embedding_max_request_tokens: int = int(
        os.environ.get("PATHAI_EMBED_MAX_REQUEST_TOKENS", "100000")
    )

    # Chunking. Characters, not tokens — cheap to measure and close enough,
    # since the split is only a guard against pathologically large symbols.
    max_chunk_chars: int = int(os.environ.get("PATHAI_MAX_CHUNK_CHARS", "6000"))
    chunk_overlap_lines: int = int(os.environ.get("PATHAI_CHUNK_OVERLAP_LINES", "8"))

    # --- Phase 2: hybrid retrieval blending ---
    graph_boost: float = float(os.environ.get("PATHAI_GRAPH_BOOST", "0.35"))
    graph_hop_decay: float = float(os.environ.get("PATHAI_GRAPH_HOP_DECAY", "0.55"))
    graph_max_hops: int = int(os.environ.get("PATHAI_GRAPH_MAX_HOPS", "2"))
    graph_seed_count: int = int(os.environ.get("PATHAI_GRAPH_SEEDS", "8"))

    # --- Phase 4: frontend ---
    # Comma-separated exact origins, plus a regex for preview deployments.
    cors_origins: tuple[str, ...] = tuple(
        o.strip()
        for o in os.environ.get(
            "PATHAI_CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000"
        ).split(",")
        if o.strip()
    )
    cors_origin_regex: str | None = os.environ.get("PATHAI_CORS_ORIGIN_REGEX") or None

    # --- Phase 3: answering agent ---
    anthropic_api_key: str | None = os.environ.get("ANTHROPIC_API_KEY") or None
    agent_model: str = os.environ.get("PATHAI_AGENT_MODEL", "claude-opus-5")
    agent_max_tokens: int = int(os.environ.get("PATHAI_AGENT_MAX_TOKENS", "16000"))

    @property
    def has_anthropic(self) -> bool:
        return bool(self.anthropic_api_key)

    @property
    def has_voyage(self) -> bool:
        return bool(self.voyage_api_key)


settings = Settings()
