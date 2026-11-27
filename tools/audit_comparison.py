"""Read-only inventory of legacy comparison facts; never opens a Workspace.

Usage: python tools/audit_comparison.py --db path/to/workbench.db
The SQL connection uses mode=ro; output proposes review, never migrates IDs.
"""
import argparse
import json
import sqlite3
from pathlib import Path


def inventory(path):
    uri=Path(path).resolve().as_uri()+'?mode=ro'
    with sqlite3.connect(uri,uri=True) as c:
        c.row_factory=sqlite3.Row
        cols={r['name'] for r in c.execute('PRAGMA table_info(fact_revision)')}
        comparison='r.comparison_json' if 'comparison_json' in cols else 'NULL'
        rows=c.execute('SELECT f.task_id,f.fact_id,f.period_start,f.period_end,'
            'r.revision_no,r.confirmation,r.origin,r.status,r.normalized_value,r.evidence_id,'
            +comparison+' AS comparison_json FROM fact f JOIN fact_revision r USING(fact_id) '
            "WHERE f.field_code='total_assets_yoy' ORDER BY f.task_id,f.fact_id,r.revision_no").fetchall()
        return {'db':str(Path(path).resolve()),'readonly':True,'rows':[
            {**dict(r),'action':('review_comparison_identity' if not r['comparison_json'] else 'source_metadata_present_not_a_semantic_verdict')}
            for r in rows]}

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--db',required=True);a=p.parse_args()
    print(json.dumps(inventory(a.db),ensure_ascii=False,indent=2))
