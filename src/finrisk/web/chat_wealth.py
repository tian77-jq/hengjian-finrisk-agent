"""Conversation-local candidate state for a product review."""
from __future__ import annotations

import hashlib
import json

from ..errors import InvalidInput


_GROUPS = ("product_json", "investor_json")
_IDENTITY = ("product_code", "full_name", "issuer")


def attachment_basis(attachments) -> str:
    binding = sorted((row["id"], row["sha256"]) for row in attachments)
    return hashlib.sha256(json.dumps(binding, separators=(",", ":")).encode()).hexdigest()


def latest_case(db, cid, basis):
    prior = db.execute(
        "SELECT status,receipt FROM message WHERE conversation_id=? AND role='assistant' "
        "ORDER BY id DESC LIMIT 1", (cid,)).fetchone()
    if not prior or prior["status"] != "ok":
        return None
    snapshot = json.loads(prior["receipt"]).get("wealth_context")
    if (not snapshot or snapshot.get("version") != "wealth-context-v1"
            or snapshot.get("conversation_id") != cid or snapshot.get("attachment_basis") != basis):
        return None
    return snapshot


def context_for_model(snapshot):
    return {"ref": snapshot["ref"], "product": snapshot["inputs"]["product_json"],
            "investor": snapshot["inputs"]["investor_json"],
            "provenance": "上一轮核对使用的候选条件，未经正式确认"}


def bound_base(plan, snapshot):
    ref = plan.get("wealth_base_ref", "")
    if not ref:
        return None
    if plan["skill"] != "check_product_terms" or snapshot is None or ref != snapshot["ref"]:
        raise InvalidInput("无法沿用上一轮理财条件。请确认当前产品和需要保留的条件。")
    for group in _GROUPS:
        try:
            patch = json.loads(plan[group])
        except (TypeError, ValueError):
            raise InvalidInput("更正字段格式不合法；上一轮条件未改动。") from None
        if not isinstance(patch, dict):
            raise InvalidInput("更正字段必须是对象；上一轮条件未改动。")
        if group == "product_json" and "fees" in patch and patch["fees"] is not None and not isinstance(patch["fees"], dict):
            raise InvalidInput("费率更正应为对象或空值；上一轮条件未改动。")
    product = json.loads(plan["product_json"])
    prior = snapshot["inputs"]["product_json"]
    if any(key in product and prior.get(key) not in (None, "")
           and str(product[key]).strip().casefold() != str(prior[key]).strip().casefold()
           for key in _IDENTITY):
        raise InvalidInput("产品身份已发生变化，不能沿用旧产品条件。请按新产品核对。")
    return snapshot


def record_case(inputs, *, cid, request_id, basis, prior):
    groups = {"product_json": inputs["product"], "investor_json": inputs["investor"]}
    origins = {}
    for group, values in groups.items():
        prior_fields = _fields(prior["inputs"][group]) if prior else {}
        prior_origins = prior["origins"][group] if prior else {}
        origins[group] = {key: (prior_origins.get(key, request_id)
                                if key in prior_fields and prior_fields[key] == value else request_id)
                          for key, value in _fields(values).items()}
    return {"version": "wealth-context-v1", "ref": "WLT-" + request_id,
            "conversation_id": cid, "attachment_basis": basis,
            "base_ref": prior["ref"] if prior else None,
            "status": "model_extracted_unconfirmed", "inputs": groups, "origins": origins}


def _fields(values):
    result = {}
    for key, value in values.items():
        if key == "fees" and isinstance(value, dict):
            result.update((f"fees.{field}", amount) for field, amount in value.items())
        else:
            result[key] = value
    return result
