"""Voice router: Edge-TTS (free), ElevenLabs, OpenAI TTS. Each writes an MP3 file."""
from __future__ import annotations

from pathlib import Path

import httpx

VOICE_PROVIDERS: dict[str, dict] = {
    "edge": {
        "label": "Edge-TTS (free Microsoft voices)",
        "needs_key": False,
        "voices": [
            "en-US-GuyNeural", "en-US-AriaNeural", "en-US-ChristopherNeural", "en-US-JennyNeural",
            "en-GB-RyanNeural", "en-GB-SoniaNeural", "id-ID-ArdiNeural", "id-ID-GadisNeural",
            "es-ES-AlvaroNeural", "pt-BR-AntonioNeural", "de-DE-ConradNeural", "fr-FR-HenriNeural",
        ],
    },
    "elevenlabs": {
        "label": "ElevenLabs",
        "needs_key": True,
        # Voice IDs from the ElevenLabs voice library; paste any other voice ID in the UI.
        "voices": ["pNInz6obpgDQGcFmaJgB", "21m00Tcm4TlvDq8ikWAM", "ErXwobaYiN019PkySvjV"],
    },
    "openai": {
        "label": "OpenAI TTS",
        "needs_key": True,
        "voices": ["alloy", "onyx", "nova", "echo", "fable", "shimmer", "ash", "coral", "sage"],
    },
}


class VoiceError(RuntimeError):
    pass


async def synthesize(provider: str, api_key: str, voice: str, text: str, out_path: Path) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if provider == "edge":
        import edge_tts

        await edge_tts.Communicate(text, voice or "en-US-GuyNeural").save(str(out_path))
    elif provider == "elevenlabs":
        if not api_key:
            raise VoiceError("ElevenLabs API key missing.")
        async with httpx.AsyncClient(timeout=120) as c:
            r = await c.post(
                f"https://api.elevenlabs.io/v1/text-to-speech/{voice}",
                params={"output_format": "mp3_44100_128"},
                headers={"xi-api-key": api_key},
                json={"text": text, "model_id": "eleven_multilingual_v2"},
            )
        if r.status_code >= 400:
            raise VoiceError(f"ElevenLabs {r.status_code}: {r.text[:300]}")
        out_path.write_bytes(r.content)
    elif provider == "openai":
        if not api_key:
            raise VoiceError("OpenAI API key missing.")
        async with httpx.AsyncClient(timeout=120) as c:
            r = await c.post(
                "https://api.openai.com/v1/audio/speech",
                headers={"Authorization": f"Bearer {api_key}"},
                json={"model": "gpt-4o-mini-tts", "voice": voice or "alloy", "input": text, "response_format": "mp3"},
            )
        if r.status_code >= 400:
            raise VoiceError(f"OpenAI TTS {r.status_code}: {r.text[:300]}")
        out_path.write_bytes(r.content)
    else:
        raise VoiceError(f"Unknown voice provider '{provider}'")

    if not out_path.exists() or out_path.stat().st_size < 1000:
        raise VoiceError(f"{provider} produced an empty audio file")
    return out_path
