"""Profile lifecycle (§8.1): draft → testing → pendingApproval → approved → retired.

- The ``status`` column is authoritative. The ``status`` inside the stored JSON is only what the author wrote; the
  worker replaces it with the column value before processing.
- Content can change only while a version is ``draft`` or ``testing`` (editing a ``testing`` version sends it back
  to ``draft``). Approved and retired content never changes (a trigger enforces it too).
- One active approved version per customer (``customers.active_profile_id``). Approving a version retires the
  previously active one. Rollback re-activates an earlier version that was approved before.
- The §23.3 regression gate arrives in Phase 5; until then approval records ``regression: "not run"``.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Any

from po_server.db import now, tx
from po_server.store import Conflict, NotFound, actor, audit

# action -> (allowed from-statuses, to-status)
TRANSITIONS: dict[str, tuple[tuple[str, ...], str]] = {
    "start-testing": (("draft",), "testing"),
    "submit-approval": (("testing",), "pendingApproval"),
    "withdraw": (("testing", "pendingApproval"), "draft"),
    "approve": (("pendingApproval",), "approved"),
    "retire": (("draft", "testing", "pendingApproval", "approved"), "retired"),
}


def _canonical(data: dict[str, Any]) -> bytes:
    return json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")


def _validated(data: Any) -> Any:
    from po_core.profiles.loader import profile_problems, validate_profile_data

    problems = profile_problems(data)
    if problems:
        raise Conflict("profile is invalid: " + "; ".join(f"{p['path']}: {p['message']}" for p in problems[:5]))
    return validate_profile_data(data)


def get(con: sqlite3.Connection, profile_id: int) -> sqlite3.Row:
    r = con.execute("SELECT p.*, c.code AS customer_code, c.active_profile_id = p.id AS is_active "
                    "FROM customer_profiles p JOIN customers c ON c.id = p.customer_id WHERE p.id = ?",
                    (profile_id,)).fetchone()
    if r is None:
        raise NotFound(f"profile {profile_id}")
    return r


def create_customer(con: sqlite3.Connection, code: str, name: str | None) -> int:
    with tx(con, immediate=True):
        if con.execute("SELECT 1 FROM customers WHERE code = ?", (code,)).fetchone():
            raise Conflict(f"customer {code} already exists")
        cid = con.execute("INSERT INTO customers (code, name, created_at) VALUES (?,?,?)",
                          (code, name, now())).lastrowid
        audit(con, "customer.create", "customer", cid, code=code)
    return cid


def create_version(con: sqlite3.Connection, customer_code: str, data: dict[str, Any] | None = None,
                   based_on_id: int | None = None, note: str | None = None) -> int:
    """A new draft version: from ``data``, or a copy of ``based_on_id``. The version number is assigned here."""
    c = con.execute("SELECT id FROM customers WHERE code = ?", (customer_code,)).fetchone()
    if c is None:
        raise NotFound(f"customer {customer_code!r}")
    if data is None:
        if based_on_id is None:
            raise Conflict("give the profile content or a version to copy")
        src = get(con, based_on_id)
        if src["customer_id"] != c["id"]:
            raise Conflict(f"profile {based_on_id} belongs to another customer")
        data = json.loads(src["profile_json"])
    assert data is not None
    if not isinstance(data, dict) or data.get("customerCode") != customer_code:
        raise Conflict(f"customerCode in the profile must be {customer_code}")
    with tx(con, immediate=True):
        version = (con.execute("SELECT MAX(version) FROM customer_profiles WHERE customer_id = ?",
                               (c["id"],)).fetchone()[0] or 0) + 1
        data = {**data, "profileVersion": version, "status": "draft"}
        _validated(data)
        raw = _canonical(data)
        sha = hashlib.sha256(raw).hexdigest()
        pid = con.execute(
            "INSERT INTO customer_profiles (customer_id, version, status, sha256, profile_json, source, imported_at, "
            "created_by, updated_at, based_on_id, note) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (c["id"], version, "draft", sha, raw.decode("utf-8"), "app", now(), actor(), now(), based_on_id,
             note)).lastrowid
        audit(con, "profile.create", "customer_profile", pid, customer=customer_code, version=version,
              based_on=based_on_id, sha256=sha, note=note)
    return pid


def update(con: sqlite3.Connection, profile_id: int, data: dict[str, Any], expected_sha256: str | None = None) -> str:
    """Replace the content of a draft or testing version. Returns the new status."""
    with tx(con, immediate=True):
        r = get(con, profile_id)
        if r["status"] not in ("draft", "testing"):
            raise Conflict(f"profile {profile_id} is {r['status']}; create a new version to change it")
        if expected_sha256 and expected_sha256 != r["sha256"]:
            raise Conflict("the profile was changed by someone else; reload it")
        if not isinstance(data, dict) or data.get("customerCode") != r["customer_code"]:
            raise Conflict(f"customerCode must stay {r['customer_code']}")
        data = {**data, "profileVersion": r["version"], "status": "draft"}
        _validated(data)
        raw = _canonical(data)
        sha = hashlib.sha256(raw).hexdigest()
        con.execute("UPDATE customer_profiles SET profile_json = ?, sha256 = ?, status = 'draft', updated_at = ? "
                    "WHERE id = ?", (raw.decode("utf-8"), sha, now(), profile_id))
        audit(con, "profile.update", "customer_profile", profile_id, sha256=sha, previous_sha256=r["sha256"],
              previous_status=r["status"])
    return "draft"


def transition(con: sqlite3.Connection, profile_id: int, action: str, note: str | None = None) -> str:
    if action == "rollback":
        return rollback(con, profile_id, note)
    if action not in TRANSITIONS:
        raise NotFound(f"action {action!r}")
    allowed, to = TRANSITIONS[action]
    with tx(con, immediate=True):
        r = get(con, profile_id)
        if r["status"] not in allowed:
            raise Conflict(f"profile {profile_id} is {r['status']}; '{action}' needs {' or '.join(allowed)}")
        detail: dict[str, Any] = {"from": r["status"], "to": to, "note": note}
        if action == "approve":
            # §8.1 / §23.3 regression gate. Separation of duties needs logins (§4 Mode B).
            from po_server.learning_store import gate

            _validated(json.loads(r["profile_json"]))
            checked = gate(con, r)
            prev = con.execute("SELECT active_profile_id FROM customers WHERE id = ?",
                               (r["customer_id"],)).fetchone()[0]
            if prev is not None:
                con.execute("UPDATE customer_profiles SET status = 'retired', retired_at = ? WHERE id = ?",
                            (now(), prev))
            con.execute("UPDATE customer_profiles SET status = 'approved', approved_by = ?, approved_at = ? "
                        "WHERE id = ?", (actor(), now(), profile_id))
            con.execute("UPDATE customers SET active_profile_id = ? WHERE id = ?", (profile_id, r["customer_id"]))
            detail |= {"previous_active": prev, **checked}
        elif action == "retire":
            con.execute("UPDATE customer_profiles SET status = 'retired', retired_at = ? WHERE id = ?",
                        (now(), profile_id))
            if r["is_active"]:
                con.execute("UPDATE customers SET active_profile_id = NULL WHERE id = ?", (r["customer_id"],))
                detail["was_active"] = True
        else:
            con.execute("UPDATE customer_profiles SET status = ?, updated_at = ? WHERE id = ?",
                        (to, now(), profile_id))
        audit(con, f"profile.{action}", "customer_profile", profile_id, **detail)
    return to


def rollback(con: sqlite3.Connection, profile_id: int, note: str | None = None) -> str:
    """Make an earlier, previously approved version the active one again (§8.1). Content is unchanged."""
    with tx(con, immediate=True):
        r = get(con, profile_id)
        if r["approved_at"] is None:
            raise Conflict(f"profile {profile_id} was never approved; only approved versions can be rolled back to")
        if r["is_active"]:
            raise Conflict(f"profile {profile_id} is already the active version")
        prev = con.execute("SELECT active_profile_id FROM customers WHERE id = ?", (r["customer_id"],)).fetchone()[0]
        if prev is not None:
            con.execute("UPDATE customer_profiles SET status = 'retired', retired_at = ? WHERE id = ?", (now(), prev))
        con.execute("UPDATE customer_profiles SET status = 'approved', retired_at = NULL WHERE id = ?", (profile_id,))
        con.execute("UPDATE customers SET active_profile_id = ? WHERE id = ?", (profile_id, r["customer_id"]))
        audit(con, "profile.rollback", "customer_profile", profile_id, previous_active=prev, note=note)
    return "approved"
