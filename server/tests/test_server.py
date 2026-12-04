from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import time

import pytest
from conftest import FIXTURES, REPO, H, run_worker, upload, write_po
from fastapi.testclient import TestClient

from po_server import store
from po_server.app import create_app
from po_server.db import connect, migrate
from po_server.settings import Settings
from po_server.supervisor import Supervisor

# --- settings, database, profiles ----------------------------------------------------------------------------


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.10", "example.com"])
def test_only_loopback_bind_is_allowed(host):
    with pytest.raises(ValueError, match="loopback"):
        Settings(host=host)


def test_migrations_are_idempotent(settings):
    con = connect(settings.db_path)
    assert migrate(con) == [1, 2, 3, 4, 5, 6]
    assert migrate(con) == []
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"documents", "processing_tasks", "extractions", "order_lines", "validation_issues"} <= tables


def test_profile_versions_are_immutable(settings):
    con = connect(settings.db_path)
    migrate(con)
    assert store.import_profiles(con, settings.profiles_dir).added == ["TESTCO/v1.json"]
    assert store.import_profiles(con, settings.profiles_dir).unchanged == ["TESTCO/v1.json"]
    f = settings.profiles_dir / "TESTCO" / "v1.json"
    f.write_text(f.read_text(encoding="utf-8").replace("PO NO.", "ORDER NO."), encoding="utf-8")
    r = store.import_profiles(con, settings.profiles_dir)
    assert r.added == [] and "different content" in r.refused[0]


def test_invalid_profile_is_refused(settings):
    bad = settings.profiles_dir / "BADCO"
    bad.mkdir()
    (bad / "v1.json").write_text('{"customerCode": "BADCO", "lineTable": {"eval": "x"}}', encoding="utf-8")
    con = connect(settings.db_path)
    migrate(con)
    r = store.import_profiles(con, settings.profiles_dir)
    assert any(x.startswith("BADCO/v1.json: invalid") for x in r.refused)
    assert con.execute("SELECT COUNT(*) FROM customers WHERE code = 'BADCO'").fetchone()[0] == 0


# --- request guards ------------------------------------------------------------------------------------------


def test_state_changing_requests_need_client_header(client, po_pdf):
    r = client.post("/api/v1/documents/upload", content=po_pdf.read_bytes(),
                    params={"customer_code": "TESTCO", "filename": "x.pdf"})
    assert r.status_code == 403
    assert client.get("/api/v1/health").status_code == 200  # reads need no header


def test_foreign_host_header_is_rejected(settings):
    with TestClient(create_app(settings), base_url="http://evil.example") as c:
        assert c.get("/api/v1/health").status_code == 400


def test_health(client):
    r = client.get("/api/v1/health")
    h = r.json()
    assert h["database"] == "ok" and h["worker"] == "disabled" and h["ocr_engine"] == "none"
    assert r.headers["x-content-type-options"] == "nosniff"


# --- upload --------------------------------------------------------------------------------------------------


def test_upload_stores_original_by_hash_read_only(client, settings, po_pdf):
    r = upload(client, po_pdf, name="..\\..\\evil name.pdf")
    assert r.status_code == 201, r.text
    d = r.json()
    assert d["status"] == "queued" and d["customer_code"] == "TESTCO" and d["original_name"] == "evil name.pdf"
    stored = settings.data_dir / "documents" / d["sha256"][:2] / f"{d['sha256']}.pdf"
    assert stored.read_bytes() == po_pdf.read_bytes()
    assert not os.stat(stored).st_mode & stat.S_IWRITE
    assert client.get(f"/api/v1/documents/{d['id']}/file").content == po_pdf.read_bytes()
    assert not list(settings.tmp_dir.iterdir())  # no temp files left


def test_upload_rejections(client, settings, tmp_path, po_pdf):
    assert upload(client, po_pdf, customer="NOPE").status_code == 404
    txt = tmp_path / "x.pdf"
    txt.write_text("not a pdf")
    assert upload(client, txt).status_code == 415
    big = tmp_path / "big.pdf"
    big.write_bytes(b"%PDF-1.4\n" + b"0" * (settings.max_upload_bytes + 1))
    assert upload(client, big).status_code == 413
    assert client.get("/api/v1/documents").json() == []
    assert not list(settings.tmp_dir.iterdir())


# --- processing ----------------------------------------------------------------------------------------------


def test_upload_process_and_read_order(client, settings, po_pdf):
    doc = upload(client, po_pdf).json()
    assert run_worker(settings) == 1
    d = client.get(f"/api/v1/documents/{doc['id']}").json()
    assert d["status"] == "pending_review" and d["line_count"] == 3 and d["blocking_count"] == 0
    o = client.get(f"/api/v1/documents/{doc['id']}/order").json()
    assert o["header"]["cells"]["poNumber"]["value"] == "T-1001"
    assert [(ln["sku_key"], ln["ordered_quantity"], ln["ordered_uom"]) for ln in o["lines"]] == [
        ("TC-100-S", "1200", "PCS"), ("TC-100-M", "800", "PCS"), ("TC-200-L", "500", "PCS")]
    cell = o["lines"][0]["cells"]["quantity"]
    assert cell["raw"] == "1,200" and cell["value"] == "1200"  # raw and normalized side by side
    assert cell["provenance"]["method"] == "nativePdf" and cell["provenance"]["page"] == 1
    assert cell["provenance"]["bbox"] is not None
    assert [i["code"] for i in o["issues"]] == ["CHECK_NOT_EVALUATED"]
    assert o["pages"][0]["word_count"] > 10
    t = client.get("/api/v1/tasks").json()[0]
    assert t["status"] == "done" and t["attempts"] == 1


def test_production_upload_needs_an_approved_profile(client, settings, po_pdf):
    r = upload(client, po_pdf, test_mode=False)
    assert r.status_code == 409 and "no approved profile" in r.json()["detail"]
    pid = client.get("/api/v1/customers/TESTCO/profiles").json()[0]["id"]
    for action in ("start-testing", "submit-approval", "approve"):
        assert client.post(f"/api/v1/profiles/{pid}/{action}", headers=H).status_code == 200
    doc = upload(client, po_pdf, test_mode=False).json()
    assert doc["profile_status"] == "approved"
    run_worker(settings)
    codes = [i["code"] for i in client.get(f"/api/v1/documents/{doc['id']}/issues").json()]
    assert "PROFILE_NOT_APPROVED" not in codes


def test_profile_retired_before_processing_blocks_the_order(client, settings, po_pdf):
    """The worker uses the profile status from the database, not the one written in the JSON."""
    pid = client.get("/api/v1/customers/TESTCO/profiles").json()[0]["id"]
    for action in ("start-testing", "submit-approval", "approve"):
        client.post(f"/api/v1/profiles/{pid}/{action}", headers=H)
    doc = upload(client, po_pdf, test_mode=False).json()
    client.post(f"/api/v1/profiles/{pid}/retire", headers=H)
    run_worker(settings)
    assert client.get(f"/api/v1/documents/{doc['id']}").json()["status"] == "exception"
    codes = [i["code"] for i in client.get(f"/api/v1/documents/{doc['id']}/issues").json()]
    assert "PROFILE_NOT_APPROVED" in codes


def test_duplicate_file_and_po_number_are_flagged(client, settings, tmp_path, po_pdf):
    a = upload(client, po_pdf).json()
    run_worker(settings)
    b = upload(client, po_pdf).json()
    assert b["duplicate_of"] == [a["id"]]
    c = upload(client, write_po(tmp_path / "other.pdf", total="2500")).json()  # other file, same PO number
    run_worker(settings)
    codes_b = {i["code"] for i in client.get(f"/api/v1/documents/{b['id']}/issues").json()}
    codes_c = {i["code"] for i in client.get(f"/api/v1/documents/{c['id']}/issues").json()}
    assert {"DUPLICATE_DOCUMENT", "DUPLICATE_PO_NUMBER"} <= codes_b
    assert "DUPLICATE_PO_NUMBER" in codes_c and "DUPLICATE_DOCUMENT" not in codes_c


def test_reprocessing_creates_a_new_extraction(client, settings, po_pdf):
    doc = upload(client, po_pdf).json()
    run_worker(settings)
    first = client.get(f"/api/v1/documents/{doc['id']}/order").json()["extraction_id"]
    assert client.post(f"/api/v1/documents/{doc['id']}/process", headers=H).status_code == 202
    assert client.post(f"/api/v1/documents/{doc['id']}/process", headers=H).status_code == 409  # already queued
    run_worker(settings)
    second = client.get(f"/api/v1/documents/{doc['id']}/order").json()["extraction_id"]
    assert second != first
    con = connect(settings.db_path)
    assert con.execute("SELECT COUNT(*) FROM order_lines WHERE extraction_id = ?", (first,)).fetchone()[0] == 3


def test_cancel_queued_then_retry(client, settings, po_pdf):
    doc = upload(client, po_pdf).json()
    assert client.post(f"/api/v1/documents/{doc['id']}/cancel", headers=H).json()["status"] == "cancelled"
    assert client.get(f"/api/v1/documents/{doc['id']}").json()["status"] == "cancelled"
    assert run_worker(settings) == 0
    assert client.post(f"/api/v1/documents/{doc['id']}/retry", headers=H).status_code == 202
    assert run_worker(settings) == 1


def test_image_upload_fails_cleanly_without_ocr(client, settings, tmp_path):
    png = tmp_path / "scan.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\0" * 64)
    doc = upload(client, png).json()
    run_worker(settings)
    d = client.get(f"/api/v1/documents/{doc['id']}").json()
    assert d["status"] == "failed" and "need OCR" in d["error"]


def test_unreadable_pdf_marks_document_failed(client, settings, tmp_path):
    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"%PDF-1.4\n this is not a real pdf body")
    doc = upload(client, broken).json()
    run_worker(settings)
    d = client.get(f"/api/v1/documents/{doc['id']}").json()
    assert d["status"] == "failed" and d["error"]
    assert client.get(f"/api/v1/documents/{doc['id']}/order").status_code == 404


# --- recovery and supervision --------------------------------------------------------------------------------


def test_tasks_left_running_are_requeued_or_failed(client, settings, po_pdf):
    doc = upload(client, po_pdf).json()
    con = connect(settings.db_path)
    store.claim_task(con, pid=1)  # a worker that died mid-task
    assert store.recover_running(con) == [1]
    assert client.get(f"/api/v1/documents/{doc['id']}").json()["status"] == "queued"
    store.claim_task(con, pid=1)
    con.execute("UPDATE processing_tasks SET attempts = max_attempts")
    store.recover_running(con)
    assert client.get(f"/api/v1/documents/{doc['id']}").json()["status"] == "failed"


def _sleeper() -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])


def _pid_alive(pid: int) -> bool:
    if sys.platform != "win32":
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        return True
    out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
    return str(pid) in out


def test_kill_tree_also_kills_the_real_interpreter(tmp_path):
    """A venv python.exe on Windows is a launcher; the interpreter is its child and must die too. (On this
    machine the launcher already passes a plain kill on; kill_tree does not rely on that.)"""
    from po_server.supervisor import kill_tree

    pidfile = tmp_path / "pid"
    code = f"import os, time; open({str(pidfile)!r}, 'w').write(str(os.getpid())); time.sleep(60)"
    proc = subprocess.Popen([sys.executable, "-c", code])
    deadline = time.time() + 20
    while not (pidfile.exists() and pidfile.read_text()) and time.time() < deadline:
        time.sleep(0.1)
    real = int(pidfile.read_text())
    assert _pid_alive(real)
    kill_tree(proc)
    time.sleep(0.5)
    assert not _pid_alive(real)


def _fake_supervisor(settings) -> Supervisor:
    sup = Supervisor(settings)
    sup.proc = _sleeper()
    sup._spawn = lambda: setattr(sup, "proc", _sleeper())  # type: ignore[method-assign]
    return sup


def test_supervisor_kills_a_task_that_times_out(client, settings, po_pdf):
    doc = upload(client, po_pdf).json()
    con = connect(settings.db_path)
    sup = _fake_supervisor(settings.model_copy(update={"task_timeout_s": 0.01}))
    hung = sup.proc
    store.claim_task(con, pid=hung.pid)
    time.sleep(0.05)
    sup.check(con)
    assert hung.poll() is not None  # the hung worker was killed and replaced
    d = client.get(f"/api/v1/documents/{doc['id']}").json()
    assert d["status"] == "failed" and "timed out" in d["error"]
    sup._kill()


def test_supervisor_stops_worker_on_cancel(client, settings, po_pdf):
    doc = upload(client, po_pdf).json()
    con = connect(settings.db_path)
    sup = _fake_supervisor(settings)
    busy = sup.proc
    t = store.claim_task(con, pid=busy.pid)
    assert client.post(f"/api/v1/tasks/{t['id']}/cancel", headers=H).json()["status"] == "cancel_requested"
    sup.check(con)
    assert busy.poll() is not None
    assert client.get(f"/api/v1/documents/{doc['id']}").json()["status"] == "cancelled"
    sup._kill()


def test_worker_crash_fails_its_task_even_though_pids_differ(client, settings, po_pdf):
    """The task records the interpreter's pid, the supervisor holds the launcher's: crash detection must not
    depend on them matching."""
    doc = upload(client, po_pdf).json()
    con = connect(settings.db_path)
    sup = _fake_supervisor(settings)
    store.claim_task(con, pid=sup.proc.pid + 1)
    sup._kill()  # the worker dies mid-task
    sup.check(con)
    d = client.get(f"/api/v1/documents/{doc['id']}").json()
    assert d["status"] == "failed" and "worker exited" in d["error"]
    sup._kill()


def test_supervisor_gives_up_on_a_worker_that_keeps_dying(settings):
    sup = Supervisor(settings)
    sup._spawn = lambda: setattr(sup, "proc", subprocess.Popen([sys.executable, "-c", "raise SystemExit(3)"]))  # type: ignore[method-assign]
    sup._spawn()
    con = connect(settings.db_path)
    migrate(con)
    for _ in range(10):
        sup.proc.wait(10)
        sup.check(con)
    assert sup.broken and "restarted" in sup.broken


def test_end_to_end_with_the_real_worker_process(settings, po_pdf):
    """Server + supervised worker subprocess, as `po-server serve` runs them."""
    s = settings.model_copy(update={"start_worker": True})
    with TestClient(create_app(s), base_url="http://127.0.0.1") as c:
        doc = upload(c, po_pdf).json()
        deadline = time.time() + 90
        st = "queued"
        while time.time() < deadline:
            st = c.get(f"/api/v1/documents/{doc['id']}").json()["status"]
            if st not in ("queued", "processing"):
                break
            time.sleep(0.3)
        assert st == "pending_review"
        assert c.get("/api/v1/health").json()["worker"] == "running"


# --- API contract --------------------------------------------------------------------------------------------


def test_openapi_document_is_up_to_date():
    from po_server.cli import openapi_document

    committed = json.loads((REPO / "docs" / "api" / "openapi.json").read_text(encoding="utf-8"))
    assert committed == openapi_document(), "regenerate with: po-server openapi docs/api/openapi.json"


def test_fixture_profile_is_synthetic():
    assert "not a real company" in (FIXTURES / "profiles" / "TESTCO" / "v1.json").read_text(encoding="utf-8")
