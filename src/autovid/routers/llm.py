"""LLM router: Anthropic Claude, OpenAI, Groq (Llama). All return parsed JSON."""
from __future__ import annotations

import json
import re

import httpx

# label shown in UI, default model. Model names are editable per project, so when a
# vendor retires a model the buyer just types the new name — no code change needed.
LLM_PROVIDERS: dict[str, dict] = {
    "anthropic": {
        "label": "Anthropic Claude", "default_model": "claude-haiku-5-5",
        "models": {
            "claude-haiku-5-5": "Claude Haiku 5.5 — fastest, cheapest (recommended for daily videos)",
            "claude-sonnet-5-5": "Claude Sonnet 5.5 — better writing, balanced cost",
            "claude-opus-5-5": "Claude Opus 5.5 — most capable, highest cost",
            "claude-fable-5-2": "Claude Fable 5.2 — creative storytelling",
        },
    },
    "openai": {
        "label": "OpenAI GPT", "default_model": "gpt-4o-mini",
        "models": {
            "gpt-4o-mini": "GPT-4o mini — cheapest, fast",
            "gpt-4.1-mini": "GPT-4.1 mini — cheap, follows instructions well",
            "gpt-5.4-nano": "GPT-5.4 nano — very cheap reasoning",
            "gpt-5.4-mini": "GPT-5.4 mini — good quality, low cost",
            "gpt-5.5": "GPT-5.5 — strong writing",
            "gpt-4o": "GPT-4o — balanced",
            "gpt-4.1": "GPT-4.1 — balanced",
            "gpt-6-luna": "GPT-6 Luna — newest generation",
            "gpt-6.1-sol": "GPT-6.1 Sol — newest generation, top quality",
        },
    },
    "groq": {
        "label": "Groq (free tier)", "default_model": "openai/gpt-oss-120b",
        "models": {
            "openai/gpt-oss-120b": "GPT-OSS 120B — best free option",
            "openai/gpt-oss-20b": "GPT-OSS 20B — faster, lighter",
            "qwen/qwen3.8-27b": "Qwen 3.8 27B",
        },
    },
}


def _is_reasoning_openai(model: str) -> bool:
    """Newer OpenAI reasoning models reject custom temperature and use max_completion_tokens."""
    m = model.lower()
    return m.startswith(("gpt-5", "gpt-6", "o1", "o3", "o4")) and "chat" not in m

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
    body = {
        "model": model,
        "temperature": temperature,
        "max_tokens": 8000,  # long-video scripts need room; reasoning models also spend tokens thinking
        "response_format": {"type": "json_object"},
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
    }
    if "api.openai.com" in base and _is_reasoning_openai(model):
        body.pop("temperature")
        body["max_completion_tokens"] = body.pop("max_tokens") + 8000
        body["reasoning_effort"] = "low"
    if "gpt-oss" in model:
        body["reasoning_effort"] = "low"  # keep tokens for the answer, not the reasoning
    async with httpx.AsyncClient(timeout=TIMEOUT) as c:
        r = await c.post(f"{base}/chat/completions", headers={"Authorization": f"Bearer {key}"}, json=body)
        if r.status_code == 400 and "json_validate_failed" in r.text:
            # Strict JSON mode rejected the output; retry in plain mode and extract the JSON ourselves.
            body.pop("response_format")
            r = await c.post(f"{base}/chat/completions", headers={"Authorization": f"Bearer {key}"}, json=body)
    if r.status_code >= 400:
        raise LLMError(f"{base} {r.status_code}: {r.text[:500]}")
    return r.json()["choices"][0]["message"]["content"] or ""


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


class LLMChain:
    """Calls the primary LLM and falls back to backup APIs on any failure (quota used up,
    invalid key, outage, bad JSON). Once a backup works it stays first for this chain,
    so one video is written by one model as far as possible."""

    def __init__(self, entries: list[dict], log=print):
        self.entries = [e for e in entries if e.get("provider") and e.get("key")]
        self.log = log
        self.start = 0

    @staticmethod
    def label(e: dict) -> str:
        return f"{LLM_PROVIDERS.get(e['provider'], {}).get('label', e['provider'])} …{e['key'][-4:]}"

    async def __call__(self, system: str, user: str, temperature: float = 0.9) -> dict:
        if not self.entries:
            raise LLMError("No LLM API key set. Add one on the Projects page.")
        errors = []
        order = self.entries[self.start:] + self.entries[:self.start]
        for e in order:
            try:
                result = await complete_json(e["provider"], e["key"], e.get("model", ""), system, user, temperature)
                idx = self.entries.index(e)
                if idx != self.start:
                    self.log(f"LLM switched to backup: {self.label(e)}")
                    self.start = idx
                return result
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{self.label(e)}: {str(exc)[:160]}")
                if len(order) > 1:
                    self.log(f"LLM {self.label(e)} failed ({str(exc)[:120]}) — trying next API")
        raise LLMError("All LLM APIs failed — " + " | ".join(errors))
