"""Server test fixtures. Everything uses the synthetic TESTCO customer in tests/fixtures (no real POs)."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

REPO = Path(__file__).resolve().parents[2]
FIXTURES = REPO / "tests" / "fixtures"
sys.path.insert(0, str(FIXTURES))

from synthetic_po import write_po  # noqa: E402

from po_server.app import create_app  # noqa: E402
from po_server.settings import Settings  # noqa: E402

H = {"X-PO-Client": "1"}

__all__ = ["FIXTURES", "REPO", "H", "run_worker", "upload", "write_po"]


@pytest.fixture
def settings(tmp_path) -> Settings:
    prof = tmp_path / "profiles"
    shutil.copytree(FIXTURES / "profiles", prof)
    return Settings(data_dir=tmp_path / "data", profiles_dir=prof, start_worker=False, web_dist=tmp_path / "no-web")


@pytest.fixture
def client(settings):
    with TestClient(create_app(settings), base_url="http://127.0.0.1") as c:
        yield c


@pytest.fixture
def po_pdf(tmp_path) -> Path:
    return write_po(tmp_path / "po.pdf")


def upload(client, path: Path, customer="TESTCO", test_mode=True, name=None):
    return client.post("/api/v1/documents/upload", headers=H, content=path.read_bytes(),
                       params={"customer_code": customer, "filename": name or path.name,
                               "test_mode": str(test_mode).lower()})


def run_worker(settings) -> int:
    from po_server.worker import loop

    return loop(settings, once=True)
