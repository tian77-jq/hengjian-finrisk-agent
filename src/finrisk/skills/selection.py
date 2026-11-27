"""One server-resolved snapshot for financial workflow consumers (not intent parsing)."""
from dataclasses import dataclass
import hashlib
import json
from typing import Mapping, MutableMapping


@dataclass(frozen=True)
class FinancialSelection:
    facts: tuple[dict, ...]
    claims: tuple[dict, ...]
    metadata: dict


def selection_for(ctx: Mapping, *, refresh=False) -> FinancialSelection | None:
    ws, task = ctx.get('workspace'), ctx.get('task')
    if ws is None or task is None or not hasattr(task, 'task_id'):
        return None
    cached = ctx.get('_financial_selection')
    from ..errors import VersionConflict, InvalidInput
    if ws.store.tasks.version(task.task_id) != task.version:
        raise VersionConflict('工作流任务版本已改变，请重新读取上下文')
    if isinstance(cached, FinancialSelection) and not refresh:
        if cached.metadata['task_id'] != task.task_id:
            raise InvalidInput('选择快照不属于当前任务')
        return cached
    from .. import api
    from ..extract.spec import WANTS
    from ..extract.verify import METRICS
    from .fin_handlers import norm_field
    fields = ctx.get('field_code', task.focus)
    fields = (fields,) if isinstance(fields, str) else tuple(fields or ())
    wanted = {norm_field(f) for f in fields}
    facts = api.fact_rows(ws, task)
    index = {f['fact_id']: f for f in facts}
    requested = {f['fact_id'] for f in facts if not wanted or f['field_code'] in wanted}
    want_fields = {w.code: w.field_code for w in WANTS}
    metric_fields = {m.metric_code: {want_fields[c] for c in m.fact_codes}
                     for m in METRICS}
    all_claims = api.claim_rows(ws, task)
    claims = []
    for claim in all_claims:
        registered = metric_fields.get(claim['metric_code'])
        refs = {f['fact_id'] for f in claim['facts']}
        if (not wanted or (registered is not None and wanted & registered)
                or (registered is None and refs and refs <= requested)):
            claims.append(claim)
    required = set(requested)
    calc_ids = set()

    def dependencies(cid):
        if cid in calc_ids:
            return
        calc_ids.add(cid)
        try:
            calc = ws.store.calcs.get(task.task_id, cid)
        except KeyError:
            return  # The binding verifier reports unresolved references.
        for inp in calc.inputs:
            if inp.kind.value == 'fact':
                required.add(inp.ref_id)
            elif inp.kind.value == 'calc':
                dependencies(inp.ref_id)

    for claim in claims:
        required.update(f['fact_id'] for f in claim['facts'])
        for c in claim['calculations']:
            dependencies(c['calc_id'])
    meta = {'contract': 'workflow-selection-v1', 'task_id': task.task_id,
            'task_version': task.version, 'fields': sorted(wanted),
            'requested_fact_ids': sorted(requested),
            'dependency_fact_ids': sorted(required - requested),
            'fact_ids': sorted(required), 'calc_ids': sorted(calc_ids),
            'claim_ids': [c['claim_id'] for c in claims],
            'excluded_claim_ids': [c['claim_id'] for c in all_claims if c not in claims],
            'claim_bases': {c['claim_id']: c['basis'] for c in claims},
            'revisions': {fid: index[fid]['current_revision'] for fid in sorted(required)
                          if fid in index}}
    meta['digest'] = hashlib.sha256(json.dumps(meta, sort_keys=True, default=str).encode()).hexdigest()
    result = FinancialSelection(tuple(f for f in facts if f['fact_id'] in required), tuple(claims), meta)
    if isinstance(ctx, MutableMapping):
        ctx['_financial_selection'] = result
        if 'selection' in ctx:
            ctx['selection'] = result.metadata
    return result
