"""Settings from ``PO_*`` environment variables. Defaults are safe: loopback only, no OCR, no network."""

from __future__ import annotations

import ipaddress
import os
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

REPO = Path(__file__).resolve().parents[3]

OcrEngine = Literal["none", "rapidocr", "tesseract"]
LlmEngine = Literal["none", "ollama"]


class Settings(BaseModel):
    model_config = ConfigDict(frozen=True)

    data_dir: Path = REPO / "data"
    profiles_dir: Path = REPO / "profiles"
    export_templates_dir: Path = REPO / "export-templates"  # seed templates, imported on start like profiles
    master_path: Path | None = None  # MasterData JSON; Phase 2 replaces this with imported master data
    web_dist: Path = REPO / "web" / "dist"
    host: str = "127.0.0.1"
    port: int = 8000
    max_upload_bytes: int = Field(default=25 * 1024 * 1024, gt=0)
    task_timeout_s: float = Field(default=600, gt=0)  # §4: ≤ 5 min per PO target; hard stop at 10 min
    task_max_attempts: int = Field(default=2, ge=1)
    ocr_engine: OcrEngine = "none"  # ADR-004 is proposed, not accepted: OCR is opt-in
    import_profiles_on_start: bool = True
    start_worker: bool = True
    # §16.6: approving with open blocking issues needs "a reviewer with override rights" and a reason. There are no
    # logins or roles yet (§4 Mode A), so this one switch decides whether any reviewer may override. Off by default.
    allow_blocking_override: bool = False
    # Phase 6 (ADR-011): local LLM assistance. Off by default; only a loopback URL is accepted.
    llm_engine: LlmEngine = "none"
    llm_model: str = "qwen3:4b"
    llm_url: str = "http://127.0.0.1:11434"
    llm_timeout_s: float = Field(default=900, gt=0)
    # §27 #13 (open): retention period for documents and exports. Only reported (po-server retention-report).
    retention_days: int | None = Field(default=None, ge=1)

    @field_validator("host")
    @classmethod
    def _loopback_only(cls, v: str) -> str:
        # §20: bind to localhost. Remote access needs authentication, which does not exist yet.
        if v != "localhost":
            try:
                if not ipaddress.ip_address(v).is_loopback:
                    raise ValueError
            except ValueError:
                raise ValueError(f"host {v!r} is not a loopback address; remote access is not supported") from None
        return v

    @field_validator("llm_url")
    @classmethod
    def _llm_loopback(cls, v: str) -> str:
        from po_core.llm.client import _loopback

        return _loopback(v)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "app.db"

    @property
    def documents_dir(self) -> Path:
        return self.data_dir / "documents"

    @property
    def tmp_dir(self) -> Path:
        return self.data_dir / "tmp"

    @property
    def exports_dir(self) -> Path:
        return self.data_dir / "exports"

    @property
    def log_dir(self) -> Path:
        return self.data_dir / "logs"

    @classmethod
    def from_env(cls, **overrides) -> Settings:
        env = {k[3:].lower(): v for k, v in os.environ.items() if k.startswith("PO_") and v != ""}
        known = {k: v for k, v in env.items() if k in cls.model_fields}
        return cls(**{**known, **overrides})
