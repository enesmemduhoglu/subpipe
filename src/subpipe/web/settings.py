"""Web ayarları — hepsi ortam değişkeni (.env'e yazılabilir)."""

from __future__ import annotations

import os
from pathlib import Path


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


class Settings:
    def __init__(self) -> None:
        self.host = os.environ.get("SUBPIPE_HOST", "127.0.0.1")
        self.port = _int("SUBPIPE_PORT", 8765)
        self.jobs_dir = Path(os.environ.get("SUBPIPE_JOBS_DIR", "jobs"))
        self.retention_days = _int("SUBPIPE_RETENTION_DAYS", 7)
        self.max_upload_mb = _int("SUBPIPE_MAX_UPLOAD_MB", 2048)
        self.max_seconds = _int("SUBPIPE_MAX_SECONDS", 180)
        # Cloudflare Free tek istekte 100 MB kabul ediyor ve ~100 sn'de kesiyor.
        # 16 MB yavaş bir bağlantıda bile (5 Mbps ≈ 26 sn) rahat sığıyor.
        self.chunk_mb = _int("SUBPIPE_CHUNK_MB", 16)
        # Cloudflare Access JWT doğrulaması. Tünel üzerinden gelen istekler
        # bunlar tanımlı DEĞİLSE reddedilir — Access'i kurmadan açılan bir
        # tünel, API anahtarlarını herkese harcatırdı.
        self.cf_team_domain = os.environ.get("CF_ACCESS_TEAM_DOMAIN", "").strip()
        self.cf_aud = os.environ.get("CF_ACCESS_AUD", "").strip()

    @property
    def chunk_bytes(self) -> int:
        return self.chunk_mb * 1024 * 1024

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024
