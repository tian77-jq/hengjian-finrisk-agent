"""Allowlisted product view of executed tools, separate from audit receipts."""
from __future__ import annotations

from ..numfmt import UNIT_LABEL


_LEVEL = {"block": "需核对", "warn": "需要留意", "info": "核对发现"}
_MISSING_FIELDS = {
    "identity.code.empty": "产品代码",
    "identity.name.empty": "产品登记全称",
    "identity.issuer.empty": "发行机构",
    "identity.date.empty": "成立日期",
    "identity.type.unknown": "产品类型",
    "identity.rating.unknown": "产品风险等级",
    "elements.fees.missing": "费率",
    "elements.fees.management_missing": "管理费",
    "elements.fees.custody_missing": "托管费",
    "elements.benchmark.missing": "业绩比较基准（如不设基准，请提供原文说明）",
    "elements.liquidity.frequency_unknown": "开放规则",
    "elements.liquidity.lockup_missing": "锁定期",
}
_ENUM_FINDINGS = {
    "identity.type.unknown": "无法识别所填产品类型，请核对材料上的登记名称。",
    "elements.liquidity.frequency_unknown": "无法识别所填开放规则，请核对材料中的开放频率。",
}
_MISSING_OR_INVALID = _ENUM_FINDINGS.keys() | {"identity.rating.unknown"}
_FIELD = {
    "revenue": "营业收入", "revenue_yoy": "营业收入同比（披露值）",
    "ocf": "经营活动现金流量净额", "net_profit_parent": "归母净利润",
    "net_profit_parent_deducted": "扣非归母净利润", "basic_eps": "基本每股收益",
    "total_assets": "资产总额", "total_assets_yoy": "资产总额增减（披露值）",
    "total_liabilities": "负债合计",
}
#: 字段代码 → 用户可读标签。chat_service 用它把模型给出的中文指标名归一成
#: 清单里的字段标识；只认已登记的映射，不做模糊匹配。
FIELD_LABEL = dict(_FIELD)


def project_tool_result(tools):
    if tools is None:
        return None
    observation = {
        "version": "chat-observation-v1", "kind": tools["skill"],
        "findings": [], "missing_information": [], "numeric_records": [],
        "source_refs": [],
        "semantic_review_status": "尚未人工逐条核实",
    }
    if "comparison_records" in tools:
        observation["input_provenance"] = "比较来自两份已绑定报告期的 PDF，数值和同比由代码读取及计算。"
        observation["comparison_records"] = tools["comparison_records"]
        observation["comparison_calculation"] = tools["comparison_calculation"]
        observation["comparison_calculations"] = tools["comparison_calculations"]
        observation["missing_information"] = tools["comparison_gaps"]
        # 证据闭环：每条原值都带代码绑定的事实/引文 ID 与原件位置。正文表格与
        # 依据页引用同一组 reference（来源 N），不是让读者自己按页码猜。
        refs = {}
        for row in tools["comparison_records"]:
            ref = row.get("evidence_id") or row.get("reference")
            if not ref:
                continue
            refs.setdefault(ref, {
                "reference": ref, "fact": row.get("reference"),
                "document": row.get("attachment_id"), "file": row.get("file"),
                "page": row.get("page"), "section": row.get("table"),
                "location": "；".join(str(part) for part in (row.get("row"), row.get("column")) if part),
                "document_sha256": row.get("sha256"),
            })
        observation["source_refs"] = list(refs.values())
        observation["numeric_records"] = [
            {"kind": "披露值", "reference": row.get("reference"), "label": row["label"],
             "value": row["value"], "unit": row["unit"],
             "period": {"start": row["period"][0], "end": row["period"][1], "type": "累计"},
             "source_ref": row.get("evidence_id") or row.get("reference")}
            for row in tools["comparison_records"]
        ]
        return observation
    if "risk_claims" in tools:
        from ..risk_signals import SIGNALS
        observation["input_provenance"] = "按已定位的披露值计算，逐条风险线索可查看原件并复核。"
        observation["findings"] = [{"label": SIGNALS[claim["metric_code"]], "text": claim["text"]}
                                   for claim in tools["risk_claims"]]
        observation["missing_information"] = list(tools["risk_gaps"].values())
        observation["risk_review"] = {key: tools[key] for key in ("task_id", "task_version", "attachment_id")}
        observation["risk_review"]["claims"] = tools["risk_claims"]
        return observation
    if "web_result" in tools:
        result = tools["web_result"]
        observation["input_provenance"] = "公开网页是待核对资料，尚未确认报告身份、期间及内容支持。"
        observation["search_id"] = result["request_id"]
        if result.get("status") != "ok":
            observation["missing_information"] = ["本次没有取得可用网页资料。"]
            return observation
        data = result["data"]
        if isinstance(data, list):
            observation["web_candidates"] = [
                {key: row.get(key) for key in ("title", "url", "candidate_id", "snippet")}
                for row in data
            ]
        elif isinstance(data, dict):
            observation["web_excerpt"] = {key: str(data.get(key) or "")[:7000]
                                          for key in ("title", "url", "content")}
            observation["web_excerpt"]["url"] = result["payload"]["url"]
        return observation
    if "result" in tools:
        result = tools["result"]
        suitability = result["suitability"]
        identity = result["identity"]
        observation["input_provenance"] = "按本轮提取的材料与个人条件核对，尚未与原文或正式画像确认。"
        if "clauses" in tools:
            scanned, total = tools["coverage"]
            observation["input_provenance"] = f"按已定位条款核对「{tools['file']}」，页覆盖 {scanned}/{total}；未能核对的条款逐项列出。"
            observation["product_clauses"] = tools["clauses"]
        observation["product"] = {name: label for name, label in (
            ("产品名称", identity["full_name"]), ("发行人", identity["issuer"]),
            ("产品风险等级", suitability["product_rating"]), ("风险承受能力", suitability["tolerance"]),
        ) if label}
        investor = tools["inputs"]["investor"]
        product = tools["inputs"]["product"]
        observation["review_conditions"] = {label: value for label, value in (
            ("投资期限（年）", investor.get("horizon_years")),
            ("投资经验（年）", investor.get("experience_years")),
            ("流动性需求", {"low": "低", "medium": "中", "high": "高"}.get(str(investor.get("liquidity_need")))),
            ("锁定期（天）", product.get("lockup_days")),
        ) if value is not None and value != ""}
        observation["suitability"] = {
            "matched": "已给条件未发现适当性硬约束冲突",
            "mismatch": "按本轮条件，存在适当性冲突",
            "insufficient": "条件不足，适当性暂无法判断",
        }[suitability["verdict"]]
        findings = result["identity_findings"] + result["elements"]["findings"] + suitability["reasons"]
        observation["missing_information"].extend(suitability["gaps"])
        for entry in findings:
            code = entry["code"]
            field = entry["field"]
            if code in _MISSING_FIELDS and (code not in _MISSING_OR_INVALID
                                            or not tools["inputs"]["product"].get(field)):
                observation["missing_information"].append(f"请补充{_MISSING_FIELDS[code]}。")
                continue
            observation["findings"].append({
                "label": "存在冲突" if code.startswith("suitability.") else _LEVEL[entry["level"]],
                "text": _ENUM_FINDINGS.get(code, entry["message"]),
            })
        return observation

    observation["input_provenance"] = "仅使用当前请求范围内符合代码侧取数条件的披露值与计算结果。"
    if not tools.get("facts") and not tools.get("calculations"):
        observation["missing_information"] = [
            tools.get("message") or "当前范围没有可用于核验的披露值或计算结果。"
        ]
        return observation

    for row in tools["facts"]:
        record = {
            "kind": "披露值", "reference": row["fact_id"], "revision": row["revision_id"],
            "label": _FIELD.get(row["field_code"], "披露指标"), "entity": row["entity_id"],
            "value": row["normalized_value"], "original_value": row["raw_value_str"],
            "unit": UNIT_LABEL.get(row["unit_code"], row["unit_code"]), "currency": row["currency"],
            "period": {"start": row["period_start"], "end": row["period_end"], "type": row["period_type"]},
            "basis": row["basis"], "adjustment": row["adjustment"], "source_ref": row["evidence_id"],
        }
        if comparison := row["comparison"]:
            record["comparison_base"] = comparison["comparison_base"]
            record["comparison_headers"] = [comparison[key] for key in ("current_header", "base_header", "change_header")]
        observation["numeric_records"].append(record)
    for row in tools["calculations"]:
        observation["numeric_records"].append({
            "kind": "计算值", "reference": row["calc_id"], "label": row["spec_code"],
            "value": row["result"], "unit": UNIT_LABEL.get(row["unit_code"], row["unit_code"]),
            "period": row["result_period"], "formula": row["formula"],
            "inputs": {entry["role"]: {"reference": entry["ref_id"], "revision": entry["revision_no"]}
                       for entry in row["inputs"]},
        })
    for row in tools["evidence"]:
        version = row["document_version"]
        observation["source_refs"].append({
            "reference": row["evidence_id"], "document": row["doc_id"], "page": row["page"],
            "section": row["section_title"], "location": row["locator_hint"],
            "announcement": version.get("announcement_id"), "document_sha256": version.get("file_sha256"),
        })
    if tools.get("excluded_materials"):
        observation["missing_information"].append("未采用范围外或不满足取数条件的资料。")
    return observation


def observation_blocks(observation):
    """Render data as literal text, without parsing it as answer markup."""
    if observation is None:
        return []

    def literal(value):
        return [{"text": str(value), "strong": False}]

    def paragraph(text):
        return {"kind": "paragraph", "text": literal(text)}

    def table(columns, rows):
        return {"kind": "table", "header": [literal(column) for column in columns],
                "rows": [[literal(cell) for cell in row] for row in rows]}

    blocks = [paragraph(observation["input_provenance"])]
    # 来源编号在整块里唯一：正文表格与依据段落指向同一组 reference。
    source_numbers = {item["reference"]: index
                      for index, item in enumerate(observation["source_refs"], 1)
                      if item.get("reference")}
    if "suitability" in observation:
        product = observation["product"]
        if product:
            blocks.append(paragraph("；".join(f"{key}：{value}" for key, value in product.items())))
        if conditions := observation.get("review_conditions"):
            blocks.append(paragraph("核对采用的条件："
                                    + "；".join(f"{key}：{value}" for key, value in conditions.items())))
        blocks.append(paragraph(observation["suitability"]))
    blocks.extend(paragraph(f"{item['label']}：{item['text']}") for item in observation["findings"])
    blocks.extend(paragraph(gap) for gap in observation["missing_information"])
    if review := observation.get("risk_review"):
        facts = {}
        for claim in review["claims"]:
            for fact in claim["facts"]:
                if fact.get("evidence"):
                    facts[fact["fact_id"]] = fact
        if facts:
            rows = []
            for fact in facts.values():
                anchor = fact["evidence"]
                coords = dict(part.split("=", 1) for part in (anchor["locator"] or "").split(";") if "=" in part)
                place = f"第 {anchor['page']} 页"
                if coords.get("table"):
                    place += f" · 表 {coords['table']} · 行 {coords['row_no']} · 列 {coords['col_no']}"
                rows.append((_FIELD.get(fact["field_code"], "披露指标"), fact["raw_value_str"],
                             UNIT_LABEL.get(fact["unit"], fact["unit"]), coords.get("col", ""), place))
            blocks.append(table(("原文指标", "原值", "单位", "原文列头", "位置"), rows))
    if comparison := observation.get("comparison_records"):
        blocks.append(table(("指标", "数值", "单位", "期间", "原件位置"),
                            [(item["label"], item["value"], item["unit"], " 至 ".join(item["period"]),
                              f"来源 {source_numbers.get(item.get('evidence_id') or item.get('reference'), '—')}"
                              f"：{item['file']} 第 {item['page']} 页 · {item['table'] or item['row']} · {item['column']}")
                             for item in comparison]))
        for calc in observation["comparison_calculations"]:
            blocks.append(paragraph(f"{calc['label']}：{calc['value']}{calc['unit']}"))
    if clauses := observation.get("product_clauses"):
        states = {"located": "已定位", "manual_check": "待核对", "conflict": "原文候选冲突", "missing": "未定位"}
        blocks.append(table(("条款", "状态", "原文位置"),
                            [(item["label"], states[item["status"]],
                              "；".join((f"第 {src['page']} 页 · " if src["page"] else "") + src["quote"]
                                       for src in item["sources"]) or "请核对原件")
                             for item in clauses]))
    for candidate in observation.get("web_candidates", []):
        blocks.append(paragraph(f"候选：{candidate.get('title') or '未取得标题'} — {candidate['url']}"))
    if excerpt := observation.get("web_excerpt"):
        blocks.append(paragraph(f"读取过的网页：{excerpt['title']} — {excerpt['url']}"))
    # 投研比较的原值已在上表逐条渲染；numeric_records 只作证据绑定，不重复出表。
    records = [] if observation.get("comparison_records") else observation["numeric_records"]
    if records:
        rows = []
        for item in records:
            period = item["period"]
            time = "期间未确定"
            if period:
                time = period["end"] if period["start"] == period["end"] else f"{period['start']} 至 {period['end']}"
            if base := item.get("comparison_base"):
                time += f"（基期 {base}）"
            source = source_numbers.get(item.get("source_ref"))
            rows.append((f"{item['label']}（{item['kind']}）", item["value"], item["unit"], time,
                         f"来源 {source}" if source else item.get("formula", "")))
        blocks.append(table(("项目", "数值", "单位", "期间", "依据"), rows))
    for index, item in enumerate(observation["source_refs"], 1):
        where = " · ".join(str(value) for value in (item["section"], item["location"]) if value)
        blocks.append(paragraph(f"来源 {index}："
                                f"{item.get('announcement') or item.get('file') or item.get('document')}，"
                                f"第 {item['page']} 页"
                                + (f"（{where}）" if where else "")))
    return blocks
