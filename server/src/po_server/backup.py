"""Backup, restore and retention report (§20: "backup and restore of database, documents and profiles").

- ``backup``: a consistent copy of the database (SQLite online backup API, safe while the server runs), the stored
  originals (documents and bootstrap samples) and the export files, plus ``manifest.json`` with the SHA-256 of every
  file. Profiles, master data, templates, corrections and the audit log all live in the database.
- ``restore``: only into a data directory with no database and no stored files (it never overwrites), after every
  hash in the manifest has been verified; then the database is integrity-checked and migrated forward.
- ``retention_report``: what a retention policy *would* remove (§27 #13 is an open business decision, so nothing is
  deleted). Approved orders and the audit log are never candidates.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from po_server.settings import Settings

MANIFEST = "manifest.json"
DIRS = ("documents", "exports")  # relative to the data directory


class BackupError(Exception):
    pass


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _files(root: Path) -> list[Path]:
    return sorted(p for d in DIRS if (root / d).is_dir() for p in (root / d).rglob("*") if p.is_file())


def backup(settings: Settings, dest: Path) -> dict[str, Any]:
    import po_server

    if not settings.db_path.exists():
        raise BackupError(f"no database at {settings.db_path}")
    if dest.exists() and any(dest.iterdir()):
        raise BackupError(f"{dest} is not empty; choose a new folder")
    dest.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(settings.db_path)
    dst = sqlite3.connect(dest / "app.db")
    try:
        src.backup(dst)  # consistent snapshot even while the server writes
        schema = dst.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
        tables = ("documents", "extractions", "customer_profiles", "master_versions", "exports", "audit_events")
        counts = {t: dst.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]  # fixed table names, not input
                  for t in tables
                  if dst.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone()}
    finally:
        dst.close()
        src.close()
    files = []
    for p in _files(settings.data_dir):
        rel = p.relative_to(settings.data_dir).as_posix()
        (dest / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(p, dest / rel)
        files.append({"path": rel, "sha256": _sha(dest / rel), "size": p.stat().st_size})
    manifest = {"created_at": datetime.now(UTC).isoformat(timespec="seconds"), "app_version": po_server.__version__,
                "schema_version": schema, "database": {"path": "app.db", "sha256": _sha(dest / "app.db")},
                "counts": counts, "files": files}
    (dest / MANIFEST).write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def verify(src: Path) -> list[str]:
    """Problems with a backup folder (empty list = every file is present with the recorded hash)."""
    mf = src / MANIFEST
    if not mf.exists():
        return [f"{mf} is missing"]
    m = json.loads(mf.read_text(encoding="utf-8"))
    problems = []
    for item in [m["database"], *m["files"]]:
        p = src / item["path"]
        if ".." in Path(item["path"]).parts or Path(item["path"]).is_absolute():
            problems.append(f"unsafe path in manifest: {item['path']}")
        elif not p.exists():
            problems.append(f"missing: {item['path']}")
        elif _sha(p) != item["sha256"]:
            problems.append(f"hash mismatch: {item['path']}")
    listed = {i["path"] for i in m["files"]}
    problems += [f"not in manifest: {p.relative_to(src).as_posix()}" for p in _files(src)
                 if p.relative_to(src).as_posix() not in listed]
    return problems


def restore(settings: Settings, src: Path) -> dict[str, Any]:
    from po_server.db import connect, migrate

    problems = verify(src)
    if problems:
        raise BackupError("backup is not intact: " + "; ".join(problems[:5]))
    if settings.db_path.exists() or _files(settings.data_dir):
        raise BackupError(f"{settings.data_dir} already has data; restore only into an empty data directory")
    m = json.loads((src / MANIFEST).read_text(encoding="utf-8"))
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src / "app.db", settings.db_path)
    for item in m["files"]:
        dest = settings.data_dir / item["path"]
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src / item["path"], dest)
        os.chmod(dest, stat.S_IREAD)  # originals and exports are read-only, as when first stored
    con = connect(settings.db_path)
    try:
        ok = con.execute("PRAGMA integrity_check").fetchone()[0]
        if ok != "ok":
            raise BackupError(f"restored database failed the integrity check: {ok}")
        applied = migrate(con)
    finally:
        con.close()
    return {"files": len(m["files"]), "schema_version": m["schema_version"], "migrations_applied": applied,
            "backup_created_at": m["created_at"]}


def retention_report(con: sqlite3.Connection, days: int, now: datetime | None = None) -> dict[str, Any]:
    """Candidates a retention policy of ``days`` would remove. Report only: nothing is deleted (§27 #13 open)."""
    cutoff = ((now or datetime.now(UTC)) - timedelta(days=days)).isoformat()
    docs = con.execute(
        "SELECT id, status, test_mode, uploaded_at FROM documents WHERE uploaded_at < ? "
        "AND (status IN ('rejected', 'failed') OR test_mode = 1) "
        "AND id NOT IN (SELECT document_id FROM regression_corpus) ORDER BY id", (cutoff,)).fetchall()
    exports = con.execute("SELECT id, at FROM exports WHERE at < ? ORDER BY id", (cutoff,)).fetchall()
    return {"days": days, "cutoff": cutoff,
            "documents": [{"id": r["id"], "status": r["status"], "test_mode": bool(r["test_mode"]),
                           "uploaded_at": r["uploaded_at"]} for r in docs],
            "export_files": [{"id": r["id"], "at": r["at"]} for r in exports],  # the export log itself stays
            "never": "approved orders, the audit log, the export log, profiles, master data and regression-corpus "
                     "documents"}
