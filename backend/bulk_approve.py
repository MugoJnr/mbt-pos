"""Approve many requests at once (3.1.113).

Each request goes through the same approval call as the single Approve
button: the same permission, PIN, stock, self-approval, and audit rules.
One failure never undoes another. Nothing is approved that the person could
not approve one at a time.
"""
from __future__ import annotations

import uuid

REVIEW_ROLES = ("manager", "admin", "superadmin")
HIGH_RISK_TYPES = {
    "void": "Sale voids",
    "backdated_sale": "Backdated sales",
    "debt_cancel": "Debt cancellations",
    "debt_delete": "Debt cancellations",
    "consumption_void": "Internal use voids",
    "supplier_void": "Supplier delivery voids",
    "supplier_backdate": "Backdated supplier deliveries",
}
_SOURCES = ("backdate", "approval", "stock", "delivery", "dated")


def _role(actor: dict) -> str:
    return str((actor or {}).get("role") or "").strip().lower()


def breakdown(items: list[dict]) -> dict:
    """Counts by request type and the high-risk types present."""
    counts: dict[str, dict] = {}
    for item in items:
        kind = str(item.get("type") or "")
        entry = counts.setdefault(kind, {"type": kind, "label": item.get("type_label") or kind, "count": 0})
        entry["count"] += 1
    risky = sorted({HIGH_RISK_TYPES[kind] for kind in counts if kind in HIGH_RISK_TYPES})
    return {
        "by_type": sorted(counts.values(), key=lambda row: (-row["count"], row["label"])),
        "high_risk": risky,
        "total": len(items),
    }


def select_items(api, actor: dict, items=None, filters=None) -> list[dict]:
    """The pending rows to approve. Explicit items must still be pending and decidable."""
    from backend.requests_centre import actionable_pending
    from desktop.utils.api_client import _db
    db = _db()
    try:
        pending = actionable_pending(db, actor, {} if items else (filters or {}))
    finally:
        db.close()
    if not items:
        return pending
    keyed = {(str(row["source"]), int(row["source_id"])): row for row in pending}
    chosen, seen = [], set()
    for raw in items:
        if not isinstance(raw, dict):
            continue
        source = str(raw.get("source") or raw.get("kind") or "").strip()
        try:
            source_id = int(raw.get("id") if raw.get("id") is not None else raw.get("source_id"))
        except (TypeError, ValueError):
            continue
        key = (source, source_id)
        if key in seen:
            continue
        seen.add(key)
        row = keyed.get(key)
        if row is None:
            chosen.append({
                "source": source, "source_id": source_id, "type": raw.get("type") or "",
                "type_label": raw.get("type_label") or source, "reference": raw.get("reference") or "",
                "_not_pending": True,
            })
        else:
            chosen.append(row)
    return chosen


def _approve_one(api, item: dict, *, pin: str, pin_username: str, note: str) -> dict:
    source = str(item.get("source") or "")
    source_id = int(item.get("source_id") or 0)
    if source == "backdate":
        return api.approve_backdate_request(source_id, None, note)
    if source == "stock":
        return api.review_stock_adjustment(source_id, "approved", note, pin=pin)
    if source == "delivery":
        return api.review_delivery_request(source_id, "approve", note, pin)
    if source == "dated":
        return api.approve_dated_action(source_id, note)
    if source == "approval":
        # Bulk never confirms a void over collected credit payments: that one
        # needs its own decision on the single Approve button.
        return api.execute_approval(
            source_id, "approve", pin=pin, note=note, pin_username=pin_username,
            confirm_credit_payments=False,
        )
    return {"error": "That request type cannot be approved here.", "status": 400}


def bulk_approve(api, actor: dict, data: dict | None = None) -> dict:
    """Approve the chosen or filtered pending requests one at a time."""
    from desktop.utils.api_client import _audit
    data = data or {}
    role = _role(actor)
    if role not in REVIEW_ROLES:
        return {"error": "Only a manager, admin, or Super Admin can approve requests.", "status": 403}
    items = data.get("items") if isinstance(data.get("items"), list) else None
    filters = data.get("filters") if isinstance(data.get("filters"), dict) else {}
    scope = "filtered" if (items or any(str(v or "").strip() for v in filters.values())) else "all"
    rows = select_items(api, actor, items, filters)
    pin = str(data.get("pin") or "").strip()
    pin_username = str(data.get("pin_username") or "").strip()
    note = str(data.get("note") or "").strip() or "Approved with other pending requests (bulk approve)."
    bulk_id = uuid.uuid4().hex
    approved, failed = [], []
    for item in rows:
        label = item.get("reference") or f"{item.get('source')}-{item.get('source_id')}"
        base = {
            "id": int(item.get("source_id") or 0),
            "source": item.get("source"),
            "kind": item.get("type") or "",
            "type_label": item.get("type_label") or "",
            "label": label,
        }
        if item.get("_not_pending"):
            failed.append({**base, "error": "This request is no longer waiting for your approval."})
            continue
        try:
            result = _approve_one(api, item, pin=pin, pin_username=pin_username, note=note) or {}
        except Exception as exc:  # one broken row never stops the rest
            result = {"error": f"Could not approve: {exc}"}
        if result.get("error") or result.get("success") is False:
            failed.append({**base, "error": str(result.get("error") or result.get("message") or "Not approved.")})
            continue
        approved.append(base)
        try:
            _audit(
                getattr(api, "_user_id", None), getattr(api, "_username", "") or "",
                "BULK_APPROVE_ITEM", "approvals",
                f"bulk={bulk_id} source={base['source']} id={base['id']} type={base['kind']} ref={label}",
            )
        except Exception:
            pass
    try:
        _audit(
            getattr(api, "_user_id", None), getattr(api, "_username", "") or "",
            "BULK_APPROVE", "approvals",
            f"bulk={bulk_id} scope={scope} approved={len(approved)} failed={len(failed)} total={len(rows)}",
        )
    except Exception:
        pass
    return {
        "success": True,
        "bulk_id": bulk_id,
        "scope": scope,
        "approved": approved,
        "failed": failed,
        "approved_count": len(approved),
        "failed_count": len(failed),
        "total": len(rows),
        "message": f"Approved {len(approved)} of {len(rows)}.",
    }


def preview(api, actor: dict, data: dict | None = None) -> dict:
    """What a bulk approve would include, for the confirmation step. Changes nothing."""
    data = data or {}
    if _role(actor) not in REVIEW_ROLES:
        return {"error": "Only a manager, admin, or Super Admin can approve requests.", "status": 403}
    items = data.get("items") if isinstance(data.get("items"), list) else None
    filters = data.get("filters") if isinstance(data.get("filters"), dict) else {}
    rows = [row for row in select_items(api, actor, items, filters) if not row.get("_not_pending")]
    out = breakdown(rows)
    out["items"] = [
        {"source": row["source"], "id": row["source_id"], "type": row.get("type"),
         "type_label": row.get("type_label"), "reference": row.get("reference")}
        for row in rows
    ]
    return out
