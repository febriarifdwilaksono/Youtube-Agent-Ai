"""Brand DNA: build a channel's style profile from its real YouTube videos.

Reads the connected channel's description, keywords and recent video titles/
descriptions (YouTube Data API, ~3 quota units), then asks the LLM to summarise
them into the Brand DNA fields used by the script writer.
"""
from __future__ import annotations

from googleapiclient.discovery import build

from ..routers.llm import complete_json
from .content import BRAND_FIELDS, HONESTY_RULE


DOC_TYPES = ["txt", "md", "pdf", "docx", "csv", "json"]


def extract_text(filename: str, data: bytes, limit: int = 20000) -> str:
    """Plain text from an uploaded brand document (brand book, style guide, notes)."""
    import io

    name = filename.lower()
    if name.endswith(".pdf"):
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        text = "\n".join((page.extract_text() or "") for page in reader.pages[:40])
    elif name.endswith(".docx"):
        from docx import Document

        doc = Document(io.BytesIO(data))
        parts = [para.text for para in doc.paragraphs]
        for table in doc.tables:
            for row in table.rows:
                parts.append(" | ".join(cell.text for cell in row.cells))
        text = "\n".join(parts)
    else:
        text = data.decode("utf-8", errors="ignore")
    text = text.strip()
    return text[:limit]


def fetch_channel_profile(creds, max_videos: int = 30) -> dict:
    yt = build("youtube", "v3", credentials=creds, cache_discovery=False)
    ch = yt.channels().list(part="snippet,brandingSettings,contentDetails,statistics", mine=True).execute()
    items = ch.get("items", [])
    if not items:
        raise RuntimeError("No channel found on this Google account.")
    c = items[0]
    uploads = c["contentDetails"]["relatedPlaylists"]["uploads"]
    videos = []
    try:
        pl = yt.playlistItems().list(part="snippet", playlistId=uploads, maxResults=min(max_videos, 50)).execute()
        for it in pl.get("items", []):
            sn = it["snippet"]
            videos.append({"title": sn.get("title", ""), "description": (sn.get("description") or "")[:300]})
    except Exception:  # brand-new channel: uploads playlist may not exist yet
        pass
    return {
        "title": c["snippet"].get("title", ""),
        "description": c["snippet"].get("description", ""),
        "keywords": c.get("brandingSettings", {}).get("channel", {}).get("keywords", ""),
        "subscribers": c.get("statistics", {}).get("subscriberCount", ""),
        "videos": videos,
    }


async def build_brand_dna(provider: str, key: str, model: str, niche: str, language: str,
                          profile: dict | None = None, extra_notes: str = "",
                          documents: str = "", current: dict | None = None) -> dict:
    """Return a dict with the BRAND_FIELDS keys. Works with a channel profile, with
    pasted notes/reference titles, or with just the niche for a brand-new channel."""
    parts = [f"Seed niche: {niche}", f"Video language: {language}"]
    if profile:
        parts.append(f"Channel name: {profile.get('title')}")
        if profile.get("description"):
            parts.append(f"Channel description: {profile['description'][:1500]}")
        if profile.get("keywords"):
            parts.append(f"Channel keywords: {profile['keywords'][:500]}")
        if profile.get("videos"):
            parts.append("Recent videos (title — description start):\n" + "\n".join(
                f"- {v['title']} — {v['description'][:120]}" for v in profile["videos"][:30]))
        else:
            parts.append("The channel has no videos yet: design a strong, distinctive brand for the niche.")
    if extra_notes.strip():
        parts.append(f"Owner's notes / reference material:\n{extra_notes.strip()[:3000]}")
    if documents.strip():
        parts.append("Uploaded brand documents (brand book / style guide / notes). Screen them: keep only what "
                     "is useful for writing videos and ignore unrelated parts (legal text, contact details, "
                     "pricing):\n" + documents.strip()[:15000])
    if current and any(str(v).strip() for v in current.values()):
        parts.append("CURRENT Brand DNA (keep what is still right; update or extend it with the new material):\n"
                     + "\n".join(f"- {k}: {v}" for k, v in current.items() if str(v).strip()))
    fields = "\n".join(f'  "{k}": "<{label}>"' for k, label in BRAND_FIELDS.items())
    user = ("\n\n".join(parts) + "\n\nWrite this channel's Brand DNA. Be concrete and specific (no generic marketing "
            "speak). Write values in the video language, except hashtags. reference_titles: list 5-8 example "
            "titles in the channel's style, one per line (reuse the best real titles if there are any). "
            "hashtags: 2-4 hashtags.\nReturn JSON with exactly these keys:\n{\n" + fields + "\n}")
    data = await complete_json(provider, key, model,
                               "You are a YouTube brand strategist who analyses channels and writes concise "
                               "brand guidelines for scriptwriters. The channel publishes AI-written content, so the "
                               "guidelines must never ask for invented stories to be presented as real (no 'true "
                               "story' / 'kisah nyata' positioning or hashtags, no real names, places or dates for "
                               "invented events)." + HONESTY_RULE, user, temperature=0.5)
    out = {}
    for k in BRAND_FIELDS:
        v = data.get(k, "")
        out[k] = "\n".join(map(str, v)) if isinstance(v, list) else str(v or "").strip()
    return out
