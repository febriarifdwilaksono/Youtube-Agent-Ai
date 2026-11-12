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
        # Premade voices from the ElevenLabs Voice Library. Any other voice ID can be pasted in the UI.
        "voices": {
            "ErXwobaYiN019PkySvjV": "Antoni — warm male storyteller",
            "TxGEqnHWrfWFTfGW9XjX": "Josh — young male, casual",
            "IKne3meq5aSn9XLyUdCD": "Charlie — casual Aussie, playful (funny)",
            "yoZ06aMxZJJ28mfd3POQ": "Sam — raspy young male (funny)",
            "TX3LPaxmHKxFdv7VOQHJ": "Liam — young American, energetic",
            "pNInz6obpgDQGcFmaJgB": "Adam — deep male narrator",
            "JBFqnCBsd6RMkjVDRZzb": "George — warm British male",
            "onwK4e9ZLuTAKqWW03F9": "Daniel — deep British, news style",
            "N2lVS1w4EtoT3dr4eOWO": "Callum — intense, gravelly",
            "VR6AewLTigWG4xSOukaG": "Arnold — crisp, punchy",
            "MF3mGyEYCl7XYWbV9V6O": "Elli — young female, emotional (funny)",
            "AZnzlk1XvdvUeBnXmlld": "Domi — strong, confident female",
            "21m00Tcm4TlvDq8ikWAM": "Rachel — calm female narrator",
            "EXAVITQu4vr4xnSDxMaL": "Bella — soft female, intimate",
            "XrExE9yKIg1WjnnlVkGX": "Matilda — warm, friendly female",
            "XB0fDUnXU5powFXDhCwa": "Charlotte — smooth female",
        },
    },
    "openai": {
        "label": "OpenAI TTS (natural, follows acting instructions)",
        "needs_key": True,
        "voices": {
            "ash": "Ash — natural, relaxed male (great for pranks)",
            "ballad": "Ballad — expressive storyteller",
            "verse": "Verse — dramatic, playful (funny)",
            "echo": "Echo — friendly young male",
            "fable": "Fable — animated, British-leaning (funny)",
            "onyx": "Onyx — deep male",
            "alloy": "Alloy — neutral, clear",
            "coral": "Coral — warm female",
            "nova": "Nova — bright, upbeat female",
            "shimmer": "Shimmer — soft, airy female",
            "sage": "Sage — calm, wise",
            "marin": "Marin — newest, very natural female",
            "cedar": "Cedar — newest, very natural male",
        },
    },
    "edge": {
        "label": "Edge-TTS (free Microsoft voices)",
        "needs_key": False,
        "voices": {
            "en-US-AndrewMultilingualNeural": "Andrew — warm, authentic male",
            "en-US-BrianMultilingualNeural": "Brian — casual, approachable male",
            "en-US-RogerNeural": "Roger — lively male (funny)",
            "en-US-GuyNeural": "Guy — passionate, hype male",
            "en-US-ChristopherNeural": "Christopher — serious, authority (great for deadpan)",
            "en-US-EricNeural": "Eric — rational male",
            "en-US-SteffanNeural": "Steffan — calm male",
            "en-US-AvaMultilingualNeural": "Ava — expressive, friendly female",
            "en-US-EmmaMultilingualNeural": "Emma — cheerful, conversational female",
            "en-US-AnaNeural": "Ana — cute kid voice (funny)",
            "en-US-JennyNeural": "Jenny — friendly female",
            "en-US-MichelleNeural": "Michelle — pleasant female",
            "en-US-AriaNeural": "Aria — confident female",
            "en-GB-RyanNeural": "Ryan — British male",
            "en-GB-ThomasNeural": "Thomas — British male",
            "en-GB-MaisieNeural": "Maisie — young British female",
            "en-GB-LibbyNeural": "Libby — British female",
            "en-AU-WilliamMultilingualNeural": "William — Australian male",
            "en-AU-NatashaNeural": "Natasha — Australian female",
            "en-IE-ConnorNeural": "Connor — Irish male",
            "en-CA-LiamNeural": "Liam — Canadian male",
            "en-NZ-MitchellNeural": "Mitchell — New Zealand male",
            "id-ID-ArdiNeural": "Ardi — Indonesian male",
            "id-ID-GadisNeural": "Gadis — Indonesian female",
            "es-ES-AlvaroNeural": "Alvaro — Spanish male",
            "pt-BR-AntonioNeural": "Antonio — Portuguese male",
            "de-DE-ConradNeural": "Conrad — German male",
        },
    },
}

# Delivery presets. "direction" is acting direction for OpenAI, "eleven" are ElevenLabs voice
# settings (lower stability + higher style = more animated), "edge" is speed/pitch for Edge-TTS.
VOICE_STYLES: dict[str, dict] = {
    "natural": {"label": "Natural conversation",
                "direction": "Speak like a real person talking to a friend: relaxed, natural rhythm, small pauses.",
                "eleven": (0.4, 0.35), "edge": ("-4%", "+0Hz")},
    "funny_prank": {"label": "😂 Funny prank host",
                    "direction": "You are a cheeky prank-show host. Playful smirk in the voice, comedic timing, "
                                 "exaggerated reactions on the funny beats, quick and punchy, a tiny laugh when it's "
                                 "genuinely funny. Never sound like a narrator or a robot.",
                    "eleven": (0.25, 0.65), "edge": ("+6%", "+2Hz")},
    "hype": {"label": "🔥 Hype YouTuber",
             "direction": "High-energy YouTuber hyping the audience: fast, excited, big emphasis on key words.",
             "eleven": (0.25, 0.7), "edge": ("+10%", "+3Hz")},
    "deadpan": {"label": "😐 Deadpan / sarcastic",
                "direction": "Dry, deadpan, sarcastic delivery. Flat on purpose, slow pauses before the punchline.",
                "eleven": (0.6, 0.15), "edge": ("-6%", "-2Hz")},
    "storyteller": {"label": "📖 Warm storyteller",
                    "direction": "Warm storyteller pulling the listener in: varied pace, suspense pauses, real emotion.",
                    "eleven": (0.4, 0.4), "edge": ("-6%", "+0Hz")},
    "documentary": {"label": "🎬 Documentary narrator",
                    "direction": "Calm, confident documentary narrator. Clear, measured, authoritative.",
                    "eleven": (0.55, 0.15), "edge": ("-4%", "-1Hz")},
    "whisper": {"label": "🤫 Suspense whisper",
                "direction": "Low, close, almost whispering suspense voice, slow with tense pauses.",
                "eleven": (0.5, 0.3), "edge": ("-10%", "-2Hz")},
}


# Best default per provider when a language is known.
DEFAULT_VOICE = {
    "elevenlabs": "ErXwobaYiN019PkySvjV",
    "openai": "ash",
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
                     style: str = "", language: str = "", preset: str = "natural") -> Path:
    """style: tone of voice from the Brand DNA; preset: a VOICE_STYLES key (e.g. 'funny_prank')."""
    vs = VOICE_STYLES.get(preset) or VOICE_STYLES["natural"]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    text = _speakable(text)
    voice = voice or default_voice(provider, language)
    if provider == "edge":
        import edge_tts

        # A touch slower than default sounds more like a person telling a story. Some (multilingual)
        # voices occasionally reject prosody settings with "No audio was received" — fall back to plain.
        last: Exception | None = None
        rate, pitch = vs["edge"]
        for kwargs in ({"rate": rate, "pitch": pitch}, {"rate": rate}, {}, {}):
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
                    "voice_settings": {"stability": vs["eleven"][0], "similarity_boost": 0.8,
                                       "style": vs["eleven"][1], "use_speaker_boost": True},
                },
            )
        if r.status_code >= 400:
            raise VoiceError(f"ElevenLabs {r.status_code}: {r.text[:300]}")
        out_path.write_bytes(r.content)
    elif provider == "openai":
        if not api_key:
            raise VoiceError("OpenAI API key missing.")
        direction = (vs["direction"] + " Sound like a real human, never like an announcer or a robot. "
                     "Small pauses at commas and '...'." + (f" Language: {language}." if language else ""))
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
