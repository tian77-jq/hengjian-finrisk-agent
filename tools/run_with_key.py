"""无回显密钥启动器：只把**本次产品测试 Key** 注入明确的 finrisk 子进程。

任务书 H2/H5 建议新增的小工具（此前不存在）。它解决的是「用户不想把 Key 贴到
对话/附件/命令行/仓库」这一实际约束，而不是加密保险箱：

- 由用户本人在本机终端运行，`getpass` 无回显输入；
- Key 只经**子进程环境变量**注入，不进入 argv、不写文件、不改全局环境；
- 子进程环境按白名单重建：只透传 OS 必需变量与 `FINRISK_*` 配置，且**排除**
  任何看起来像密钥的 `FINRISK_*`（如 `FINRISK_ROLE_JEV_CREDENTIAL_ENV` 之外的
  `*_KEY`），避免把无关开发凭据整包转发；
- 变量名与 argv 由受控角色表生成，不接受任意命令；
- 结束（含异常）后清除本进程内的引用；这不等于擦除操作系统/子进程内的副本，
  文档不得夸大。

用法（在 `dev/finrisk` 目录下）：

    python tools/run_with_key.py --role deepseek --entry model-check
    python tools/run_with_key.py --role jev --entry model-probe --live
    python tools/run_with_key.py --role jev --entry intent-decide --task TSK-... --utterance "..."

`--dry-run` 只打印将注入的变量名与 argv（不含 Key），不提示输入、不启动子进程。
"""
from __future__ import annotations

import argparse
import getpass
import os
import re
import subprocess
import sys
import warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"

#: 允许的角色与对应的官方/通道凭据变量名（与 routing.ROLE_CONFIG_TEMPLATE 一致）。
ROLE_CREDENTIAL_ENV: dict[str, str] = {
    "jev": "TYPESAFE_API_KEY",
    "deepseek": "FINRISK_TOKENHUB_API_KEY",
    "hy4": "FINRISK_TOKENHUB_API_KEY",
}

#: 允许的入口（受控，不接受任意子命令）。
#: Phase 4J：加入 `assistant-run`——当前产品编排入口（Jev 判断 → 代码校验 →
#: 日常/深入生成）。旧 `intent-decide` 保持兼容，但它默认不带对象注册表，
#: 不能用来评价「产品的目标选择能力」。
ENTRIES = ("model-check", "model-probe", "intent-decide", "explain-generate",
           "assistant-run")

#: 子进程必须继承的 OS 变量（Windows 与 POSIX 的并集，缺失即跳过）。
OS_ENV_PASSTHROUGH = (
    "PATH", "PATHEXT", "SystemRoot", "SYSTEMDRIVE", "WINDIR", "COMSPEC",
    "TEMP", "TMP", "TMPDIR", "HOME", "USERPROFILE", "APPDATA",
    "LOCALAPPDATA", "NUMBER_OF_PROCESSORS", "LANG", "LC_ALL", "PYTHONIOENCODING",
)

#: 看起来像密钥的变量名——即使以 FINRISK_ 开头也不透传。
#: 注意 `*_CREDENTIAL_ENV` 是**变量名**而非密钥值，必须透传，否则子进程会回退到
#: 默认变量名、与本次注入的名字错配。
_SECRET_SUFFIXES = ("_KEY", "_TOKEN", "_SECRET", "_PASSWORD", "_APIKEY")
CONFIG_FIELDS = {"MODE", "PROVIDER", "ENDPOINT", "MODEL_ID", "CREDENTIAL_ENV", "CREDENTIAL_SOURCE", "THINKING_MODE",
                 "CONTRACT_VERIFIED", "REQUEST_MAPPING", "RESPONSE_MAPPING",
                 "AUTH_HEADER", "AUTH_SCHEME", "TIMEOUT", "MAX_OUTPUT_TOKENS",
                 "MAX_CALLS_PER_TASK", "MAX_CALLS_TOTAL", "COST_BUDGET", "COST_POLICY",
                 "UNKNOWN_COST_RESERVE", "CURRENCY", "PROMPT_VERSION", "SCHEMA_VERSION"}
ROUTE_FIELDS = {"STRATEGY", "ALLOW_REAL", "HY4_ENABLED", "HY4_MAX_CALLS", "HY4_BUDGET_CNY",
                "DEEPSEEK_MAX_CALLS", "DEEPSEEK_BUDGET_CNY", "JEV_BUDGET_USD", "LIVE_EVAL",
                "WORKSPACE_MAX_CALLS", "WORKSPACE_COST_BUDGET_CNY", "WORKSPACE_COST_BUDGET_USD"}

_ENV_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")


def resolve_credential_env(role: str, environ: dict[str, str] | None = None) -> str:
    """该角色允许注入的凭据变量名；非法值直接拒绝（不猜测）。"""
    env = environ if environ is not None else os.environ
    override = (env.get(f"FINRISK_ROLE_{role.upper()}_CREDENTIAL_ENV") or "").strip()
    name = override or ROLE_CREDENTIAL_ENV[role]
    if not _ENV_NAME_RE.match(name) or name in {k.upper() for k in OS_ENV_PASSTHROUGH} or name.startswith(("PYTHON", "FINRISK_ROLE_", "FINRISK_ROUTE_", "FINRISK_MODEL_")):
        raise ValueError("凭据变量名非法或占用系统/配置变量（只允许独立的大写凭据变量名）")
    return name


def _looks_secret(name: str) -> bool:
    upper = name.upper()
    return upper.endswith(_SECRET_SUFFIXES) or "SECRET" in upper or "PASSWORD" in upper


def build_child_env(secret_env_name: str, secret: str,
                    environ: dict[str, str] | None = None) -> dict[str, str]:
    """白名单重建子进程环境：OS 必需变量 + FINRISK_* 配置（排除密钥类）+ 本次 Key。"""
    env = environ if environ is not None else os.environ
    child = {k: v for k, v in env.items() if k.upper() in {n.upper() for n in OS_ENV_PASSTHROUGH}}
    for key, value in env.items():
        if not key.startswith("FINRISK_"):
            continue
        if key == secret_env_name:
            continue              # 父进程里可能残留的同名 Key 不直接透传
        if _looks_secret(key):
            continue              # 其他角色的凭据一律不转发
        prefixes = ("FINRISK_MODEL_", "FINRISK_ROLE_JEV_", "FINRISK_ROLE_DEEPSEEK_", "FINRISK_ROLE_HY4_")
        if (any(key.startswith(p) and key[len(p):] in CONFIG_FIELDS for p in prefixes)
                or key.startswith("FINRISK_ROUTE_") and key[len("FINRISK_ROUTE_"):] in ROUTE_FIELDS
                or key == "FINRISK_INTENT_LAYER"):
            child[key] = value
    child["PYTHONPATH"] = str(SRC)  # do not inherit arbitrary code injection paths
    child[secret_env_name] = secret
    return child


def build_argv(role: str, entry: str, *, task: str | None = None,
               utterance: str | None = None, live: bool = False,
               db: str = "var/finrisk.db", mode: str = "auto",
               scope: str | None = None) -> list[str]:
    """受控 argv：entry 只能来自 ENTRIES，参数按入口白名单拼装。"""
    if entry not in ENTRIES:
        raise ValueError(f"不允许的入口：{entry!r}（只允许 {ENTRIES}）")
    if live and entry != "model-probe":
        raise ValueError("--live仅用于model-probe")
    if entry == "assistant-run":
        # 当前产品编排入口：不接 --role（最终路由由服务端决定），
        # 也不替调用方把 scope 补成 all——范围必须交产品校验。
        if not task:
            raise ValueError("assistant-run 需要 --task")
        if mode not in ("auto", "daily", "deep"):
            raise ValueError("assistant-run 的 --mode 只允许 auto/daily/deep")
        argv = [sys.executable, "-m", "finrisk", entry,
                "--task", task, "--mode", mode, "--db", db, "--json"]
        if utterance is not None:
            argv += ["--utterance", utterance]
        if scope is not None:
            argv += ["--scope", scope]
        return argv
    if entry == "intent-decide":
        if role != "jev":
            raise ValueError("intent-decide只能使用jev角色")
        # intent-decide 不接受 --role（角色由入口自身决定），参数必须齐备。
        if not task:
            raise ValueError("intent-decide 需要 --task")
        if not utterance:
            raise ValueError("intent-decide 需要 --utterance")
        return [sys.executable, "-m", "finrisk", entry,
                "--task", task, "--utterance", utterance, "--db", db, "--json"]
    if entry == "explain-generate":
        if role != "deepseek" or not task:
            raise ValueError("首版解释入口仅允许deepseek且必须指定--task；HY4只走独立评测")
        return [sys.executable, "-m", "finrisk", entry, "--task", task, "--db", db, "--json"]
    argv = [sys.executable, "-m", "finrisk", entry, "--role", role, "--db", db, "--json"]
    if entry == "model-probe":
        if task:
            argv += ["--task", task]
        if live:
            argv.append("--live")
        if utterance:
            argv += ["--utterance", utterance]
    return argv


def main(argv: list[str] | None = None, *, prompt=None,
         runner=None, environ: dict[str, str] | None = None,
         out=None) -> int:
    """返回退出码；退化为可注入的纯函数，便于离线测试（无需真实终端）。"""
    out = out or sys.stdout
    prompt = prompt or getpass.getpass
    runner = runner or subprocess.run
    env = environ if environ is not None else os.environ

    parser = argparse.ArgumentParser(
        prog="run_with_key",
        description="无回显输入本次产品测试 Key，只注入到明确的 finrisk 子进程")
    parser.add_argument("--role", required=True, choices=sorted(ROLE_CREDENTIAL_ENV))
    parser.add_argument("--entry", required=True, choices=ENTRIES)
    parser.add_argument("--task", default=None)
    parser.add_argument("--utterance", default=None)
    parser.add_argument("--db", default="var/finrisk.db")
    parser.add_argument("--mode", default="auto", choices=("auto", "daily", "deep"),
                        help="assistant-run 专用：自动判断 / 日常解释 / 深入分析")
    parser.add_argument("--scope", default=None,
                        help="assistant-run 专用：all 或 refs:<fact_id>[,<fact_id>...]；"
                             "不填则交产品范围校验，不自动补成 all")
    parser.add_argument("--from-vault", action="store_true",
                        help="使用当前Windows用户已保存的指定凭据，不要求输入、不导出到环境")
    parser.add_argument("--live", action="store_true",
                        help="model-probe 专用：显式触发真实受控联调")
    parser.add_argument("--dry-run", action="store_true",
                        help="只打印变量名与 argv，不提示输入、不启动子进程")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code)

    try:
        secret_name = resolve_credential_env(args.role, env)
        child_argv = build_argv(args.role, args.entry, task=args.task,
                                utterance=args.utterance, live=args.live,
                                db=args.db, mode=args.mode, scope=args.scope)
    except ValueError as exc:
        print(f"[停止] {exc}", file=sys.stderr)
        return 2

    if args.dry_run:
        print(f"[dry-run] 将注入变量名：{secret_name}（值不显示、不读取）")
        print("[dry-run] 子进程 argv：" + " ".join(child_argv))
        return 0

    secret = None
    if not args.from_vault:
        # getpass 无法关闭回显时必须停止，绝不退回普通 input（H2）。
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                secret = prompt("请输入本次产品测试 Key（无回显）：")
        except (getpass.GetPassWarning, EOFError, KeyboardInterrupt) as exc:
            print(f"[停止] 无法安全无回显输入（{type(exc).__name__}）；"
                  "请在支持无回显的本机终端重试，未启动任何子进程", file=sys.stderr)
            return 3
        if not secret or not secret.strip():
            secret = None
            print("[停止] 未输入 Key，不启动真实联调", file=sys.stderr)
            return 3

    child_env = build_child_env(secret_name, secret or "", env)
    if args.from_vault:
        child_env.pop(secret_name, None)
        child_env["FINRISK_ROLE_" + args.role.upper() + "_CREDENTIAL_SOURCE"] = "windows"
    if args.entry == "explain-generate":
        # Explicit bridge to the existing FINRISK_MODEL_* consumer; do not alter global env.
        for name in list(child_env):
            if name.startswith("FINRISK_MODEL_"):
                child_env.pop(name)
        for name, value in list(child_env.items()):
            if name.startswith("FINRISK_ROLE_DEEPSEEK_"):
                child_env["FINRISK_MODEL_" + name[len("FINRISK_ROLE_DEEPSEEK_"):]] = value
        child_env["FINRISK_MODEL_PROVIDER"] = child_env.get("FINRISK_ROLE_DEEPSEEK_PROVIDER", "deepseek/tokenhub")
        child_env["FINRISK_MODEL_CREDENTIAL_ENV"] = secret_name
        child_env.setdefault("FINRISK_MODEL_COST_POLICY", "observe")
    try:
        print(f"[运行] entry={args.entry} role={args.role} "
              f"注入变量={secret_name}（值不显示）", file=out)
        proc = runner(child_argv, env=child_env, shell=False,
                      cwd=str(ROOT), check=False)
        return int(getattr(proc, "returncode", 0) or 0)
    finally:
        child_env.pop(secret_name, None)
        child_env = None          # noqa: F841 - 清除本进程引用（非内存擦除保证）
        secret = None


if __name__ == "__main__":
    raise SystemExit(main())
