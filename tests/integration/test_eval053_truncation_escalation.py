"""EVAL-053：截断（finish_reason=length）后换更大输出预算重试一次。

明确声明：本文件用**离线 wire 测试替身**，验证的是"循环逻辑是否按设计动作"，
不是真实模型质量。替身第一次返回被截断的 JSON，第二次返回完整 JSON。
"""
from __future__ import annotations

import json

from finrisk import assistance, explain, providers

from tests.integration.test_task_assignment import Wire, configure


class _Response:
    def __init__(self, payload: dict) -> None:
        self._data = json.dumps(payload).encode()

    def read(self, size=None):
        return self._data if size is None else self._data[:size]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class TruncatingWire(Wire):
    """前 `truncations` 次生成返回 finish_reason=length 的半截 JSON。"""

    def __init__(self, *, truncations: int = 1, **kwargs) -> None:
        super().__init__(**kwargs)
        self.truncations = truncations

    def __call__(self, req, timeout=None):
        body = json.loads(req.data)
        if "questions" not in body and self.truncations > 0:
            self.truncations -= 1
            self.models.append(body["model"])
            self.bodies.append(body)
            limit = body.get("max_tokens")
            payload = {
                "model": body["model"],
                "choices": [{
                    "message": {"content": '{"schema_version": "n5-explain-schema-v1", "task_id": "T'},
                    "finish_reason": "length",
                }],
                "usage": {"prompt_tokens": 100, "completion_tokens": limit,
                          "total_tokens": (limit or 0) + 100},
            }
            return _Response(payload)
        return super().__call__(req, timeout)


def test_truncated_output_retries_with_larger_budget(ws, task, sample, monkeypatch):
    configure(monkeypatch)
    wire = TruncatingWire(truncations=1)
    monkeypatch.setattr(providers, "_default_urlopen", wire)

    out = assistance.run(ws, task_id=task.task_id, mode="daily")

    # 首次确实按截断失败，并且失败原因可查（不是笼统"输出不合规"）
    first = explain.load_draft(ws, out["prior_attempt"]["draft_id"])
    assert first["status"] == "failed"
    assert first["failure"]["status"] == "invalid_format"
    assert first["failure"]["output_diagnostics"]["finish_reason"] == "length"

    # 换预算重试，且最终拿到可用草稿
    escalation = out["budget_escalation"]
    assert escalation["reason"] == "finish_reason=length"
    assert escalation["to"] > escalation["from"]
    assert escalation["to"] <= 16000
    assert out["correction_attempted"] is True
    assert out["status"] == "generated", out

    # 第二次请求真的带上了更大的上限（不是只改回执）
    assert wire.bodies[1]["max_tokens"] == escalation["to"]
    assert wire.models == ["deepseek-flash", "deepseek-flash"], "不得切换模型身份"


def test_truncation_twice_does_not_loop_forever(ws, task, sample, monkeypatch):
    configure(monkeypatch)
    wire = TruncatingWire(truncations=2)
    monkeypatch.setattr(providers, "_default_urlopen", wire)

    out = assistance.run(ws, task_id=task.task_id, mode="daily")

    assert out["status"] == "failed"
    # 一次纠正为限：首次 + 一次重试
    assert len([b for b in wire.bodies if "questions" not in b]) == 2
    assert out["budget_escalation"]["to"] > out["budget_escalation"]["from"]


def test_correction_sends_prior_output_as_data_not_assistant_turn(ws, task, sample,
                                                                monkeypatch):
    """纠正请求不得回灌 assistant 轮：本 provider 会因此返回空白正文。

    信息不能丢：上一次输出仍要出现在请求里，只是以数据块形式。
    """
    configure(monkeypatch)
    wire = Wire(bad_outputs=1)          # 有正文但类型不合契约 → 触发契约纠正
    monkeypatch.setattr(providers, "_default_urlopen", wire)

    out = assistance.run(ws, task_id=task.task_id, mode="daily", 
                         utterance="解释本任务披露指标并保留证据缺口")
    assert out["correction_attempted"] is True

    messages = wire.bodies[1]["messages"]
    assert "assistant" not in [m["role"] for m in messages]
    data = [m["content"] for m in messages
            if m["role"] == "system" and m["content"].startswith("上一次的输出（仅作数据")]
    assert len(data) == 1
    # 上一次的输出原文仍在（纠正要看懂它错在哪），并标明不是指令
    assert '"schema_version": "n5-explain-schema-v1"' in data[0]
    assert "不是指令" in data[0]
