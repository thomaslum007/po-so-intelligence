"""Phase 6: LLM jobs with a fake model (no model runs in tests). Synthetic data only."""

from __future__ import annotations

import re

import pytest
from conftest import H, run_worker, upload, write_po
from fastapi.testclient import TestClient
from po_core.llm import FakeClient
from test_review import correct, order, setup_customer

from po_server.app import create_app

API = "/api/v1"
GOOD = [{"productCode": "TC-100", "size": "S", "quantity": "1,200"},
        {"productCode": "TC-100", "size": "M", "quantity": "800"},
        {"productCode": "TC-200", "size": "L", "quantity": "500"}]


class Model:
    """Answers by task; ``lines`` can be swapped to simulate a model that misreads or invents values."""

    def __init__(self):
        self.lines = [dict(x) for x in GOOD]
        self.prompts: list[str] = []

    def __call__(self, system, user, schema):
        self.prompts.append(user)
        if "read ONE page" in system:
            return {"header": {"poNumber": "T-1001", "poDate": "2026-12-01", "printedTotalQuantity": "2,500"},
                    "lines": self.lines}
        if "explain" in system:
            return {"explanation": "The value is not what the profile expects.", "checks": ["Look at the PO"]}
        row = int(re.search(r"r(\d+) \| ITEM SIZE QTY", user).group(1))
        return {"headerRow": row, "layout": "rowPerVariant", "sizeColumns": [], "totalRowLabel": "TOTAL",
                "columns": [{"heading": "ITEM", "field": "productCode"}, {"heading": "SIZE", "field": "size"},
                            {"heading": "QTY", "field": "quantity"}],
                "header": [{"field": "poNumber", "label": "PO NO."},
                           {"field": "poDate", "label": "DATE"}],
                "defaultUom": None}


@pytest.fixture
def model(monkeypatch):
    m = Model()
    monkeypatch.setattr("po_server.worker.make_llm", lambda s: FakeClient(m, model="fake-4b"))
    return m


@pytest.fixture
def llm(settings, model):
    s = settings.model_copy(update={"llm_engine": "ollama"})
    with TestClient(create_app(s), base_url="http://127.0.0.1") as c:
        yield c, s


@pytest.fixture
def doc(llm, tmp_path):
    client, s = llm
    setup_customer(client, tmp_path)
    d = upload(client, write_po(tmp_path / "po.pdf"), test_mode=False).json()["id"]
    run_worker(s)
    return d


def propose(client, s, d, page=1):
    r = client.post(f"{API}/documents/{d}/llm-proposal", headers=H,
                    json={"revision": order(client, d)["extraction_id"], "page": page})
    assert r.status_code == 202, r.text
    run_worker(s)
    job = client.get(f"{API}/llm-jobs/{r.json()['id']}").json()
    assert job["status"] == "done", job["error"]
    return job


def apply(client, d, jid, reason="compared with the PDF", **kw):
    return client.post(f"{API}/llm-jobs/{jid}/apply", headers=H,
                       json={"revision": order(client, d)["extraction_id"], "reason": reason, **kw})


def test_off_by_default(client, tmp_path, settings):
    assert client.get(f"{API}/health").json()["llm_engine"] == "none"
    setup_customer(client, tmp_path)
    d = upload(client, write_po(tmp_path / "po.pdf"), test_mode=False).json()["id"]
    run_worker(settings)
    r = client.post(f"{API}/documents/{d}/llm-proposal", headers=H,
                    json={"revision": order(client, d)["extraction_id"]})
    assert r.status_code == 409 and "off" in r.json()["detail"]


def test_proposal_applied_as_llm_corrections(llm, doc, model):
    client, s = llm
    job = propose(client, s, doc)
    out = job["output"]
    assert job["model"] == "fake-4b" and out["disagreements"] == [] and len(out["lines"]) == 3
    assert {c["check"]: c["status"] for c in out["reconciliation"]} == {"printedTotalQuantity": "ok",
                                                                         "parserRows": "ok"}
    assert "<untrusted>" in model.prompts[0]
    assert apply(client, doc, job["id"], reason="").status_code == 422  # a reason is required

    r = apply(client, doc, job["id"], header=False)
    assert r.status_code == 200, r.text
    o = r.json()
    assert [ln["key"] for ln in o["lines"]] == ["a1", "a2", "a3"]
    q = o["lines"][0]["cells"]["quantity"]
    assert q["value"] == "1200" and q["edit"]["source"] == "llm" and q["edit"]["llm_job_id"] == job["id"]
    assert q["provenance"]["method"] == "llm" and q["provenance"]["page"] == 1
    codes = [(i["code"], i["blocking"]) for i in o["issues"]]
    assert ("LLM_PROPOSED_VALUE", False) in codes and not any(c == "LLM_RECONCILIATION" for c, _ in codes)
    assert o["header"]["cells"]["poNumber"].get("edit") is None  # header not applied
    corr = client.get(f"{API}/documents/{doc}/corrections").json()
    assert {c["source"] for c in corr} == {"llm"} and {c["op"] for c in corr} == {"deleteLine", "addLine", "setLine"}
    assert client.get(f"{API}/llm-jobs/{job['id']}").json()["applied"][0]["lines"] is True
    # LLM-applied cells are not reviewer mappings: approving the order makes no dictionary suggestion
    assert client.post(f"{API}/documents/{doc}/approve", headers=H,
                       json={"revision": o["extraction_id"]}).status_code == 200
    assert client.get(f"{API}/suggestions", params={"customer": "TESTCO"}).json() == []


def test_disagreement_blocks_until_acknowledged(llm, doc, model):
    client, s = llm
    model.lines[2]["quantity"] = "600"  # not printed on the page: dropped by the evidence check
    job = propose(client, s, doc)
    assert [x["value"] for x in job["output"]["dropped"]] == ["600"]
    assert job["output"]["disagreements"]
    o = apply(client, doc, job["id"]).json()
    blocking = [i["code"] for i in o["issues"] if i["blocking"]]
    assert "LLM_RECONCILIATION" in blocking
    r = client.post(f"{API}/documents/{doc}/approve", headers=H, json={"revision": o["extraction_id"]})
    assert r.status_code == 409
    o = correct(client, doc, [{"op": "setLine", "line": "a3", "field": "quantity", "value": "500"},
                              {"op": "ackIssue", "field": "LLM_RECONCILIATION"}],
                reason="line 3 quantity read from the PDF: 500").json()
    assert not [i for i in o["issues"] if i["blocking"]]


def test_explain_issue(llm, doc, model):
    client, s = llm
    o = correct(client, doc, [{"op": "setLine", "line": "r2", "field": "size", "value": "ZZ"}]).json()
    issue = next(i for i in o["issues"] if i["line_no"] == 2 and i["field"] == "size")
    r = client.post(f"{API}/documents/{doc}/explain-issue", headers=H,
                    json={"revision": o["extraction_id"], "seq": issue["seq"]})
    assert r.status_code == 202, r.text
    run_worker(s)
    job = client.get(f"{API}/llm-jobs/{r.json()['id']}").json()
    assert job["status"] == "done" and job["output"]["source"] == "llm"
    assert "ZZ" in model.prompts[-1] and "TC-200" not in model.prompts[-1]


def test_bootstrap_creates_a_draft(llm, tmp_path, model):
    client, s = llm
    assert client.post(f"{API}/customers", headers=H, json={"code": "NEWCO", "name": "New customer"}).status_code \
        == 201
    ids = []
    for i in (1, 2):
        p = write_po(tmp_path / f"s{i}.pdf", po_number=f"N-{i}")
        r = client.post(f"{API}/customers/NEWCO/bootstrap-samples", headers=H, content=p.read_bytes(),
                        params={"filename": p.name})
        assert r.status_code == 201, r.text
        ids.append(r.json()["id"])
    assert client.post(f"{API}/customers/NEWCO/bootstrap", headers=H, json={"sample_ids": ids[:1]}).status_code \
        == 422
    r = client.post(f"{API}/customers/NEWCO/bootstrap", headers=H, json={"sample_ids": ids})
    assert r.status_code == 202, r.text
    run_worker(s)
    job = client.get(f"{API}/llm-jobs/{r.json()['id']}").json()
    assert job["status"] == "done", job["error"]
    assert job["output"]["problems"] == [] and [x["lines"] for x in job["output"]["samples"]] == [3, 3]
    p = client.get(f"{API}/profiles/{job['result_profile_id']}").json()
    assert (p["status"], p["version"], p["customer_code"]) == ("draft", 1, "NEWCO")
    assert p["profile"]["lineTable"]["columns"] == {"ITEM": "productCode", "SIZE": "size", "QTY": "quantity"}
    assert "Bootstrap assumptions" in p["profile"]["notes"] and "LLM job" in p["note"]
