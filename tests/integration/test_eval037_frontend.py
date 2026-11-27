from pathlib import Path
import json
import subprocess


def test_actual_frontend_request_handlers_and_safe_answer_renderer():
    root=Path(__file__).resolve().parents[2]
    r=subprocess.run(['node',str(root/'tests/frontend/eval037.cjs'),
                      str(root/'src/finrisk/web/static/app.js')],
                     capture_output=True,text=True,encoding='utf-8',timeout=30)
    assert r.returncode==0,r.stdout+r.stderr
    result=json.loads(r.stdout)
    assert result['passed']==8 and result['network_calls']==0 and result['test_double']
