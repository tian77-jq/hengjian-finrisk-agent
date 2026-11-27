"""Phase 4E-C：预算账本**可靠性与崩溃恢复**的集成验收（任务书 T5-C）。

方法（任务书原文要求）：
- 两个**真实子进程**竞争最后一份额度（BEGIN IMMEDIATE 串行化，胜者预占、
  败者如实阻塞，不出现双花）；
- 临时子进程在事务/写入检查点**硬退出**（`os._exit`，不走清理逻辑），
  重启后必须读到旧完整状态或新完整状态，或明确的损坏阻断——
  **绝不能把历史余额当 0**；
- 相同 reservation/settlement 重放不重复收费（跨进程幂等）；
- 空白文件 / v1 旧账本：诚实阻断或诚实迁移（原字节保留，不猜币种）。

子进程协议：stdout 行 `WJ:<json>` 为结果、`WJERR:<msg>` 为预算域错误；
退出码 9/7 为指令性硬退出（模拟崩溃检查点），3 为 FinRiskError。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from finrisk.errors import InvalidInput
from finrisk.modeladapter import BudgetLedger

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"

WORKER = '''\
"""受控账本子进程（Phase 4E-C）：真实独立进程竞争/崩溃/对账。"""
import json
import os
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, sys.argv[1])

from finrisk.errors import FinRiskError
from finrisk.modeladapter import (
    BudgetLedger,
    ModelConfig,
    ModelResult,
    WorkspaceBudget,
)


def build_config(a):
    return ModelConfig(
        mode="real",
        provider=a["provider"],
        endpoint="https://worker.test/v1",
        model_id=a["model_id"],
        credential_env="WORKER_TEST_KEY",
        provider_contract_verified=True,
        max_calls_total=a["max_calls_total"],
        max_calls_per_task=a.get("max_calls_per_task", 3),
        cost_budget=a.get("cost_budget", 10.0),
        role=a["role"],
        currency=a.get("currency", "CNY"),
    )


def apply_workspace(led, a):
    """工作区总预算（独立于角色 cap）来自配置层；子进程加载后注入，与生产
    `ModelRuntime` 注入 `ledger.workspace_budget` 的方式一致。"""
    ws = a.get("workspace")
    if not ws:
        return
    led.workspace_budget = WorkspaceBudget(
        max_calls_total=int(ws.get("max_calls_total", 0)),
        cost_budget_by_currency=dict(ws.get("cost_budget_by_currency", {})))


def emit(obj):
    print("WJ:" + json.dumps(obj, ensure_ascii=False))
    sys.stdout.flush()


def install_crash_hooks(a):
    """迁移检查点真实硬退出（os._exit，不走任何 except/finally 清理）。

    全部打在**生产代码真实调用点**上，不新增生产侧测试钩子：
    - after_temp_save：临时 sqlite 已提交、尚未备份/安装 → 硬退出；
    - before_install：旧账本已改名备份、新库尚未原子安装 → 硬退出（path 缺失）；
    - after_install：新库已原子安装、旧账本备份保留 → 硬退出。
    """
    mode = a.get("crash_at")
    if not mode:
        return
    real_replace = os.replace
    if mode == "before_install":
        def _replace(src, dst, *args, **kwargs):
            if str(dst) == a["ledger"]:
                os._exit(9)
            return real_replace(src, dst, *args, **kwargs)
        os.replace = _replace
    elif mode == "after_install":
        def _replace_then_die(src, dst, *args, **kwargs):
            real_replace(src, dst, *args, **kwargs)
            if str(dst) == a["ledger"]:
                os._exit(9)
        os.replace = _replace_then_die
    elif mode == "after_temp_save":
        real_save = BudgetLedger.save

        def _save_then_die(self):
            real_save(self)
            os._exit(9)

        BudgetLedger.save = _save_then_die
    elif mode == "before_temp_save":
        BudgetLedger.save = lambda self: os._exit(9)
    elif mode == "after_backup":
        real_fsync = os.fsync
        def _sync_then_die(fd):
            real_fsync(fd)
            os._exit(9)
        os.fsync = _sync_then_die


def main():
    a = json.loads(sys.argv[2])
    install_crash_hooks(a)
    led = BudgetLedger.load(a["ledger"])
    apply_workspace(led, a)
    action = a["action"]
    if action == "reserve":
        if "race_peer" in a:
            Path(a["race_ready"]).touch()
            deadline = time.monotonic() + 15
            while not Path(a["race_peer"]).is_file():
                if time.monotonic() >= deadline:
                    raise TimeoutError("peer did not reach first reserve")
                time.sleep(0.001)
        res = led.reserve(build_config(a), a["task_id"],
                          a.get("est_amount", 0.5),
                          a.get("est_currency", "CNY"))
        emit({"reserved": res["reserved"], "blocker": res["blocker"],
              "rid": res["reservation_id"]})
        if a.get("die_after") == "reserve":
            os._exit(9)                    # 崩溃检查点：预占后硬退出，不对账
    elif action == "reserve_loop":
        n = int(a.get("n", 5))
        for i in range(n):
            res = led.reserve(build_config(a), a["task_id"],
                              round(0.1 * (i + 1), 2),
                              a.get("est_currency", "CNY"))
            emit({"i": i + 1, "reserved": res["reserved"],
                  "blocker": res["blocker"]})
        os._exit(7)                        # 崩溃检查点：多次提交后硬退出
    elif action in ("settle", "consume"):
        cfg = build_config(a)
        if action == "consume":
            res = led.reserve(cfg, a["task_id"], a.get("est_amount", 0.5), a.get("currency", "CNY"))
            assert res["reserved"], res
            a["rid"] = res["reservation_id"]
        snap = led.settle(
            a["rid"], cfg, a["task_id"],
            ModelResult(request_id="REQ-W-" + a["rid"][-8:], status="ok",
                        raw_text="ok",
                        model_identity=cfg.provider + "/" + cfg.model_id),
            usage=a.get("usage"))
        emit(snap)
    else:
        emit(led.snapshot())


if __name__ == "__main__":
    try:
        main()
    except FinRiskError as exc:
        print("WJERR:" + str(exc))
        sys.stdout.flush()
        traceback.print_exc()
        sys.exit(3)
'''


@pytest.fixture()
def worker(tmp_path: Path) -> Path:
    p = tmp_path / "worker_budget.py"
    p.write_text(WORKER, encoding="utf-8")
    return p


def _run(script: Path, args: dict):
    proc = subprocess.run(
        [sys.executable, str(script), str(SRC),
         json.dumps(args, ensure_ascii=False)],
        capture_output=True, text=True, encoding="utf-8", timeout=120)
    results, errors = [], []
    for line in (proc.stdout or "").splitlines():
        if line.startswith("WJ:"):
            results.append(json.loads(line[3:]))
        elif line.startswith("WJERR:"):
            errors.append(line[6:])
    return {"code": proc.returncode, "results": results, "errors": errors,
            "stderr": proc.stderr}


def _spawn(script: Path, args: dict):
    return subprocess.Popen(
        [sys.executable, str(script), str(SRC),
         json.dumps(args, ensure_ascii=False)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        encoding="utf-8")


def _collect(proc) -> dict:
    out, err = proc.communicate(timeout=120)
    results, errors = [], []
    for line in (out or "").splitlines():
        if line.startswith("WJ:"):
            results.append(json.loads(line[3:]))
        elif line.startswith("WJERR:"):
            errors.append(line[6:])
    return {"code": proc.returncode, "results": results, "errors": errors,
            "stdout": out, "stderr": err}


def _write_race_evidence(tmp_path, round_no, r1, r2) -> Path:
    """F-02 证据留存：把两个子进程的**完整**原始输出落盘。

    pytest 在断言消息里会截断长 stderr；此前偶发失败因此永久丢失完整栈，
    根因长期 UNVERIFIED。这里只补证据，不改断言、不改子进程、不放宽预期。
    """
    p = tmp_path / f"race-r{round_no}-subprocess-output.json"
    p.write_text(json.dumps({"round": round_no, "r1": r1, "r2": r2},
                            ensure_ascii=False, indent=1), encoding="utf-8")
    return p


def _deepseek_args(ledger, **over):
    base = {"ledger": str(ledger), "task_id": "TSK-BUDGET",
            "action": "reserve", "role": "deepseek",
            "provider": "deepseek/platform",
            "model_id": "deepseek/deepseek-flash",
            "max_calls_total": 1, "max_calls_per_task": 3,
            "cost_budget": 10.0, "est_amount": 0.5, "est_currency": "CNY"}
    base.update(over)
    return base


# --------------------------------------------------------------------------- #
# ① 两个真实子进程竞争最后一份额度：恰好一个预占成功
#    （3 轮：首初始化并发窗口曾真实复现「空白文件误判」，修后回归覆盖）
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("synchronized", [False, True], ids=["original", "synchronized"])
def test_two_subprocesses_compete_for_last_call_slot(worker, tmp_path, synchronized):
    for round_no in range(8 if synchronized else 3):
        ledger = tmp_path / f"budget-r{round_no}.json"
        left, right = {}, {}
        if synchronized:
            ready1 = str(ledger.with_suffix(".ready-1"))
            ready2 = str(ledger.with_suffix(".ready-2"))
            left = {"race_ready": ready1, "race_peer": ready2}
            right = {"race_ready": ready2, "race_peer": ready1}
        a1 = _spawn(worker, _deepseek_args(ledger, task_id="TSK-RACE-1", **left))
        a2 = _spawn(worker, _deepseek_args(ledger, task_id="TSK-RACE-2", **right))
        r1, r2 = _collect(a1), _collect(a2)
        evidence = _write_race_evidence(tmp_path, round_no, r1, r2)
        assert r1["code"] == 0 and r2["code"] == 0, (
            round_no, r1["errors"], r2["errors"],
            f"完整原始输出见 {evidence}", r1["stderr"], r2["stderr"])
        assert len(r1["results"]) == 1 and len(r2["results"]) == 1
        w1, w2 = r1["results"][0], r2["results"][0]
        assert sorted([w1["reserved"], w2["reserved"]]) == [False, True]
        loser = w2 if w1["reserved"] else w1
        assert "max_calls_total_exceeded" in (loser["blocker"] or "")
        # 胜者的预占在账上：在途 1、已提交 0，败者没有写入任何预占
        snap = BudgetLedger.load(ledger).snapshot()
        assert snap["reserved_calls"] == 1
        assert snap["total_calls"] == 0


def test_race_evidence_keeps_full_subprocess_stderr(tmp_path):
    """实际 worker 的 stdout、长 stderr 和被捕获的异常链都要可回读。"""
    failed = tmp_path / "worker_fault.py"
    failed.write_text(WORKER.replace(
        '    install_crash_hooks(a)\n',
        '    print("unparsed stdout", flush=True)\n'
        '    print("x" * 20000, file=sys.stderr, flush=True)\n'
        '    try:\n'
        '        raise PermissionError("injected publication failure")\n'
        '    except PermissionError as cause:\n'
        '        raise FinRiskError("injected ledger error") from cause\n', 1),
        encoding="utf-8")
    r1 = {"code": 0, "results": [{"reserved": True}], "errors": [], "stderr": ""}
    r2 = _collect(_spawn(failed, {}))
    p = _write_race_evidence(tmp_path, 0, r1, r2)
    back = json.loads(p.read_text(encoding="utf-8"))
    assert back["r2"]["stderr"] == r2["stderr"]
    assert back["r2"]["stderr"].splitlines()[0] == "x" * 20000
    assert back["r1"]["code"] == 0 and back["r2"]["code"] == 3
    assert back["r2"]["errors"] == ["injected ledger error"]
    assert back["r2"]["stdout"].splitlines() == ["unparsed stdout", "WJERR:injected ledger error"]
    assert "PermissionError: injected publication failure" in back["r2"]["stderr"]
    assert "FinRiskError: injected ledger error" in back["r2"]["stderr"]


# --------------------------------------------------------------------------- #
# ② 预占后崩溃：重启读到旧完整状态（预占还在、余额不归零），可继续对账
# --------------------------------------------------------------------------- #
def test_crash_after_reserve_preserves_reservation_not_zero(worker,
                                                            tmp_path):
    ledger = tmp_path / "budget.json"
    r = _run(worker, _deepseek_args(ledger, die_after="reserve"))
    assert r["code"] == 9                              # 指令性硬退出
    assert len(r["results"]) == 1
    rid = r["results"][0]["rid"]
    assert rid.startswith("RES-")                      # uuid，不再按毫秒生成

    led = BudgetLedger.load(ledger)                    # 重启读取
    snap = led.snapshot()
    assert snap["total_calls"] == 0                    # 未提交：不是 1 也不是坏 0
    assert snap["reserved_calls"] == 1                 # 预占完整保留
    assert snap["reserved_by_currency"]["CNY"] == pytest.approx(0.5, abs=1e-9)
    assert rid in led.reservations

    # 重启后由另一个真实子进程完成对账（usage 100k tokens × 2 元/百万 = 0.2 元）
    r2 = _run(worker, _deepseek_args(
        ledger, action="settle", rid=rid,
        usage={"prompt_tokens": 100000, "completion_tokens": 0}))
    assert r2["code"] == 0, r2["stderr"]
    snap2 = r2["results"][0]
    assert snap2["total_calls"] == 1
    assert snap2["reserved_calls"] == 0
    assert snap2["estimated_spent_by_currency"]["CNY"] == pytest.approx(
        0.2, abs=1e-8)
    assert snap2["by_role"]["deepseek"]["CNY"] == pytest.approx(0.2, abs=1e-8)


# --------------------------------------------------------------------------- #
# ③ 连续预占后崩溃：每次事务都是完整状态，重启后账目自洽
# --------------------------------------------------------------------------- #
def test_repeated_reserve_then_hard_exit_keeps_ledger_consistent(
        worker, tmp_path):
    ledger = tmp_path / "budget.json"
    r = _run(worker, _deepseek_args(
        ledger, action="reserve_loop", n=5,
        max_calls_total=10, max_calls_per_task=10))
    assert r["code"] == 7
    assert [x["reserved"] for x in r["results"]] == [True] * 5

    led = BudgetLedger.load(ledger)                    # 无损坏、无归零
    snap = led.snapshot()
    assert snap["reserved_calls"] == 5
    assert snap["reserved_by_currency"]["CNY"] == pytest.approx(
        1.5, abs=1e-9)                                 # 0.1+…+0.5
    amounts = sum(float(v["amount"]) for v in led.reservations.values())
    assert amounts == pytest.approx(
        snap["reserved_by_currency"]["CNY"], abs=1e-9)  # 账目自洽
    assert snap["total_calls"] == 0


# --------------------------------------------------------------------------- #
# ④ 相同 reservation/settlement 跨进程重放：不重复计次/计费
# --------------------------------------------------------------------------- #
def test_settlement_replay_is_idempotent_across_processes(worker, tmp_path):
    ledger = tmp_path / "budget.json"
    r = _run(worker, _deepseek_args(ledger, die_after="reserve"))
    rid = r["results"][0]["rid"]
    settle_args = _deepseek_args(
        ledger, action="settle", rid=rid,
        max_calls_total=5,
        usage={"prompt_tokens": 100000, "completion_tokens": 0})
    s1 = _run(worker, settle_args)
    assert s1["code"] == 0
    snap1 = s1["results"][0]
    assert snap1["total_calls"] == 1
    assert snap1["estimated_spent_by_currency"]["CNY"] == pytest.approx(
        0.2, abs=1e-8)
    assert snap1["settled_count"] == 1

    s2 = _run(worker, settle_args)                     # 同一 rid 重放
    assert s2["code"] == 0
    snap2 = s2["results"][0]
    assert snap2 == snap1                              # 快照逐项一致
    final = BudgetLedger.load(ledger).snapshot()
    assert final["total_calls"] == 1
    assert final["estimated_spent_by_currency"]["CNY"] == pytest.approx(
        0.2, abs=1e-8)


# --------------------------------------------------------------------------- #
# ⑤ 空白账本文件：绝不当 0 使用，也不被静默覆盖
# --------------------------------------------------------------------------- #
def test_blank_ledger_file_is_never_treated_as_zero(worker, tmp_path):
    ledger = tmp_path / "budget.json"
    ledger.write_bytes(b"")                            # 历史被截断/空白
    r = _run(worker, _deepseek_args(ledger))
    assert r["code"] == 3
    assert r["errors"] and "空白" in r["errors"][0]
    assert ledger.stat().st_size == 0                  # 未被当新账本覆盖
    with pytest.raises(InvalidInput, match="空白"):
        BudgetLedger.load(ledger)                      # 主进程同样诚实阻断


# --------------------------------------------------------------------------- #
# ⑥ v1 旧账本迁移：原字节保留、不猜币种、未归属金额 fail-closed
# --------------------------------------------------------------------------- #
def test_legacy_v1_ledger_migrates_without_guessing_currency(worker,
                                                             tmp_path):
    ledger = tmp_path / "budget.json"
    legacy = {"version": 1, "total_calls": 7, "spent": 3.5,
              "task_calls": {"TSK-OLD": 7}}
    ledger.write_text(json.dumps(legacy), encoding="utf-8")
    r = _run(worker, _deepseek_args(ledger))
    assert r["code"] == 0
    res = r["results"][0]
    assert res["reserved"] is False
    assert "legacy_unallocated_requires_human" in (res["blocker"] or "")

    # 原字节改名保留；新账本是 sqlite；历史余额如实迁移，不猜币种
    assert list(tmp_path.glob("budget.json.legacy-v1*.json"))
    head = ledger.read_bytes()[:16]
    assert head.startswith(b"SQLite format 3")
    led = BudgetLedger.load(ledger)
    snap = led.snapshot()
    assert snap["legacy_unallocated"] is True
    assert snap["total_calls"] == 7
    assert led.spent("LEGACY") == pytest.approx(3.5, abs=1e-9)


# --------------------------------------------------------------------------- #
# ⑦ 角色分账独立：DeepSeek 的消耗不再占用 HY4 的独立额度
# --------------------------------------------------------------------------- #
def test_role_caps_independent_between_deepseek_and_hy4(worker, tmp_path):
    ledger = tmp_path / "budget.json"
    # DeepSeek 提交一次消耗（max_calls_total=2）
    r = _run(worker, _deepseek_args(ledger, action="consume",
                                    max_calls_total=2,
                                    usage={"prompt_tokens": 100000,
                                           "completion_tokens": 0}))
    assert r["code"] == 0, r["stderr"]
    snap = r["results"][0]
    assert snap["calls_by_role"] == {"deepseek": 1}

    # HY4 以自己的上限继续预占：DeepSeek 的 1 次不占用 HY4 的额度
    r2 = _run(worker, {"ledger": str(ledger), "task_id": "TSK-BUDGET",
                       "action": "reserve", "role": "hy4",
                       "provider": "hy4/tokenhub", "model_id": "hy4",
                       "max_calls_total": 2, "max_calls_per_task": 3,
                       "cost_budget": 10.0, "est_amount": 0.5,
                       "est_currency": "CNY"})
    assert r2["code"] == 0, r2["stderr"]
    assert r2["results"][0]["reserved"] is True

    # 角色 cap 独立生效（不是工作区总量）：此处 r3 的 HY4 角色上限被设为 1，
    # 而 HY4 已用 1（r2 预占），所以按「角色 cap」拦截——DeepSeek 的 1 次消耗
    # 不计入 HY4 的额度；这与 C 修复「角色 cap 与 workspace cap 拆为独立字段」一致。
    r3 = _run(worker, {"ledger": str(ledger), "task_id": "TSK-BUDGET",
                       "action": "reserve", "role": "hy4",
                       "provider": "hy4/tokenhub", "model_id": "hy4",
                       "max_calls_total": 1, "max_calls_per_task": 3,
                       "cost_budget": 10.0, "est_amount": 0.5,
                       "est_currency": "CNY"})
    assert r3["results"][0]["reserved"] is False
    assert "max_calls_total_exceeded(role=hy4)" in (
        r3["results"][0]["blocker"] or "")

    # 金额分账独立：deepseek 桶有账，hy4 桶只有自己的预占
    led = BudgetLedger.load(ledger)
    final = led.snapshot()
    assert final["by_role"]["deepseek"]["CNY"] > 0
    assert "hy4" not in final["by_role"] or \
        final["by_role"]["hy4"].get("CNY", 0.0) == 0.0
    n_ds = sum(1 for v in led.reservations.values() if v["role"] == "deepseek")
    n_hy4 = sum(1 for v in led.reservations.values() if v["role"] == "hy4")
    assert n_ds == 0 and n_hy4 == 1


# --------------------------------------------------------------------------- #
# ⑧ 工作区总预算（独立于角色 cap）作用域：角色之间不误占，workspace 单独约束
#    （C 修复：此前角色 cap 与 workspace cap 共用 max_calls_total 字段，造成
#     角色之间误占额度。现拆为 RoleBudget（按角色）与 WorkspaceBudget（独立））。
# --------------------------------------------------------------------------- #
def test_workspace_budget_scope_separate_from_role_caps(worker, tmp_path):
    # 场景 A：工作区「总调用」上限独立于角色 cap。CNY 预算设很高以免币种干扰。
    ledger_a = tmp_path / "budget-a.json"
    ws_total = {"max_calls_total": 3,
                "cost_budget_by_currency": {"CNY": 100.0}}

    # (a) DeepSeek 提交 1 次：角色 cap 5，工作区已用 1。
    ra = _run(worker, _deepseek_args(
        ledger_a, action="consume", max_calls_total=5,
        cost_budget=10.0, est_amount=0.5, workspace=ws_total,
        usage={"prompt_tokens": 100000, "completion_tokens": 0}))
    assert ra["code"] == 0, ra["stderr"]
    assert BudgetLedger.load(ledger_a).snapshot()["total_calls"] == 1

    # (b) HY4 预占 1 次：角色 cap 5（HY4 已用 0），工作区已用 2 → 放行。
    r2 = _run(worker, {"ledger": str(ledger_a), "task_id": "TSK-WSB",
                       "action": "reserve", "role": "hy4",
                       "provider": "hy4/tokenhub", "model_id": "hy4",
                       "max_calls_total": 5, "max_calls_per_task": 3,
                       "cost_budget": 10.0, "est_amount": 0.5,
                       "est_currency": "CNY", "workspace": ws_total})
    assert r2["code"] == 0, r2["stderr"]
    assert r2["results"][0]["reserved"] is True

    # (c) DeepSeek 再预占 1 次：已用 3（1 提交 + 1 在途 HY4 + 1 在途）→ 工作区满。
    r3 = _run(worker, _deepseek_args(
        ledger_a, task_id="TSK-WSB-DS2", max_calls_total=5, cost_budget=10.0,
        est_amount=0.5, workspace=ws_total))
    assert r3["code"] == 0, r3["stderr"]
    assert r3["results"][0]["reserved"] is True

    # (d) 工作区总量已达 3：DeepSeek 角色 cap 仍有余（5），但工作区总量已满 →
    #     必须按工作区上限拦截（证明角色 cap 不替代、不误占工作区额度；且
    #     在途预占（HY4/DeepSeek 未提交）已计入工作区总量）。
    r4 = _run(worker, _deepseek_args(
        ledger_a, task_id="TSK-WSB-DS3", max_calls_total=5, cost_budget=10.0,
        est_amount=0.5, workspace=ws_total))
    assert r4["code"] == 0, r4["stderr"]
    assert r4["results"][0]["reserved"] is False
    assert "max_calls_total_exceeded(workspace)" in (
        r4["results"][0]["blocker"] or "")

    # 场景 B：跨币种不抵扣。CNY 工作区预算用满，但不应阻断走 USD 的角色。
    ledger_b = tmp_path / "budget-b.json"
    ws_ccy = {"max_calls_total": 100,
              "cost_budget_by_currency": {"CNY": 0.7, "USD": 100.0}}

    # (e) DeepSeek 提交 CNY（实际用量 100k tokens × 2 元/百万 = 0.2 元）。
    rb = _run(worker, _deepseek_args(
        ledger_b, action="consume", max_calls_total=50,
        cost_budget=10.0, est_amount=0.5, est_currency="CNY", workspace=ws_ccy,
        usage={"prompt_tokens": 100000, "completion_tokens": 0}))
    assert rb["code"] == 0, rb["stderr"]
    assert BudgetLedger.load(ledger_b).snapshot()[
        "estimated_spent_by_currency"]["CNY"] == pytest.approx(0.2, abs=1e-8)

    # (f) DeepSeek 再预占 CNY 0.5（在途）→ 工作区 CNY 已用 0.2 + 0.5 = 0.7，恰好到顶。
    r5 = _run(worker, _deepseek_args(
        ledger_b, task_id="TSK-WSB-CNY2", max_calls_total=50, cost_budget=10.0,
        est_amount=0.5, est_currency="CNY", workspace=ws_ccy))
    assert r5["code"] == 0, r5["stderr"]
    assert r5["results"][0]["reserved"] is True

    # (g) Jev 走 USD：CNY 工作区预算已到顶，但 USD 工作区预算（100）充裕 →
    #     跨币种不相加、不抵扣，USD 调用仍放行。
    r6 = _run(worker, {"ledger": str(ledger_b), "task_id": "TSK-WSB-JEV",
                       "action": "reserve", "role": "jev",
                       "provider": "jev/state", "model_id": "jev",
                       "max_calls_total": 500, "max_calls_per_task": 5,
                       "cost_budget": 10.0, "est_amount": 0.5,
                       "est_currency": "USD", "workspace": ws_ccy})
    assert r6["code"] == 0, r6["stderr"]
    assert r6["results"][0]["reserved"] is True

    # (h) 再预占 CNY 0.5 → 工作区 CNY 0.2 + 0.5（在途）+ 0.5 = 1.2 > 0.7 → 拦截。
    r7 = _run(worker, _deepseek_args(
        ledger_b, task_id="TSK-WSB-CNY3", max_calls_total=50, cost_budget=10.0,
        est_amount=0.5, est_currency="CNY", workspace=ws_ccy))
    assert r7["code"] == 0, r7["stderr"]
    assert r7["results"][0]["reserved"] is False
    assert "cost_budget_exhausted(workspace)" in (
        r7["results"][0]["blocker"] or "")

    led_b = BudgetLedger.load(ledger_b)
    final_b = led_b.snapshot()
    # 跨币种账本：CNY 工作区预算到顶（已提交 0.2 + 在途 0.5）；USD 仍只在途（不相加）。
    assert final_b["estimated_spent_by_currency"]["CNY"] == pytest.approx(
        0.2, abs=1e-8)
    assert final_b["reserved_by_currency"]["CNY"] == pytest.approx(0.5, abs=1e-8)
    assert final_b["reserved_by_currency"]["USD"] == pytest.approx(0.5, abs=1e-8)


# --------------------------------------------------------------------------- #
# ⑨ 工作区预算缺失（默认 0）时仅角色硬上限生效：不把 0 解释成无限或自动填大数
# --------------------------------------------------------------------------- #
def test_workspace_budget_default_zero_leaves_role_caps_only(worker, tmp_path):
    ledger = tmp_path / "budget.json"
    # 不传 workspace → 默认 WorkspaceBudget()（max_calls_total=0, 无币种预算）。
    r = _run(worker, _deepseek_args(
        ledger, action="consume", max_calls_total=2,
        cost_budget=10.0, est_amount=0.5,
        usage={"prompt_tokens": 100000, "completion_tokens": 0}))
    assert r["code"] == 0, r["stderr"]
    # DeepSeek 角色 cap=2，已用 1；再预占 1 次角色内仍放行（工作区不参与）。
    r2 = _run(worker, _deepseek_args(
        ledger, task_id="TSK-Z2", max_calls_total=2, cost_budget=10.0,
        est_amount=0.5))
    assert r2["code"] == 0, r2["stderr"]
    assert r2["results"][0]["reserved"] is True
    # 角色 cap 用满后，角色内拦截（非工作区）。
    r3 = _run(worker, _deepseek_args(
        ledger, task_id="TSK-Z3", max_calls_total=2, cost_budget=10.0,
        est_amount=0.5))
    assert r3["code"] == 0, r3["stderr"]
    assert r3["results"][0]["reserved"] is False
    assert "max_calls_total_exceeded(role=deepseek)" in (
        r3["results"][0]["blocker"] or "")


# --------------------------------------------------------------------------- #
# ⑩ D-2：已存在的 sqlite 缺状态（表/行缺失）一律 fail-closed，绝不当新账本把余额当 0
# --------------------------------------------------------------------------- #
def test_existing_sqlite_missing_state_is_fail_closed(worker, tmp_path):
    import sqlite3
    ledger = tmp_path / "budget.json"
    # 构造「有效 sqlite 头 + ledger_state 表但无状态行」的文件（建表后中断 / 行丢失）。
    conn = sqlite3.connect(str(ledger))
    conn.execute(
        "CREATE TABLE ledger_state (id INTEGER PRIMARY KEY CHECK (id=1), "
        "payload TEXT NOT NULL)")
    conn.commit()
    conn.close()

    # 真实子进程加载：应诚实阻断，不当新账本（历史余额不能当 0）。
    r = _run(worker, {"ledger": str(ledger), "action": "snapshot"})
    assert r["code"] == 3
    assert r["errors"] and ("状态缺失" in r["errors"][0] or "拒绝" in r["errors"][0])
    with pytest.raises(InvalidInput, match="状态缺失|拒绝"):
        BudgetLedger.load(ledger)


# --------------------------------------------------------------------------- #
# ⑪ D-1：迁移三个检查点**真实硬退出**（子进程 os._exit，不打补丁绕过任何清理），
#      重启后必须读到旧完整状态或新完整状态，绝不把历史余额当 0。
#      （修复前：迁移是「旧账本先改名 → 再保存新库」，中间崩溃会连新库一起丢。）
# --------------------------------------------------------------------------- #
def _seed_legacy_v2(ledger: Path) -> None:
    ledger.write_text(json.dumps({
        "version": 2, "total_calls": 6, "task_calls": {"TSK-OLD": 6},
        "spent_by_currency": {"CNY": 3.0},
        "reservations": {}, "reserved_calls": 0,
        "by_role": {"deepseek": {"CNY": 3.0}},
    }, ensure_ascii=False), encoding="utf-8")


@pytest.mark.parametrize("crash_at,expect_state", [
    ("before_temp_save", "path_still_json_no_temp"),
    ("after_temp_save", "path_still_json"),   # 临时库已写、尚未备份安装
    ("after_backup", "path_still_json"),
    ("before_install", "path_still_json"),   # source remains active until atomic replacement
    ("after_install", "path_installed"),      # 已安装、备份保留
])
def test_migration_crash_checkpoints_never_zero_history(worker, tmp_path,
                                                        crash_at, expect_state):
    ledger = tmp_path / "budget.json"
    _seed_legacy_v2(ledger)

    # 真实子进程在迁移检查点硬退出（退出码 9 = os._exit，非异常路径）。
    crash = _run(worker, {"ledger": str(ledger), "action": "snapshot",
                          "crash_at": crash_at})
    assert crash["code"] == 9, (crash["code"], crash["stderr"])

    # 崩溃后的实际文件系统状态必须与检查点语义一致（不假设、直接看盘）。
    if expect_state.startswith("path_still_json"):
        assert ledger.read_text(encoding="utf-8").lstrip().startswith("{")
        if expect_state != "path_still_json_no_temp":
            assert list(ledger.parent.glob("budget.migrate-*.tmp"))
    elif expect_state == "path_missing":
        assert not ledger.exists()
        assert list(ledger.parent.glob("budget.migrate-*.tmp"))
    else:
        assert ledger.read_bytes()[:16].startswith(b"SQLite format 3")

    # 重启恢复：新子进程正常 load，历史 6 次调用 / CNY 3.0 必须完整保留。
    r = _run(worker, {"ledger": str(ledger), "action": "snapshot"})
    assert r["code"] == 0, (r["errors"], r["stderr"])
    snap = r["results"][0]
    assert snap["total_calls"] == 6, "迁移崩溃后不得把历史余额当 0"
    assert snap["spent_by_currency"]["CNY"] == pytest.approx(3.0, abs=1e-8)
    # v2 未记录按角色调用数：不编造，标「角色数不可知」（按 total_calls 作上界）；
    # 但按角色的**金额分账**是 v2 有的，必须原样保留。
    assert snap["calls_by_role"] == {}
    assert snap["legacy_role_calls_unknown"] is True
    assert snap["by_role"]["deepseek"]["CNY"] == pytest.approx(3.0, abs=1e-8)
    # 原始 JSON 字节始终以 legacy-v2 形式保留，不被覆盖或删除。
    legacy = ledger.with_suffix(ledger.suffix + ".legacy-v2.json")
    assert legacy.is_file()
    assert json.loads(legacy.read_text(encoding="utf-8"))["total_calls"] == 6
    # 恢复完成后 active 账本已是 sqlite（原 JSON 不再冒充账本）。
    assert ledger.read_bytes()[:16].startswith(b"SQLite format 3")


def test_concurrent_legacy_migrations_keep_all_history(worker, tmp_path):
    ledger = tmp_path / "budget.json"
    _seed_legacy_v2(ledger)
    original = ledger.read_bytes()
    args = {"ledger": str(ledger), "action": "snapshot"}
    first, second = _spawn(worker, args), _spawn(worker, args)
    for proc in (first, second):
        out = _collect(proc)
        assert out["code"] == 0, out
        assert out["results"][0]["total_calls"] == 6
    assert ledger.with_suffix(".json.legacy-v2.json").read_bytes() == original



def test_task_quota_is_role_scoped_for_settled_and_inflight_calls(tmp_path):
    from finrisk.modeladapter import ModelResult, WorkspaceBudget
    from finrisk.modelconfig import ModelConfig

    path = tmp_path / "budget.json"
    daily = ModelConfig(mode="real", role="deepseek", max_calls_per_task=1)
    intent = ModelConfig(mode="real", role="jev", max_calls_per_task=1)
    ledger = BudgetLedger.load(path)
    first = ledger.reserve(daily, "TSK-quota", 0, "CNY")
    assert first["reserved"]
    assert not ledger.reserve(daily, "TSK-quota", 0, "CNY")["reserved"]
    ledger.settle(first["reservation_id"], daily, "TSK-quota",
                  ModelResult(request_id="REQ-daily", status="ok"))
    ledger = BudgetLedger.load(path)
    assert not ledger.reserve(daily, "TSK-quota", 0, "CNY")["reserved"]
    ledger.workspace_budget = WorkspaceBudget(max_calls_total=1)
    blocked = ledger.reserve(intent, "TSK-quota", 0, "CNY")
    assert "max_calls_total_exceeded(workspace)" in blocked["blocker"]
    ledger.workspace_budget = WorkspaceBudget()
    second = ledger.reserve(intent, "TSK-quota", 0, "CNY")
    assert second["reserved"]
    assert not ledger.reserve(intent, "TSK-quota", 0, "CNY")["reserved"]
    assert ledger.snapshot()["total_calls"] == 1


def test_zero_call_caps_mean_unlimited_but_negative_is_rejected(tmp_path):
    """0 = 显式不限次数（用户要求每日调用不限）；负数仍非法，金额约束不受影响。"""
    from finrisk.modeladapter import BudgetLedger, ModelResult, WorkspaceBudget
    from finrisk.modelconfig import ModelConfig

    unlimited = ModelConfig(mode="real", role="deepseek", cost_budget=10.0,
                            max_calls_total=0, max_calls_per_task=0)
    ledger = BudgetLedger.load(tmp_path / "budget.json")
    for index in range(4):
        res = ledger.reserve(unlimited, "TSK-unlimited", 0, "CNY")
        assert res["reserved"], res
        ledger.settle(res["reservation_id"], unlimited, "TSK-unlimited",
                      ModelResult(request_id=f"REQ-{index}", status="ok"))
    # 次数不限：同一任务第 4 次仍然放行；总计数如实累计，不写 0。
    assert ledger.snapshot()["total_calls"] == 4
    assert ledger.check(unlimited, "TSK-unlimited") is None

    negative = ModelConfig(mode="real", role="deepseek", cost_budget=10.0,
                           max_calls_total=-1, max_calls_per_task=0)
    blockers = negative.preflight()
    assert any("call caps" in b or "call_budget_invalid" in b for b in blockers), blockers
    assert "call_budget_invalid" in (ledger.check(negative, "TSK-unlimited") or "")

    # 不限次数不等于不限金额：金额上限仍然 fail-closed。
    capped = ModelConfig(mode="real", role="deepseek", cost_budget=1.0,
                         max_calls_total=0, max_calls_per_task=0)
    ledger.workspace_budget = WorkspaceBudget(max_calls_total=0,
                                             cost_budget_by_currency={"CNY": 0.5})
    res = ledger.reserve(capped, "TSK-unlimited", 0.6, "CNY")
    assert not res["reserved"]
    assert "cost_budget_exhausted(workspace)" in res["blocker"]
