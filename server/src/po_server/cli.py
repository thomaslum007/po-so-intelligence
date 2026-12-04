"""``po-server`` command line: serve, migrate, import-profiles, import-master, activate-master, openapi, backup,
verify-backup, restore, retention-report."""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    from po_server.settings import Settings

    ap = argparse.ArgumentParser(prog="po-server")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve", help="run the API (127.0.0.1) and the supervised worker")
    sub.add_parser("migrate", help="create or upgrade the database")
    sub.add_parser("import-profiles", help="import profiles/<CUSTOMER>/v<N>.json")
    im = sub.add_parser("import-master", help="import a master data workbook (.xlsx) or CSV folder as a new version")
    im.add_argument("path")
    am = sub.add_parser("activate-master", help="make a master data version the active one")
    am.add_argument("version_id", type=int)
    o = sub.add_parser("openapi", help="write the OpenAPI document")
    o.add_argument("out")
    b = sub.add_parser("backup", help="copy the database, stored documents and exports into a new folder")
    b.add_argument("dest")
    vb = sub.add_parser("verify-backup", help="check every file of a backup against its manifest")
    vb.add_argument("src")
    rs = sub.add_parser("restore", help="restore a backup into an EMPTY data directory (stop the server first)")
    rs.add_argument("src")
    rr = sub.add_parser("retention-report", help="list what a retention period would remove (nothing is deleted)")
    rr.add_argument("--days", type=int, default=None, help="default: PO_RETENTION_DAYS")
    a = ap.parse_args(argv)
    settings = Settings.from_env()

    if a.cmd in ("backup", "verify-backup", "restore"):
        from po_server import backup

        try:
            if a.cmd == "backup":
                m = backup.backup(settings, Path(a.dest))
                print(f"backup written to {a.dest}: database (schema {m['schema_version']}), {len(m['files'])} files")
            elif a.cmd == "verify-backup":
                problems = backup.verify(Path(a.src))
                print("backup is intact" if not problems else "\n".join(problems))
                return 1 if problems else 0
            else:
                r = backup.restore(settings, Path(a.src))
                print(f"restored {r['files']} files and the database from the backup of {r['backup_created_at']}; "
                      f"migrations applied: {r['migrations_applied'] or 'none'}")
        except backup.BackupError as e:
            print(f"error: {e}")
            return 1
        return 0

    if a.cmd == "serve":
        import uvicorn

        from po_server.app import create_app
        from po_server.logs import setup_logging

        setup_logging(settings, "server")
        uvicorn.run(create_app(settings), host=settings.host, port=settings.port, log_level="info",
                    proxy_headers=False, server_header=False, access_log=False)  # app logs access without query
        return 0
    if a.cmd == "openapi":
        Path(a.out).write_text(json.dumps(openapi_document(), indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"wrote {a.out}")
        return 0

    from po_server import store
    from po_server.db import connect, migrate

    con = connect(settings.db_path)
    applied = migrate(con)
    if a.cmd == "migrate":
        print(f"applied migrations: {applied or 'none (up to date)'}")
        return 0
    if a.cmd == "retention-report":
        from po_server.backup import retention_report

        days = a.days if a.days is not None else settings.retention_days
        if days is None:
            print("no retention period set (PO_RETENTION_DAYS); §27 #13 is an open business decision")
            return 1
        print(json.dumps(retention_report(con, days), indent=1))
        return 0
    if a.cmd in ("import-master", "activate-master"):
        from po_server import master_store

        if a.cmd == "activate-master":
            try:
                master_store.activate(con, a.version_id)
            except (store.Conflict, store.NotFound) as e:
                print(f"error: {e}")
                return 1
            print(f"master data version {a.version_id} is active")
            return 0
        path = Path(a.path)
        if not path.exists():
            print(f"error: {path} does not exist")
            return 1
        vid = master_store.import_master(con, path, path.name)
        row = con.execute("SELECT status, counts_json, problems_json FROM master_versions WHERE id = ?",
                          (vid,)).fetchone()
        print(f"version {vid}: {row['status']}, counts {row['counts_json']}")
        for pr in json.loads(row["problems_json"]):
            where = ":".join(str(x) for x in (pr["sheet"], pr["row"], pr["column"]) if x is not None)
            print(f"  {pr['level']} {pr['code']} {where} {pr['message']}")
        return 0 if row["status"] == "draft" else 1
    r = store.import_profiles(con, settings.profiles_dir)
    print(f"added {r.added}\nunchanged {r.unchanged}\nrefused {r.refused}")
    return 1 if r.refused else 0


def openapi_document() -> dict:
    """Generated without touching the real data directory or starting a worker."""
    import tempfile

    from po_server.app import create_app
    from po_server.settings import Settings

    with tempfile.TemporaryDirectory() as d:
        app = create_app(Settings(data_dir=Path(d), start_worker=False, import_profiles_on_start=False,
                                  web_dist=Path(d) / "none"))
        return app.openapi()


if __name__ == "__main__":
    raise SystemExit(main())
