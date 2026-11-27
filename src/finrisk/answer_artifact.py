"""Complete received answer, deterministic findings and eligible projection.

This is a read-only presentation artifact, never a source of trusted facts,
semantic verdicts or publication permission. Historical drafts are not backfilled.
"""
from hashlib import sha256
import json

CONTRACT = "complete-answer-v1"
FIELDS = ("phenomenon", "support_extent", "possible_causes", "hypotheses",
          "insufficient", "cannot_conclude")


def _digest(value):
    return sha256(json.dumps(value, ensure_ascii=True, sort_keys=True).encode()).hexdigest()


def capture(draft, result, check=None, *, credential_env=""):
    from .providers import redact_secrets
    original = result.raw_text or result.received_text or ""
    raw = redact_secrets(original, credential_env, limit=None)
    raw = raw.encode("utf-8", errors="backslashreplace").decode("utf-8")
    generation = ("incomplete" if result.finish_reason == "length" else
                  "complete" if result.status == "ok" and raw else "failed")
    sections, findings = [], []
    try:
        parsed = json.loads(raw)
        # Valid JSON can decode escaped lone surrogates. Preserve the received
        # representation above, but do not derive an unserializable public
        # projection from it or strand the draft while writing UTF-8 JSON.
        json.dumps(parsed, ensure_ascii=False).encode("utf-8")
    except (ValueError, RecursionError, UnicodeError):
        parsed = None
    rejected = {x["index"]: x["reasons"] for x in check.rejected_items} if check else {}
    withheld = check.withheld_narrative if check else ()
    items = parsed.get("explanation_items", []) if isinstance(parsed, dict) else []
    if isinstance(items, list):
        for index, item in enumerate(items):
            if not isinstance(item, dict):
                continue
            refs = [r for f in ("fact_refs", "calc_refs", "evidence_refs", "candidate_refs")
                    for r in (item.get(f) if isinstance(item.get(f), list) else [])
                    if isinstance(r, str)]
            for field in FIELDS:
                values = item.get(field, [])
                if isinstance(values, str):
                    values = [values]
                if not isinstance(values, list):
                    continue
                for position, text in enumerate(values):
                    if not isinstance(text, str) or not text:
                        continue
                    sid = f"item:{index}:{field}:{position}"
                    codes = rejected.get(index, [])
                    local = [w["reason"] for w in withheld
                             if w.get("item_id") == item.get("item_id") and w.get("field") == field
                             and w.get("text") == text]
                    status = ("failed" if codes else "uncertain" if local else
                              "checks_passed" if check and (check.ok or check.partial)
                              else "not_verified")
                    sections.append({"section_id": sid, "item_id": item.get("item_id"),
                                     "field": field, "text": text, "refs": refs,
                                     "verification_status": status,
                                     "semantic_support": "unreviewed"})
                    if codes or local:
                        findings.append({"section_id": sid, "codes": codes or local,
                                         "status": status, "refs": refs,
                                         "impact": "不能据此进入已核验投影或正式报告"})
    if isinstance(parsed, dict):
        for field in ("global_gaps", "global_cannot_conclude"):
            for index, text in enumerate(parsed.get(field, []) if isinstance(parsed.get(field), list) else []):
                if isinstance(text, str):
                    sections.append({"section_id": f"{field}:{index}", "field": field,
                                     "text": text, "refs": [], "verification_status": "not_verified",
                                     "semantic_support": "unreviewed"})
    verification = ("not_checked" if check is None else "passed" if check.ok else
                    "partial" if check.partial else "failed")
    packet = {"contract": CONTRACT, "task_id": draft["task_id"], "draft_id": draft["draft_id"],
              "basis_hash": draft["basis_hash"], "generation_status": generation,
              "finish_reason": result.finish_reason, "raw_response": raw,
              "raw_sha256": sha256(raw.encode()).hexdigest(),
              "redacted_or_escaped": raw != original, "sections": sections,
              "verification": {"status": verification, "findings": findings,
                               "errors": list(check.errors) if check else [],
                               "checks": dict(check.checks) if check else {}},
              "projection_item_ids": [x["item_id"] for x in (check.parsed or {}).get("explanation_items", [])
                                      if isinstance(x, dict)] if check and (check.ok or check.partial) else [],
              "semantic_support": "unreviewed", "human_decision": "pending",
              "task_completeness": "not_assessed", "publish_eligible": False,
              "test_double": result.test_double}
    packet["binding"] = _digest(packet)
    return packet


def view(draft):
    packet = draft.get("answer_artifact")
    if not isinstance(packet, dict) or packet.get("contract") != CONTRACT:
        return None
    data = {k: v for k, v in packet.items() if k != "binding"}
    if (packet.get("binding") != _digest(data)
            or any(packet.get(k) != draft.get(k) for k in ("task_id", "draft_id", "basis_hash"))):
        return None
    # A late/cancelled answer is not adopted into the current public answer view.
    return packet if draft.get("status") not in ("cancelled", "stale") else None
