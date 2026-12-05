"""Configuration for the CMS.

Everything is environment-overridable so the same image runs locally and in a
container. No secrets are read here beyond the database URL.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[2]
VAR_DIR = Path(os.getenv("CMS_VAR_DIR", BASE_DIR / "var"))


def _int(name: str, default: int) -> int:
    raw = os.getenv(name)
    return int(raw) if raw else default


@dataclass(frozen=True)
class Settings:
    app_name: str = "Unstop Credit Management System"
    api_prefix: str = "/api/cms/v1"
    environment: str = os.getenv("CMS_ENV", "local")
    database_url: str = os.getenv("CMS_DATABASE_URL", f"sqlite:///{VAR_DIR / 'cms.db'}")

    #: Institution timezone. All internal timestamps are UTC; schedules and
    #: statements are computed in this zone.
    timezone: str = os.getenv("CMS_TIMEZONE", "Asia/Kolkata")
    default_currency: str = "INR"

    #: GST applied to fee/interest postings unless the fee definition overrides.
    default_gst_bp: int = _int("CMS_GST_BP", 1800)  # 18.00% in basis points

    #: Engine limits (basis points, 10000 = 100%).
    min_due_bp: int = _int("CMS_MIN_DUE_BP", 500)
    min_due_floor_paise: int = _int("CMS_MIN_DUE_FLOOR_PAISE", 20000)  # 200.00

    #: Swagger/OpenAPI is part of the contract, not a debugging extra. Expose it
    #: by default locally, and switch it off in a deployed environment.
    expose_docs: bool = os.getenv("CMS_EXPOSE_DOCS", "1") == "1"

    #: When set, callers must sign X-Actor with HMAC-SHA256 under this secret.
    actor_secret: str | None = os.getenv("CMS_ACTOR_SECRET") or None

    #: When true, modules and features are enforced server-side from the caller's
    #: role. Off locally so the demo console works without a login.
    enforce_rbac: bool = os.getenv("CMS_ENFORCE_RBAC", "0") == "1"

    #: Transcripts, tool-call traces and spans older than this are purged; session
    #: summaries, voice actions and CMS records are kept. Confirm with compliance.
    transcript_retention_days: int = _int("CMS_TRANSCRIPT_RETENTION_DAYS", 90)

    #: Caller verification (DOB plus card or mobile last four).
    verification_max_attempts: int = _int("CMS_VERIFY_MAX_ATTEMPTS", 3)
    verification_cooldown_failures: int = _int("CMS_VERIFY_COOLDOWN_FAILURES", 5)
    verification_cooldown_hours: int = _int("CMS_VERIFY_COOLDOWN_HOURS", 24)
    verification_resume_minutes: int = _int("CMS_VERIFY_RESUME_MINUTES", 5)

    #: One time budget per voice turn, shared by every step; each step also has its own
    #: limit, and the overall deadline beats every retry policy.
    harness_turn_deadline_s: float = float(os.getenv("HARNESS_TURN_DEADLINE_S", "15"))
    harness_coordinator_timeout_s: float = float(os.getenv("HARNESS_COORDINATOR_TIMEOUT_S", "4"))
    harness_specialist_timeout_s: float = float(os.getenv("HARNESS_SPECIALIST_TIMEOUT_S", "10"))
    harness_compose_timeout_s: float = float(os.getenv("HARNESS_COMPOSE_TIMEOUT_S", "4"))
    harness_reserve_s: float = float(os.getenv("HARNESS_RESERVE_S", "1.5"))
    #: A turn's lease outlives its deadline by this much before another worker may take over.
    harness_lease_grace_s: float = float(os.getenv("HARNESS_LEASE_GRACE_S", "10"))

    #: How long a caller has to say yes to a read-back before it lapses.
    confirmation_ttl_seconds: int = _int("CMS_CONFIRMATION_TTL_SECONDS", 120)

    #: Browser origins allowed to call the API. The console is same-origin, so the
    #: default is the local UI rather than "*".
    allowed_origins: list[str] = field(default_factory=lambda: [
        origin.strip()
        for origin in os.getenv(
            "CMS_ALLOWED_ORIGINS",
            "http://127.0.0.1:8010,http://localhost:8010,http://127.0.0.1:49160"
        ).split(",")
        if origin.strip()
    ])


settings = Settings()
