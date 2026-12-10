"""Minimal JSON-mode LLM client shared by species classification and report insights.

Providers, in order of preference:
  host    -> the MCP client's own model (Antigravity), via MCP sampling, when the client supports it.
             No API key needed. Set GLOBALWITS_USE_HOST_MODEL=false to skip it.
  gemini  -> GEMINI_API_KEY / GOOGLE_API_KEY in the environment or .env (default gemini-2.5-flash)
  openai  -> OPENAI_API_KEY (default gpt-4o-mini)
GLOBALWITS_LLM_MODEL overrides the API model name.

When none is available, insights are marked "pending_agent" and the agent in the client writes the
brief itself (see globalwits_save_ai_brief), so a separate key is never required.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any

import httpx
from mcp import types

import globalwits_mcp.config  # noqa: F401  (loads the project's .env into os.environ)


_HOST_SESSION: Any = None


def register_host_session(session: Any) -> None:
    """Remember the client session if the client can run prompts for us (MCP sampling)."""
    global _HOST_SESSION
    try:
        if session is not None and session.check_client_capability(
            types.ClientCapabilities(sampling=types.SamplingCapability())
        ):
            _HOST_SESSION = session
    except Exception:
        pass


def host_model_available() -> bool:
    return _HOST_SESSION is not None and os.getenv("GLOBALWITS_USE_HOST_MODEL", "true").lower() != "false"


def _parse_json_text(text: str) -> dict[str, Any]:
    text = text.strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, flags=re.S)
    if fenced:
        text = fenced.group(1)
    elif not text.startswith("{") and "{" in text:
        text = text[text.index("{") : text.rindex("}") + 1]
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError("LLM did not return a JSON object")
    return parsed


async def _host_json(system: str, user: str, temperature: float) -> dict[str, Any]:
    result = await _HOST_SESSION.create_message(
        [types.SamplingMessage(role="user", content=types.TextContent(type="text", text=user))],
        system_prompt=system + "\nReply with the JSON object only, no prose or code fences.",
        max_tokens=4000,
        temperature=temperature,
    )
    content = result.content
    blocks = content if isinstance(content, list) else [content]
    text = "".join(getattr(b, "text", "") or "" for b in blocks)
    return _parse_json_text(text)


def llm_provider() -> str | None:
    if host_model_available():
        return "host"
    if os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"):
        return "gemini"
    if os.getenv("OPENAI_API_KEY"):
        return "openai"
    return None


def llm_model() -> str | None:
    provider = llm_provider()
    if provider is None:
        return None
    if provider == "host":
        return "client model (via MCP sampling)"
    return os.getenv("GLOBALWITS_LLM_MODEL") or ("gemini-2.5-flash" if provider == "gemini" else "gpt-4o-mini")


async def llm_json(system: str, user: str, temperature: float = 0.0, timeout_s: float = 60.0) -> dict[str, Any]:
    """Send one prompt and return the parsed JSON object. Raises on any failure."""
    provider = llm_provider()
    model = llm_model()
    if provider == "host":
        try:
            return await _host_json(system, user, temperature)
        except Exception:
            # The client advertised sampling but refused or failed: try an API key, if any, before giving up
            if not (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or os.getenv("OPENAI_API_KEY")):
                raise
            provider = "gemini" if (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")) else "openai"
            model = os.getenv("GLOBALWITS_LLM_MODEL") or ("gemini-2.5-flash" if provider == "gemini" else "gpt-4o-mini")
    if provider == "gemini":
        key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        payload = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": temperature},
        }
        async with httpx.AsyncClient(timeout=timeout_s) as client:
            # Key in a header rather than the URL, so it never lands in proxy or error logs
            resp = await client.post(url, json=payload, headers={"x-goog-api-key": key or ""})
            resp.raise_for_status()
            text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
    elif provider == "openai":
        payload = {
            "model": model,
            "temperature": temperature,
            "response_format": {"type": "json_object"},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
        async with httpx.AsyncClient(timeout=timeout_s) as client:
            resp = await client.post(
                "https://api.openai.com/v1/chat/completions",
                json=payload,
                headers={"Authorization": f"Bearer {os.getenv('OPENAI_API_KEY')}"},
            )
            resp.raise_for_status()
            text = resp.json()["choices"][0]["message"]["content"]
    else:
        raise RuntimeError("No LLM API key configured (set GEMINI_API_KEY or OPENAI_API_KEY in .env).")

    return _parse_json_text(text)
