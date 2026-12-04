"""Versioned master data (§14) and customer pack overrides (§12.3) in SQLite.

An import becomes a ``master_versions`` row: ``draft`` when it has no errors (rows stored), ``invalid`` otherwise
(only the problem list is stored). Activating a draft retires the previous active version. Nothing is edited in place.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import asdict
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from po_server.db import now, tx
from po_server.store import Conflict, NotFound, actor, audit


def import_master(con: sqlite3.Connection, path: Path, source_name: str) -> int:
    from po_core.masterdata import read_master

    sha = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else _dir_sha(path)
    res = read_master(path)
    status = "draft" if res.ok else "invalid"
    problems = [asdict(p) for p in res.problems]
    with tx(con, immediate=True):
        vid = con.execute(
            "INSERT INTO master_versions (status, source_name, sha256, created_by, created_at, counts_json, "
            "problems_json) VALUES (?,?,?,?,?,?,?)",
            (status, source_name, sha, actor(), now(), json.dumps(res.counts), json.dumps(problems))).lastrowid
        if res.ok:
            m = res.master
            assert m is not None
            base = set(m.registry.base_uom_by_category.values())
            con.executemany("INSERT INTO master_uoms VALUES (?,?,?,?,?)",
                            [(vid, u.code, u.category, u.description, int(u.code in base))
                             for u in m.registry.uoms.values()])
            con.executemany("INSERT INTO master_products VALUES (?,?,?,?)",
                            [(vid, p.code, p.type, p.description) for p in m.products.values()])
            con.executemany("INSERT INTO master_variants VALUES (?,?,?,?,?,?)",
                            [(vid, v.sku_key, v.product_code, v.colour, v.size, json.dumps(v.sellable_uoms))
                             for v in m.variants.values()])
            con.executemany(
                "INSERT INTO master_pack_levels (version_id, item, from_uom, to_uom, factor, level_version, "
                "effective_from, effective_to) VALUES (?,?,?,?,?,?,?,?)",
                [(vid, lv.item, lv.from_uom, lv.to_uom, str(lv.factor), lv.version, _d(lv.effective_from),
                  _d(lv.effective_to)) for lv in m.pack_levels])
        audit(con, "master.import", "master_version", vid, source=source_name, sha256=sha, status=status,
              counts=res.counts, errors=len(res.errors))
    return vid


def _dir_sha(path: Path) -> str:
    h = hashlib.sha256()
    for f in sorted(path.glob("*.csv")):
        h.update(f.name.encode() + b"\0" + f.read_bytes())
    return h.hexdigest()


def _d(d: date | None) -> str | None:
    return None if d is None else d.isoformat()


def activate(con: sqlite3.Connection, version_id: int) -> None:
    with tx(con, immediate=True):
        v = con.execute("SELECT status FROM master_versions WHERE id = ?", (version_id,)).fetchone()
        if v is None:
            raise NotFound(f"master version {version_id}")
        if v["status"] == "invalid":
            raise Conflict(f"master version {version_id} has errors and cannot be activated")
        if v["status"] == "active":
            raise Conflict(f"master version {version_id} is already active")
        prev = con.execute("SELECT id FROM master_versions WHERE status = 'active'").fetchone()
        if prev:
            con.execute("UPDATE master_versions SET status = 'retired', retired_at = ? WHERE id = ?",
                        (now(), prev["id"]))
        con.execute("UPDATE master_versions SET status = 'active', activated_by = ?, activated_at = ? WHERE id = ?",
                    (actor(), now(), version_id))
        audit(con, "master.activate", "master_version", version_id, previous=prev["id"] if prev else None)


def active_version_id(con: sqlite3.Connection) -> int | None:
    r = con.execute("SELECT id FROM master_versions WHERE status = 'active'").fetchone()
    return None if r is None else r["id"]


def build(con: sqlite3.Connection, version_id: int, *, include_overrides: str = "approved",
          extra_override: dict | None = None, override_ids: list[int] | None = None):
    """MasterData for one stored version plus customer overrides: the currently ``approved`` ones, ``none``, or
    exactly ``override_ids`` whatever their status now (to rebuild an extraction with the data it used)."""
    from po_core.uom.masterdata import (
        CustomerPackOverride,
        MasterData,
        PackLevel,
        Product,
        UomDef,
        UomRegistry,
        Variant,
    )

    uoms = {r["code"]: UomDef(code=r["code"], category=r["category"], description=r["description"])
            for r in con.execute("SELECT * FROM master_uoms WHERE version_id = ?", (version_id,))}
    base = {r["category"]: r["code"] for r in con.execute(
        "SELECT category, code FROM master_uoms WHERE version_id = ? AND is_base = 1", (version_id,))}
    products = {r["code"]: Product(code=r["code"], type=r["type"], description=r["description"])
                for r in con.execute("SELECT * FROM master_products WHERE version_id = ?", (version_id,))}
    variants = {r["sku_key"]: Variant(sku_key=r["sku_key"], product_code=r["product_code"], colour=r["colour"],
                                      size=r["size"], sellable_uoms=json.loads(r["sellable_uoms_json"]))
                for r in con.execute("SELECT * FROM master_variants WHERE version_id = ?", (version_id,))}
    levels = [PackLevel(item=r["item"], from_uom=r["from_uom"], to_uom=r["to_uom"], factor=Decimal(r["factor"]),
                        version=r["level_version"], effective_from=r["effective_from"], effective_to=r["effective_to"])
              for r in con.execute("SELECT * FROM master_pack_levels WHERE version_id = ? ORDER BY id", (version_id,))]
    overrides = []
    sql = ("SELECT o.*, c.code AS customer_code FROM customer_pack_overrides o JOIN customers c "
           "ON c.id = o.customer_id")
    if override_ids is not None:
        marks = ",".join("?" * len(override_ids))
        rows = con.execute(f"{sql} WHERE o.id IN ({marks}) ORDER BY o.id", override_ids).fetchall() \
            if override_ids else []
    elif include_overrides == "none":
        rows = []
    else:
        rows = con.execute(f"{sql} WHERE o.status = 'approved' ORDER BY o.id").fetchall()
    for r in [*rows, *([extra_override] if extra_override else [])]:
        overrides.append(CustomerPackOverride(
            customer_code=r["customer_code"], item=r["item"], from_uom=r["from_uom"], to_uom=r["to_uom"],
            factor=Decimal(r["factor"]), version=r["level_version"], effective_from=r["effective_from"],
            effective_to=r["effective_to"], approved=True))
    reg = UomRegistry(uoms=uoms, base_uom_by_category=base)  # type: ignore[arg-type]
    return MasterData(version=f"v{version_id}", registry=reg, products=products, variants=variants,
                      pack_levels=levels, overrides=overrides)


def approved_override_ids(con: sqlite3.Connection) -> list[int]:
    return [r[0] for r in con.execute("SELECT id FROM customer_pack_overrides WHERE status = 'approved' ORDER BY id")]


# ---------------------------------------------------------------------------
# Customer pack overrides
# ---------------------------------------------------------------------------


def _check_override(con: sqlite3.Connection, customer_code: str, o: dict) -> None:
    from po_core.masterdata import override_conflicts

    vid = active_version_id(con)
    if vid is None:
        raise Conflict("no active master data version; import and activate one first")
    base = build(con, vid)
    if o["from_uom"] not in base.registry.uoms or o["to_uom"] not in base.registry.uoms:
        raise Conflict(f"UOM {o['from_uom']} or {o['to_uom']} is not in the active master data")
    if o["item"] not in base.products and o["item"] not in base.variants:
        raise Conflict(f"item {o['item']} is neither a product code nor a SKU key in the active master data")
    try:
        master = build(con, vid, extra_override={**o, "customer_code": customer_code})
    except ValueError as e:  # pydantic's model checks (ValidationError is a ValueError)
        raise Conflict(f"override is not valid with the active master data: {e.errors()[0]['msg']}"
                       if hasattr(e, "errors") else str(e)) from None
    problems = override_conflicts(master, customer_code)
    if problems:
        raise Conflict("override makes conversions inconsistent: " + "; ".join(problems))


def create_override(con: sqlite3.Connection, customer_code: str, *, item: str, from_uom: str, to_uom: str,
                    factor: str, reason: str | None, effective_from: str | None = None) -> int:
    c = con.execute("SELECT id FROM customers WHERE code = ?", (customer_code,)).fetchone()
    if c is None:
        raise NotFound(f"customer {customer_code!r}")
    try:
        f = Decimal(factor.strip())
    except (InvalidOperation, AttributeError):
        raise Conflict(f"factor {factor!r} is not an exact decimal number") from None
    if not f.is_finite() or f <= 0:
        raise Conflict("factor must be a positive number")
    if from_uom == to_uom:
        raise Conflict("from_uom and to_uom must differ")
    if effective_from:
        date.fromisoformat(effective_from)
    prev = con.execute("SELECT MAX(level_version) FROM customer_pack_overrides WHERE customer_id = ? AND item = ? "
                       "AND from_uom = ? AND to_uom = ?", (c["id"], item, from_uom, to_uom)).fetchone()[0]
    o = {"item": item, "from_uom": from_uom, "to_uom": to_uom, "factor": str(f), "level_version": (prev or 0) + 1,
         "effective_from": effective_from, "effective_to": None}
    _check_override(con, customer_code, o)
    with tx(con, immediate=True):
        oid = con.execute(
            "INSERT INTO customer_pack_overrides (customer_id, item, from_uom, to_uom, factor, level_version, "
            "effective_from, effective_to, status, reason, created_by, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (c["id"], item, from_uom, to_uom, str(f), o["level_version"], effective_from, None, "draft", reason,
             actor(), now())).lastrowid
        audit(con, "override.create", "pack_override", oid, customer=customer_code, item=item, from_uom=from_uom,
              to_uom=to_uom, factor=str(f), reason=reason)
    return oid


def set_override_status(con: sqlite3.Connection, override_id: int, action: str) -> str:
    r = con.execute("SELECT o.*, c.code AS customer_code FROM customer_pack_overrides o JOIN customers c "
                    "ON c.id = o.customer_id WHERE o.id = ?", (override_id,)).fetchone()
    if r is None:
        raise NotFound(f"pack override {override_id}")
    if action == "approve":
        if r["status"] != "draft":
            raise Conflict(f"override {override_id} is {r['status']}")
        _check_override(con, r["customer_code"], dict(r))  # master data may have changed since it was created
        with tx(con, immediate=True):
            # an approved override for the same pair is superseded by the new one
            con.execute("UPDATE customer_pack_overrides SET status = 'retired', retired_at = ? WHERE customer_id = ? "
                        "AND item = ? AND from_uom = ? AND to_uom = ? AND status = 'approved'",
                        (now(), r["customer_id"], r["item"], r["from_uom"], r["to_uom"]))
            con.execute("UPDATE customer_pack_overrides SET status = 'approved', approved_by = ?, approved_at = ? "
                        "WHERE id = ?", (actor(), now(), override_id))
            audit(con, "override.approve", "pack_override", override_id)
        return "approved"
    if action == "retire":
        if r["status"] == "retired":
            raise Conflict(f"override {override_id} is already retired")
        with tx(con, immediate=True):
            con.execute("UPDATE customer_pack_overrides SET status = 'retired', retired_at = ? WHERE id = ?",
                        (now(), override_id))
            audit(con, "override.retire", "pack_override", override_id)
        return "retired"
    raise ValueError(action)
