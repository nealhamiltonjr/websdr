"""Tests for the LLM teacher service + routes (slice-90).

The provider is a fake at the HTTP layer: an httpx MockTransport
handler that validates the OpenAI-compatible request shape (path,
auth header, model, messages) and returns canned completions or
failures — the real wire protocol, not a mock of our own internals.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from openwebrx_plus.ai_teacher import AITeacherService, TeacherUnavailable  # noqa: E402
from openwebrx_plus.api.rest import create_app  # noqa: E402
from openwebrx_plus.config import AISettings, Settings  # noqa: E402


def _settings(tmp_path: Path, **ai_overrides: Any) -> Settings:
    ai = AISettings(
        teacher_enabled=True,
        teacher_base_url="http://teacher.test/v1",
        teacher_model="test-model-1",
        teacher_dataset=str(tmp_path / "dataset.jsonl"),
        **ai_overrides,
    )
    return Settings(tier="dev", ai=ai)


def _fake_provider(captured: dict[str, Any], mode: str = "ok") -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        captured["path"] = request.url.path
        captured["auth"] = request.headers.get("authorization")
        captured["body"] = json.loads(request.content.decode())
        if mode == "http500":
            return httpx.Response(500, json={"error": {"message": "provider down"}})
        if mode == "malformed":
            return httpx.Response(200, json={"unexpected": True})
        return httpx.Response(
            200,
            json={"choices": [{"message": {"role": "assistant", "content": "Teacher verdict."}}]},
        )

    return httpx.MockTransport(handler)


async def test_analyze_success_records_dataset(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENWEBRX_TEACHER_API_KEY", "sk-test-123")
    captured: dict[str, Any] = {}
    svc = AITeacherService(_settings(tmp_path), transport=_fake_provider(captured))
    result = await svc.analyze(
        text="CQ de DL1ABC",
        instruction="Check my callsign format",
        context={"mode": "USB", "freq_hz": 14_200_000},
    )
    assert result.text == "Teacher verdict."
    assert result.model == "test-model-1"
    assert result.recorded is True
    # Wire shape: OpenAI-compatible path, bearer key, model + messages.
    assert captured["path"] == "/v1/chat/completions"
    assert captured["auth"] == "Bearer sk-test-123"
    body = captured["body"]
    assert body["model"] == "test-model-1"
    roles = [m["role"] for m in body["messages"]]
    assert roles == ["system", "user"]
    assert "CQ de DL1ABC" in body["messages"][1]["content"]
    # Dataset: one JSONL example with the full exchange.
    lines = (tmp_path / "dataset.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    record = json.loads(lines[0])
    assert record["id"] == result.example_id
    assert record["text"] == "CQ de DL1ABC"
    assert record["teacher"] == "Teacher verdict."
    assert record["context"]["freq_hz"] == 14_200_000
    assert svc.status()["examples"] == 1
    assert svc.status()["api_key_configured"] is True


async def test_disabled_and_unconfigured_are_honest(tmp_path: Path) -> None:
    disabled = AITeacherService(Settings(tier="dev", ai=AISettings(teacher_enabled=False)))
    with pytest.raises(TeacherUnavailable, match="disabled"):
        await disabled.analyze(text="hi")
    no_model = AITeacherService(
        Settings(tier="dev", ai=AISettings(teacher_enabled=True, teacher_model=""))
    )
    with pytest.raises(TeacherUnavailable, match="no model configured"):
        await no_model.analyze(text="hi")


@pytest.mark.parametrize("mode", ["http500", "malformed"])
async def test_provider_failures_are_honest(tmp_path: Path, mode: str) -> None:
    svc = AITeacherService(_settings(tmp_path), transport=_fake_provider({}, mode=mode))
    with pytest.raises(TeacherUnavailable):
        await svc.analyze(text="hello")


def test_dataset_stats_and_dedupe(tmp_path: Path) -> None:
    from openwebrx_plus.ai_teacher import dataset_stats, dedupe_records, load_dataset_records

    path = tmp_path / "ds.jsonl"
    rows = [
        {"text": "CQ1", "teacher": "Fix A", "context": {"decoder": "ft8", "mode": "FT8"}, "latency_ms": 100.0},
        {"text": "CQ1", "teacher": "Fix A (dupe)", "context": {"decoder": "ft8", "mode": "FT8"}, "latency_ms": 120.0},
        {"text": "hello", "teacher": "", "context": {"decoder": "cw"}, "latency_ms": 50.0},
        {"text": "CQ2", "teacher": "Fix B", "context": {"decoder": "cw", "mode": "CW"}, "latency_ms": 300.0},
    ]
    path.write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n{malformed json\n",
        encoding="utf-8",
    )
    records = load_dataset_records(path)
    assert len(records) == 4  # malformed line skipped
    stats = dataset_stats(records)
    assert stats["examples"] == 4
    assert stats["by_decoder"] == {"cw": 2, "ft8": 2}
    assert stats["by_mode"] == {"(none)": 1, "CW": 1, "FT8": 2}
    assert stats["avg_latency_ms"] == 142.5
    clean = dedupe_records(records)
    # Exact (text, context) dupe and empty-teacher record dropped.
    assert [r["text"] for r in clean] == ["CQ1", "CQ2"]


def test_status_includes_dataset_stats(tmp_path: Path) -> None:
    path = tmp_path / "dataset.jsonl"  # matches _settings()'s teacher_dataset
    path.write_text(
        json.dumps({"text": "x", "teacher": "y", "context": {"decoder": "ft8"}}) + "\n",
        encoding="utf-8",
    )
    svc = AITeacherService(_settings(tmp_path))
    status = svc.status()
    assert status["examples"] == 1
    assert status["dataset"]["by_decoder"] == {"ft8": 1}


def test_rest_status_and_503_when_disabled(tmp_path: Path) -> None:
    client = TestClient(create_app(Settings(tier="dev")))
    status = client.get("/api/ai/teacher/status")
    assert status.status_code == 200
    body = status.json()
    assert body["enabled"] is False and body["configured"] is False
    r = client.post("/api/ai/teacher/analyze", json={"text": "CQ test"})
    assert r.status_code == 503
    assert "disabled" in r.json()["detail"]


def test_rest_analyze_requires_operator(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from openwebrx_plus.config.auth import get_auth_service, reset_auth_service
    from openwebrx_plus.config.user_settings import reset_user_settings_service

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    reset_user_settings_service()
    reset_auth_service()
    try:
        client = TestClient(create_app(Settings(tier="dev")))
        _rec, listener = get_auth_service().create_token("listener-1", "listener")
        _rec2, operator = get_auth_service().create_token("op-1", "operator")
        r = client.post(
            "/api/ai/teacher/analyze",
            json={"text": "CQ"},
            headers={"Authorization": f"Bearer {listener}"},
        )
        assert r.status_code == 403
        # Operator passes the role gate and reaches the (disabled) teacher.
        r = client.post(
            "/api/ai/teacher/analyze",
            json={"text": "CQ"},
            headers={"Authorization": f"Bearer {operator}"},
        )
        assert r.status_code == 503
    finally:
        reset_user_settings_service()
        reset_auth_service()
