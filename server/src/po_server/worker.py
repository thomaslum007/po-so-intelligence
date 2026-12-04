"""Document worker process (ADR-005): claims one task at a time and runs the deterministic pipeline.

Started and supervised by the server (``po_server.supervisor``); can also run alone:

    python -m po_server.worker [--once]

Document tasks never call an LLM. LLM jobs (ADR-011) run only if ``PO_LLM_ENGINE`` is set, after document tasks
and before regression runs. OCR runs only if ``PO_OCR_ENGINE`` is set (ADR-004 is still proposed).
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import time

from po_server import store
from po_server.db import connect, migrate
from po_server.logs import setup_logging
from po_server.settings import Settings

log = logging.getLogger("po_server.worker")


class _Capture:
    """Wraps a DocumentParserAdapter so the parsed pages can be stored next to the order."""

    def __init__(self, inner):
        self.inner = inner
        self.parsed = None

    def parse(self, path):
        self.parsed = self.inner.parse(path)
        return self.parsed


def make_parser(settings: Settings):
    from po_core.documents import PdfPlumberParser

    if settings.ocr_engine == "none":
        return PdfPlumberParser()
    from po_core.documents.ocr import OcrParser, find_tesseract, make_engine

    if settings.ocr_engine == "tesseract":
        exe = find_tesseract()
        if exe is None:
            raise RuntimeError("PO_OCR_ENGINE=tesseract but tesseract.exe was not found")
        return OcrParser(make_engine("tesseract", exe=exe))
    return OcrParser(make_engine(settings.ocr_engine))


def make_llm(settings: Settings):
    """The local model client, or None when LLM assistance is off. Tests replace this with a FakeClient."""
    if settings.llm_engine == "none":
        return None
    from po_core.llm import OllamaClient

    return OllamaClient(settings.llm_url, settings.llm_model, max_timeout=settings.llm_timeout_s)


def load_master(settings: Settings):
    """Fallback master data from a JSON file (``PO_MASTER_PATH``), used only when no version is active in the DB."""
    if settings.master_path is None:
        return None
    from po_core.uom.masterdata import MasterData

    return MasterData.model_validate_json(settings.master_path.read_text(encoding="utf-8"))


class MasterCache:
    """The active master version plus approved overrides, rebuilt only when either changes (§12, §14)."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.key: tuple | None = None
        self.master = None
        self._file = None
        self._file_loaded = False

    def get(self, con) -> tuple[object | None, int | None, list[int]]:
        from po_server import master_store

        vid = master_store.active_version_id(con)
        if vid is None:
            if not self._file_loaded:
                self._file, self._file_loaded = load_master(self.settings), True
            return self._file, None, []
        ids = master_store.approved_override_ids(con)
        key = (vid, tuple(ids))
        if key != self.key:
            self.master, self.key = master_store.build(con, vid), key
            log.info("master data v%s loaded with %d approved override(s)", vid, len(ids))
        return self.master, vid, ids


def run_task(con, settings: Settings, task, parser, masters: MasterCache) -> None:
    import po_core
    from po_core.pipeline import process_with_raw
    from po_core.profiles.loader import validate_profile_data
    from po_core.review import reconcile

    doc = con.execute("SELECT * FROM documents WHERE id = ?", (task["document_id"],)).fetchone()
    prof_row = con.execute("SELECT * FROM customer_profiles WHERE id = ?", (doc["profile_id"],)).fetchone()
    # The DB status is authoritative (§8.1); the JSON's own "status" is only what the author wrote.
    profile = validate_profile_data({**json.loads(prof_row["profile_json"]), "status": prof_row["status"]})
    master, master_vid, override_ids = masters.get(con)
    path = settings.data_dir / doc["storage_path"]
    if doc["content_type"] != "application/pdf" and settings.ocr_engine == "none":
        raise RuntimeError("image uploads need OCR; set PO_OCR_ENGINE (see ADR-004)")
    cap = _Capture(parser)
    t0 = time.perf_counter()
    raw, order = process_with_raw(path, profile, master, parser=cap, test_mode=bool(doc["test_mode"]),
                    existing_po_numbers=store.existing_po_numbers(con, doc["id"], doc["customer_id"]),
                    existing_hashes=store.existing_hashes(con, doc["id"], doc["sha256"]))
    order = order.model_copy(update={"document_hash": doc["sha256"]})
    secs = time.perf_counter() - t0
    eid = store.save_extraction(con, task_id=task["id"], document_id=doc["id"], profile_id=prof_row["id"],
                                order=order, parsed=cap.parsed, test_mode=bool(doc["test_mode"]), seconds=secs,
                                core_version=po_core.__version__, master_version_id=master_vid,
                                override_ids=override_ids, raw=raw,
                                reconciliation=reconcile(order, profile, has_master=master is not None))
    log.info("task %s document %s: extraction %s, %d lines, %d issues (%d blocking), %.1f s", task["id"], doc["id"],
             eid, len(order.lines), len(order.issues), sum(i.blocking for i in order.issues), secs)


def loop(settings: Settings, once: bool = False, poll_s: float = 1.0) -> int:
    from po_server.logs import quiet_document_libraries

    quiet_document_libraries()  # also when the worker runs without setup_logging (tests, embedding)
    con = connect(settings.db_path)
    migrate(con)
    parser = make_parser(settings)
    masters = MasterCache(settings)
    pid = os.getpid()
    from po_server import learning_store, llm_store

    llm = make_llm(settings)
    log.info("worker %s started (ocr=%s, llm=%s)", pid, settings.ocr_engine,
             settings.llm_engine if llm is None else f"{settings.llm_engine}:{llm.model}")
    learning_store.recover_runs(con)
    llm_store.recover_jobs(con)
    done = 0
    while True:
        task = store.claim_task(con, pid)
        if task is None:
            job = llm_store.claim_job(con, pid)  # LLM jobs wait behind document tasks
            if job is not None:
                llm_store.execute_job(con, settings, job, llm, parser)
                done += 1
                continue
            run = learning_store.claim_run(con, pid)  # regression runs wait behind document tasks
            if run is not None:
                learning_store.execute_run(con, settings, run, parser, masters)
                done += 1
                continue
            if once:
                return done
            time.sleep(poll_s)
            continue
        try:
            run_task(con, settings, task, parser, masters)
        except Exception as e:
            # Error text only: never document content (§20). Full traceback goes to the log at debug level.
            log.warning("task %s failed: %s", task["id"], type(e).__name__, exc_info=log.isEnabledFor(logging.DEBUG))
            store.finish_task(con, task["id"], "failed", f"{type(e).__name__}: {e}"[:500])
        done += 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true", help="process the queue, then exit")
    a = ap.parse_args()
    settings = Settings.from_env()
    setup_logging(settings, "worker")
    loop(settings, once=a.once)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
