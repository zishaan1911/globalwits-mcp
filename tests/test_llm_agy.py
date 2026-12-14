"""Tests for sending AI requests through the Antigravity CLI (agy), with fallbacks."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess

import pytest

from globalwits_mcp.reporting import llm


@pytest.fixture
def fake_agy(tmp_path: Path, monkeypatch):
    exe = tmp_path / "agy.exe"
    exe.write_text("fake")
    monkeypatch.setenv("GLOBALWITS_USE_AGY", "true")
    monkeypatch.setenv("GLOBALWITS_AGY_PATH", str(exe))
    monkeypatch.setenv("GLOBALWITS_PROJECT_ROOT", str(tmp_path))
    for key in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENAI_API_KEY", "GLOBALWITS_AGY_MODEL"):
        monkeypatch.delenv(key, raising=False)
    calls: list[dict] = []
    reply = {"status": "SUCCESS", "response": '{"0": "Oak"}'}

    def run(args, **kw):
        calls.append({"args": args, **kw})
        out = '{"event":"step_update"}\n' + json.dumps({"event": "result", "result": reply}) + "\n"
        return subprocess.CompletedProcess(args, 0, out.encode(), b"")

    monkeypatch.setattr(llm.subprocess, "run", run)
    return calls, reply


async def test_agy_is_tried_first_and_gets_the_prompt_on_stdin(fake_agy) -> None:
    calls, _ = fake_agy
    assert llm.llm_providers()[0] == "agy"
    assert await llm.llm_json("Classify.", "Items: OAK BOARDS") == {"0": "Oak"}
    call = calls[0]
    assert call["args"][-1] == "-p=" and "OAK BOARDS" not in " ".join(call["args"])
    sent = json.loads(call["input"].decode())
    assert sent["event"] == "user" and "Do not use any tools" in sent["message"]["content"]
    assert "OAK BOARDS" in sent["message"]["content"]
    assert Path(call["cwd"]).name == "agy_workspace"
    assert "--dangerously-skip-permissions" not in call["args"]


async def test_model_can_be_chosen(fake_agy, monkeypatch) -> None:
    calls, _ = fake_agy
    monkeypatch.setenv("GLOBALWITS_AGY_MODEL", "gemini-4-neon-low")
    await llm.llm_json("s", "u")
    args = calls[0]["args"]
    assert args[args.index("--model") + 1] == "gemini-4-neon-low"


async def test_a_blocked_tool_call_falls_back_to_an_api_key(fake_agy, monkeypatch) -> None:
    _, reply = fake_agy
    reply.update(status="SUCCESS", response="", denied_actions=[{"action": "command"}])
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    seen = []

    async def api(provider, model, system, user, temperature, timeout_s):
        seen.append(provider)
        return {"ok": True}

    monkeypatch.setattr(llm, "_api_json", api)
    assert llm.llm_providers() == ["agy", "gemini"]
    assert await llm.llm_json("s", "u") == {"ok": True} and seen == ["gemini"]


async def test_all_failing_raises(fake_agy) -> None:
    _, reply = fake_agy
    reply.update(status="ERROR", error="quota exhausted", response="")
    with pytest.raises(RuntimeError, match="quota exhausted"):
        await llm.llm_json("s", "u")


def test_switching_agy_off(monkeypatch) -> None:
    monkeypatch.setenv("GLOBALWITS_USE_AGY", "false")
    assert llm.agy_path() is None
