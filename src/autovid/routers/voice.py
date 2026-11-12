"""Voice router: Edge-TTS (free), ElevenLabs, OpenAI TTS. Each writes an MP3 file.

Human-sounding delivery:
- ElevenLabs (most human): expressive voice settings + multilingual v2 model.
- OpenAI gpt-4o-mini-tts: gets acting instructions (tone from the Brand DNA).
- Edge-TTS (free): slightly slower rate and natural pauses at punctuation.
"""
from __future__ import annotations

import re
from pathlib import Path

import httpx

VOICE_PROVIDERS: dict[str, dict] = {
    "elevenlabs": {
        "label": "ElevenLabs (most human — recommended)",
        "needs_key": True,
        # Voice IDs from the ElevenLabs Voice Library. Any other voice ID can be pasted in the UI.
        "voices": {
            "pNInz6obpgDQGcFmaJgB": "Adam — deep male narrator",
            "ErXwobaYiN019PkySvjV": "Antoni — warm male storyteller",
            "TxGEqnHWrfWFTfGW9XjX": "Josh — young male, casual",
            "21m00Tcm4TlvDq8ikWAM": "Rachel — calm female narrator",
            "EXAVITQu4vr4xnSDxMaL": "Bella — soft female, intimate",
        },
    },
    "openai": {
        "label": "OpenAI TTS (natural, follows acting instructions)",
        "needs_key": True,
        "voices": {
            "ash": "Ash — natural male", "ballad": "Ballad — expressive storyteller", "coral": "Coral — warm female",
            "sage": "Sage — calm", "verse": "Verse — dramatic", "onyx": "Onyx — deep male", "nova": "Nova — bright female",
        },
    },
    "edge": {
        "label": "Edge-TTS (free Microsoft voices)",
        "needs_key": False,
        "voices": {
            "id-ID-ArdiNeural": "Ardi — Indonesian male",
            "id-ID-GadisNeural": "Gadis — Indonesian female",
            "en-US-AndrewMultilingualNeural": "Andrew — natural male (multilingual)",
            "en-US-AvaMultilingualNeural": "Ava — natural female (multilingual)",
            "en-US-BrianMultilingualNeural": "Brian — casual male (multilingual)",
            "en-US-EmmaMultilingualNeural": "Emma — friendly female (multilingual)",
            "en-US-GuyNeural": "Guy — US male", "en-US-JennyNeural": "Jenny — US female",
            "en-GB-RyanNeural": "Ryan — UK male", "es-ES-AlvaroNeural": "Alvaro — Spanish male",
            "pt-BR-AntonioNeural": "Antonio — Portuguese male", "de-DE-ConradNeural": "Conrad — German male",
        },
    },
}

# Best default per provider when a language is known.
DEFAULT_VOICE = {
    "elevenlabs": "ErXwobaYiN019PkySvjV",
    "openai": "ballad",
    "edge": {"indonesian": "id-ID-ArdiNeural", "bahasa indonesia": "id-ID-ArdiNeural"},
}


def default_voice(provider: str, language: str = "") -> str:
    d = DEFAULT_VOICE.get(provider)
    if isinstance(d, dict):
        return d.get(language.strip().lower(), "en-US-AndrewMultilingualNeural")
    return d or next(iter(VOICE_PROVIDERS[provider]["voices"]))


class VoiceError(RuntimeError):
    pass


def _speakable(text: str) -> str:
    """Small clean-ups that make TTS sound less robotic: no emojis/hashtags, real pauses for '...'."""
    text = re.sub(r"[#*_~`]|[\U0001F300-\U0001FAFF☀-➿]", "", text)
    text = re.sub(r"\s*(\.\.\.|…)\s*", "... ", text)
    return re.sub(r"\s+", " ", text).strip()


async def synthesize(provider: str, api_key: str, voice: str, text: str, out_path: Path,
                     style: str = "", language: str = "") -> Path:
    """style: tone of voice (from the Brand DNA) used as acting direction where supported."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    text = _speakable(text)
    voice = voice or default_voice(provider, language)
    if provider == "edge":
        import edge_tts

        # A touch slower than default sounds more like a person telling a story. Some (multilingual)
        # voices occasionally reject prosody settings with "No audio was received" — fall back to plain.
        last: Exception | None = None
        for kwargs in ({"rate": "-6%"}, {}, {}):
            try:
                await edge_tts.Communicate(text, voice, **kwargs).save(str(out_path))
                last = None
                break
            except Exception as exc:  # noqa: BLE001
                last = exc
        if last:
            raise VoiceError(f"Edge-TTS: {last}")
    elif provider == "elevenlabs":
        if not api_key:
            raise VoiceError("ElevenLabs API key missing.")
        async with httpx.AsyncClient(timeout=180) as c:
            r = await c.post(
                f"https://api.elevenlabs.io/v1/text-to-speech/{voice}",
                params={"output_format": "mp3_44100_128"},
                headers={"xi-api-key": api_key},
                json={
                    "text": text,
                    "model_id": "eleven_multilingual_v2",
                    # Lower stability + some style = more emotion and natural variation.
                    "voice_settings": {"stability": 0.38, "similarity_boost": 0.8, "style": 0.35,
                                       "use_speaker_boost": True},
                },
            )
        if r.status_code >= 400:
            raise VoiceError(f"ElevenLabs {r.status_code}: {r.text[:300]}")
        out_path.write_bytes(r.content)
    elif provider == "openai":
        if not api_key:
            raise VoiceError("OpenAI API key missing.")
        direction = ("Speak like a real human storyteller talking to a friend, not like an announcer or a robot. "
                     "Natural rhythm, small pauses at commas and '...', real emotion, conversational"
                     + (f" {language}" if language else "") + ".")
        if style:
            direction += f" Tone: {style[:300]}"
        async with httpx.AsyncClient(timeout=180) as c:
            r = await c.post(
                "https://api.openai.com/v1/audio/speech",
                headers={"Authorization": f"Bearer {api_key}"},
                json={"model": "gpt-4o-mini-tts", "voice": voice, "input": text, "instructions": direction,
                      "response_format": "mp3"},
            )
        if r.status_code >= 400:
            raise VoiceError(f"OpenAI TTS {r.status_code}: {r.text[:300]}")
        out_path.write_bytes(r.content)
    else:
        raise VoiceError(f"Unknown voice provider '{provider}'")

    if not out_path.exists() or out_path.stat().st_size < 1000:
        raise VoiceError(f"{provider} produced an empty audio file")
    return out_path


def voice_label(e: dict) -> str:
    meta = VOICE_PROVIDERS.get(e.get("provider"), {})
    name = meta.get("voices", {}).get(e.get("voice", ""), e.get("voice", ""))
    return f"{meta.get('label', e.get('provider')).split(' (')[0]} · {name}"
