"""Phase 7: backup/restore round trip, retention report, logs without document text. Synthetic data only."""

from __future__ import annotations

import logging
import os
import stat
from datetime import UTC, datetime, timedelta

import pytest
from conftest import H, run_worker, upload, write_po
from fastapi.testclient import TestClient
from test_review import order, setup_customer

from po_server import backup
from po_server.app import create_app
from po_server.cli import main as cli
from po_server.db import connect

API = "/api/v1"


@pytest.fixture
def approved(client, settings, tmp_path):
    setup_customer(client, tmp_path)
    d = upload(client, write_po(tmp_path / "po.pdf", po_number="T-7001"), test_mode=False).json()["id"]
    run_worker(settings)
    r = client.post(f"{API}/documents/{d}/approve", headers=H, json={"revision": order(client, d)["extraction_id"]})
    assert r.status_code == 200, r.text
    return d


def test_backup_restore_round_trip(client, settings, approved, tmp_path):
    before = order(client, approved)
    dest = tmp_path / "bk"
    m = backup.backup(settings, dest)
    assert m["schema_version"] == 6 and m["counts"]["documents"] == 1 and len(m["files"]) == 1
    assert backup.verify(dest) == []
    with pytest.raises(backup.BackupError, match="not empty"):
        backup.backup(settings, dest)

    # a damaged backup is refused before anything is restored
    bad = tmp_path / "bad"
    backup.backup(settings, bad)
    f = bad / m["files"][0]["path"]
    os.chmod(f, stat.S_IWRITE)
    f.write_bytes(b"%PDF-1.4 tampered")
    assert any("hash mismatch" in p for p in backup.verify(bad))
    fresh = settings.model_copy(update={"data_dir": tmp_path / "restored"})
    with pytest.raises(backup.BackupError, match="not intact"):
        backup.restore(fresh, bad)
    assert not fresh.db_path.exists()

    # restore into an empty data directory, then the app serves the same approved order and original
    r = backup.restore(fresh, dest)
    assert r["files"] == 1 and r["migrations_applied"] == []
    stored = fresh.data_dir / m["files"][0]["path"]
    assert not os.access(stored, os.W_OK)  # read-only again
    with TestClient(create_app(fresh), base_url="http://127.0.0.1") as c2:
        after = order(c2, approved)
        assert after["decision"]["decision"] == "approved"
        assert [ln["cells"]["quantity"]["value"] for ln in after["lines"]] == \
            [ln["cells"]["quantity"]["value"] for ln in before["lines"]]
        assert c2.get(f"{API}/documents/{approved}/file").content.startswith(b"%PDF")
    with pytest.raises(backup.BackupError, match="already has data"):
        backup.restore(fresh, dest)


def test_cli_backup_and_verify(settings, approved, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PO_DATA_DIR", str(settings.data_dir))
    assert cli(["backup", str(tmp_path / "cli-bk")]) == 0
    assert cli(["verify-backup", str(tmp_path / "cli-bk")]) == 0
    assert "intact" in capsys.readouterr().out
    assert cli(["retention-report"]) == 1  # no retention period configured: §27 #13 is open


def test_retention_report_never_lists_approved_orders(client, settings, approved, tmp_path):
    t = upload(client, write_po(tmp_path / "t.pdf", po_number="T-7002"), test_mode=True).json()["id"]
    run_worker(settings)
    con = connect(settings.db_path)
    later = datetime.now(UTC) + timedelta(days=400)
    rep = backup.retention_report(con, 365, now=later)
    assert [d["id"] for d in rep["documents"]] == [t]  # the test-mode one only
    assert backup.retention_report(con, 365)["documents"] == []  # nothing is old enough yet


def test_logs_carry_no_document_text(client, settings, tmp_path, caplog):
    setup_customer(client, tmp_path)
    caplog.set_level(logging.DEBUG)
    upload(client, write_po(tmp_path / "secret.pdf", po_number="SECRET-PO-991",
                            lines=[("ZZ-SECRET-CODE", "S", "1,234")], total="1,234"), test_mode=False)
    run_worker(settings)
    # everything the server and worker log (the test client's own request log is not the app's)
    text = "\n".join(r.getMessage() for r in caplog.records if not r.name.startswith("httpx"))
    assert "extraction" in text and "POST /api/v1/documents/upload 201" in text
    for leaked in ("SECRET-PO-991", "ZZ-SECRET-CODE", "1,234", "secret.pdf"):
        assert leaked not in text, leaked


def test_full_flow_offline(client, settings, tmp_path, monkeypatch):
    """§23.5 #15: upload -> process -> correct -> approve -> export with every non-loopback connection blocked.
    Any attempt is recorded and fails the test (server and worker run in this process here)."""
    import ipaddress
    import socket

    attempts: list[str] = []
    real_connect, real_getaddrinfo = socket.socket.connect, socket.getaddrinfo

    def local(host) -> bool:
        try:
            return host in ("localhost", "") or ipaddress.ip_address(host).is_loopback
        except ValueError:
            return False

    def connect(self, addr):
        if isinstance(addr, tuple) and not local(addr[0]):
            attempts.append(str(addr[0]))
            raise OSError("network blocked by test")
        return real_connect(self, addr)

    def getaddrinfo(host, *a, **kw):
        if isinstance(host, str) and not local(host):
            attempts.append(host)
            raise OSError("name resolution blocked by test")
        return real_getaddrinfo(host, *a, **kw)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)

    setup_customer(client, tmp_path)
    d = upload(client, write_po(tmp_path / "off.pdf", po_number="T-7100"), test_mode=False).json()["id"]
    run_worker(settings)
    o = order(client, d)
    r = client.post(f"{API}/documents/{d}/corrections", headers=H,
                    json={"revision": o["extraction_id"], "reason": "offline check",
                          "changes": [{"op": "setLine", "line": "r1", "field": "quantity", "value": "1200"}]})
    assert r.status_code == 200, r.text
    r = client.post(f"{API}/documents/{d}/approve", headers=H, json={"revision": r.json()["extraction_id"]})
    assert r.status_code == 200, r.text
    tid = next(t["id"] for t in client.get(f"{API}/export-templates").json() if t["name"] == "erp-order-lines")
    x = client.post(f"{API}/exports", headers=H, json={"template_id": tid})
    assert x.status_code == 201, x.text
    assert client.get(f"{API}/exports/{x.json()['id']}/file").status_code == 200
    assert attempts == []
