"""LLM router: Anthropic Claude, OpenAI, Groq (Llama). All return parsed JSON."""
from __future__ import annotations

import json
import re

import httpx

# label shown in UI, default model. Model names are editable per project, so when a
# vendor retires a model the buyer just types the new name — no code change needed.
LLM_PROVIDERS: dict[str, dict] = {
    "anthropic": {"label": "Anthropic Claude (Haiku)", "default_model": "claude-haiku-5-5"},
    "openai": {"label": "OpenAI (GPT-4o-mini)", "default_model": "gpt-4o-mini"},
    "groq": {"label": "Groq (Llama 3.3 70B)", "default_model": "llama-3.3-70b-versatile"},
}

TIMEOUT = httpx.Timeout(120.0, connect=15.0)


class LLMError(RuntimeError):
    pass


def _extract_json(text: str) -> dict:
    """Models sometimes wrap JSON in prose or ```json fences; recover the object."""
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    if fence:
        text = fence.group(1)
    else:
        start, end = text.find("{"), text.rfind("}")
        if start != -1 and end != -1:
            text = text[start : end + 1]
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise LLMError(f"Model did not return valid JSON: {exc}; got: {text[:300]}") from exc


async def _anthropic(key: str, model: str, system: str, user: str, temperature: float) -> str:
    async with httpx.AsyncClient(timeout=TIMEOUT) as c:
        r = await c.post(
            "https://api.anthropic.com/v1/messages",
            headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
            json={
                "model": model,
                "max_tokens": 4096,
                "temperature": temperature,
                "system": system,
                "messages": [{"role": "user", "content": user}],
            },
        )
    if r.status_code >= 400:
        raise LLMError(f"Anthropic {r.status_code}: {r.text[:500]}")
    return "".join(b.get("text", "") for b in r.json().get("content", []) if b.get("type") == "text")


async def _openai_compatible(base: str, key: str, model: str, system: str, user: str, temperature: float) -> str:
    async with httpx.AsyncClient(timeout=TIMEOUT) as c:
        r = await c.post(
            f"{base}/chat/completions",
            headers={"Authorization": f"Bearer {key}"},
            json={
                "model": model,
                "temperature": temperature,
                "response_format": {"type": "json_object"},
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            },
        )
    if r.status_code >= 400:
        raise LLMError(f"{base} {r.status_code}: {r.text[:500]}")
    return r.json()["choices"][0]["message"]["content"]


async def complete_json(
    provider: str, api_key: str, model: str, system: str, user: str, temperature: float = 0.9
) -> dict:
    if not api_key:
        raise LLMError(f"No LLM API key set for provider '{provider}'.")
    model = model or LLM_PROVIDERS[provider]["default_model"]
    system = system + "\nRespond with a single valid JSON object only. No markdown, no commentary."
    if provider == "anthropic":
        text = await _anthropic(api_key, model, system, user, temperature)
    elif provider == "openai":
        text = await _openai_compatible("https://api.openai.com/v1", api_key, model, system, user, temperature)
    elif provider == "groq":
        text = await _openai_compatible("https://api.groq.com/openai/v1", api_key, model, system, user, temperature)
    else:
        raise LLMError(f"Unknown LLM provider '{provider}'")
    return _extract_json(text)
