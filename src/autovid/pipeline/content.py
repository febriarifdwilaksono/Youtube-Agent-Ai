"""Self-prompting topic engine + script/SEO writer."""
from __future__ import annotations

import difflib
import re

from ..routers.llm import complete_json

TOPIC_SYSTEM = (
    "You are the head of content for a faceless YouTube channel. You invent fresh, specific, "
    "highly clickable video topics that stay inside the channel's niche and never repeat past ones."
)

HONESTY_RULE = (
    " Never present invented events as real: do not call a story 'true', 'kisah nyata' or 'based on real events', do not invent evidence (CCTV, recordings, documents) and do not set invented events at real, named schools, companies, places or people, or on specific real dates. Use fictional or generic names and settings. Factual claims must be well-known and accurate."
)

SCRIPT_SYSTEM = (
    "You are an expert short-form video scriptwriter and YouTube SEO specialist. You write gripping "
    "narration with a strong hook in the first sentence, simple spoken language, and a satisfying ending. "
    "You also write visual prompts for an AI text-to-video model: concrete, cinematic, one shot each, "
    "no text/letters/logos in frame, no real people's names."
)

# Fabricated "true stories" about real places/people are misleading and can break YouTube policy.
TOPIC_SYSTEM += HONESTY_RULE
SCRIPT_SYSTEM += HONESTY_RULE


def _norm(t: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", "", t.lower()).strip()


def is_duplicate(title: str, past: list[str], threshold: float = 0.78) -> bool:
    n = _norm(title)
    return any(difflib.SequenceMatcher(None, n, _norm(p)).ratio() >= threshold for p in past)


async def generate_topic(provider: str, key: str, model: str, niche: str, language: str, past: list[str]) -> dict:
    recent = past[-150:]  # keep the prompt small; dedup check below uses the full history
    banned: list[str] = []
    for _ in range(4):
        user = (
            f"Channel niche (seed): {niche}\nLanguage of the video: {language}\n\n"
            f"Topics ALREADY published (never repeat or closely paraphrase these):\n"
            + ("\n".join(f"- {t}" for t in recent + banned) or "- (none yet)")
            + "\n\nInvent ONE new sub-topic that is specific (names a concrete situation, story, fact, "
            "or idea — not a generic theme). Return JSON: "
            '{"title": "<working title, max 80 chars>", "angle": "<2 sentences: what the video covers and the hook>"}'
        )
        data = await complete_json(provider, key, model, TOPIC_SYSTEM, user, temperature=1.0)
        title = str(data.get("title", "")).strip()
        if title and not is_duplicate(title, past + banned):
            return {"title": title[:300], "angle": str(data.get("angle", "")).strip()}
        banned.append(title)
    raise RuntimeError("Could not find a non-duplicate topic after 4 tries")


async def generate_script(
    provider: str, key: str, model: str, niche: str, language: str,
    topic: dict, scenes: int, target_seconds: int, aspect: str,
) -> dict:
    words = int(target_seconds * 2.5)
    fmt = "vertical 9:16 YouTube Short" if aspect == "9:16" else "horizontal 16:9 YouTube video"
    user = f"""Write a {fmt} in {language}.
Niche: {niche}
Topic: {topic['title']}
Angle: {topic.get('angle', '')}

Rules:
- Exactly {scenes} scenes. Total narration about {words} words (~{target_seconds} seconds spoken).
- Scene 1 narration is the hook. The last scene ends with a short call to subscribe.
- narration: what the voice says in that scene (in {language}).
- visual_prompt: in ENGLISH, one cinematic shot for a text-to-video model (subject, setting, lighting, camera move).
- keywords: in ENGLISH, 2-3 concrete nouns to search stock footage for that scene (things a camera can film, e.g. "abandoned hallway", "candle flame"). No abstract words.
- mood: in ENGLISH, 1-2 words for the visual look that fits the WHOLE video and its niche (e.g. "dark night" for horror, "city office" for business).
- seo.title: max 90 chars, curiosity-driven, in {language}, no clickbait lies.
- seo.description: 2 short paragraphs + 3 hashtags, in {language}.
- seo.tags: 10-15 tags.

Return JSON:
{{"mood": "...", "scenes": [{{"narration": "...", "visual_prompt": "...", "keywords": "..."}}],
  "seo": {{"title": "...", "description": "...", "tags": ["..."]}}}}"""
    data = await complete_json(provider, key, model, SCRIPT_SYSTEM, user, temperature=0.8)
    sc = [s for s in data.get("scenes", []) if str(s.get("narration", "")).strip()]
    if len(sc) < 2:
        raise RuntimeError("Script has fewer than 2 usable scenes")
    seo = data.get("seo", {})
    return {
        "scenes": [
            {"narration": s["narration"].strip(),
             "visual_prompt": str(s.get("visual_prompt") or s["narration"]).strip(),
             "keywords": str(s.get("keywords") or "").strip()}
            for s in sc
        ],
        "mood": str(data.get("mood") or "").strip()[:40],
        "seo": clean_seo(seo, topic["title"], aspect),
    }


def clean_seo(seo: dict, fallback_title: str, aspect: str) -> dict:
    """Enforce YouTube limits: title<=100, desc<=5000, tags<=500 chars total, no angle brackets."""
    strip = lambda s: re.sub(r"[<>]", "", str(s or "")).strip()
    title = strip(seo.get("title")) or fallback_title
    desc = strip(seo.get("description"))
    if aspect == "9:16" and "#shorts" not in (title + desc).lower():
        desc = (desc + "\n\n#Shorts").strip()
    title = title[:100]
    tags, total = [], 0
    for t in seo.get("tags", []) or []:
        t = strip(t).replace(",", " ")[:60]
        if t and total + len(t) + 1 <= 480:
            tags.append(t)
            total += len(t) + 1
    return {"title": title, "description": desc[:4900], "tags": tags}
