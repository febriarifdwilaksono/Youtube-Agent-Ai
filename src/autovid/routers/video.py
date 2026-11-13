"""Video router: text-to-video scene generation with async polling.

Every provider implements:   async generate(prompt, out_path, ctx) -> Path
where ctx is a VideoContext (keys, aspect ratio, extra settings, logger).

Long-running render APIs (Kling, Luma, Hailuo, MuseAI) are handled with
submit -> poll every N seconds -> download, with a hard timeout per scene.
"""
from __future__ import annotations

import asyncio
import random
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import httpx

VIDEO_PROVIDERS: dict[str, dict] = {
    "openai_image": {
        "label": "OpenAI Images (AI image per scene, animated)", "needs_key": True,
        "help": "Uses your OpenAI API key. Each scene gets an image drawn exactly from the script, then a slow "
                "camera move turns it into video. Claude writes or plans scenes but cannot draw images or video.",
        "default_model": "gpt-image-1-mini",
        "models": {
            "gpt-image-1-mini": "GPT Image 1 mini — cheapest",
            "gpt-image-1.5": "GPT Image 1.5 — good quality",
            "gpt-image-2": "GPT Image 2 — high quality",
            "gpt-image-2.5-flare": "GPT Image 2.5 Flare — newest, fast",
            "gpt-image-2.5-sunburst": "GPT Image 2.5 Sunburst — newest, detailed",
            "gpt-image-2.6-flare": "GPT Image 2.6 Flare — latest, fast",
            "gpt-image-2.6-sunburst": "GPT Image 2.6 Sunburst — latest, most detailed",
        },
    },
    "openai_sora": {
        "label": "OpenAI Sora (real AI video)", "needs_key": True,
        "help": "Needs Sora access on your OpenAI account (not every account has it). Real moving video per scene.",
        "default_model": "sora-2",
        "models": {"sora-2": "Sora 2 — standard", "sora-2-pro": "Sora 2 Pro — higher quality, pricier"},
    },
    "muapi": {
        "label": "MuApi (many AI video models, one key)", "needs_key": True,
        "help": "API key from muapi.ai/access-keys. Pick the model below; each has its own price per clip.",
        "default_model": "wan2.1-text-to-video",
        "models": {
            "wan2.1-text-to-video": "Wan 2.1 — cheap, good all-rounder",
            "wan2.2-text-to-video": "Wan 2.2 — better motion",
            "wan2.5-text-to-video": "Wan 2.5 — newest Wan",
            "seedance-pro-t2v": "Seedance Pro — cinematic, realistic",
            "seedance-2-text-to-video": "Seedance 2 — newest Seedance",
            "kling-v2.1-master-t2v": "Kling 2.1 Master — top quality, pricey",
            "minimax-hailuo-02-pro-t2v": "Hailuo 02 Pro — realistic people",
            "veo3-text-to-video": "Google Veo 3 — premium, with sound",
            "runway-text-to-video": "Runway — stylish",
            "pixverse-v5-t2v": "PixVerse v5 — fun, social style",
            "vidu-v2.0-t2v": "Vidu 2.0 — fast",
            "hunyuan-text-to-video": "Hunyuan — open model",
            "ovi-text-to-video": "Ovi — video with audio",
        },
    },
    "museai": {
        "label": "Custom video API (advanced — configurable REST adapter)",
        "needs_key": True,
        "help": "For any submit-and-poll video API: set base_url, paths and field names under Advanced provider settings.",
    },
    "kling": {"label": "Kling AI", "needs_key": True, "needs_secret": True,
              "help": "Needs Access Key + Secret Key from the Kling developer console."},
    "luma": {"label": "Luma Dream Machine", "needs_key": True, "help": "API key from lumalabs.ai/api."},
    "hailuo": {"label": "Hailuo (MiniMax)", "needs_key": True, "help": "API key from the MiniMax platform."},
    "pixabay": {"label": "Pixabay stock footage (free)", "needs_key": True,
                "help": "Free API key: log in at pixabay.com, then open pixabay.com/api/docs — your key is shown there."},
    "pexels": {"label": "Pexels stock footage (free, existing keys only)", "needs_key": True,
               "help": "Free API key from pexels.com/api. Real stock clips, no AI rendering cost."},
    "local": {"label": "Local test clips (no API, for testing)", "needs_key": False,
              "help": "Generates simple animated backgrounds with FFmpeg. Use it to test your setup for free."},
}

POLL_SECONDS = 10
SCENE_TIMEOUT_SECONDS = 20 * 60
HTTP_TIMEOUT = httpx.Timeout(60.0, connect=15.0)


class VideoError(RuntimeError):
    pass


@dataclass
class VideoContext:
    api_key: str = ""
    api_secret: str = ""
    aspect: str = "9:16"              # "9:16" or "16:9"
    seconds: int = 5
    settings: dict = field(default_factory=dict)
    log: Callable[[str], None] = print


# ---------------------------------------------------------------- helpers
def _dig(data: Any, path: str) -> Any:
    """Read a dotted path like 'data.task_result.videos.0.url' from nested JSON."""
    for part in path.split("."):
        if data is None:
            return None
        if isinstance(data, list):
            try:
                data = data[int(part)]
            except (ValueError, IndexError):
                return None
        else:
            data = data.get(part)
    return data


async def _download(url: str, out_path: Path, headers: dict | None = None) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    async with httpx.AsyncClient(timeout=httpx.Timeout(300.0), follow_redirects=True) as c:
        async with c.stream("GET", url, headers=headers or {}) as r:
            r.raise_for_status()
            with out_path.open("wb") as f:
                async for chunk in r.aiter_bytes(1 << 16):
                    f.write(chunk)
    if out_path.stat().st_size < 10_000:
        raise VideoError(f"Downloaded clip is too small: {url}")
    return out_path


async def _poll(fetch: Callable[[], Any], is_done: Callable[[Any], str | None], name: str, ctx: VideoContext):
    """Call fetch() until is_done(result) returns 'ok' (then return result) or 'fail'."""
    deadline = time.monotonic() + int(ctx.settings.get("timeout_seconds", SCENE_TIMEOUT_SECONDS))
    while time.monotonic() < deadline:
        result = await fetch()
        state = is_done(result)
        if state == "ok":
            return result
        if state == "fail":
            raise VideoError(f"{name} render failed: {str(result)[:400]}")
        await asyncio.sleep(POLL_SECONDS + random.uniform(0, 2))
    raise VideoError(f"{name} render timed out")


def _check(r: httpx.Response, name: str) -> dict:
    if r.status_code >= 400:
        raise VideoError(f"{name} HTTP {r.status_code}: {r.text[:400]}")
    return r.json()


# ---------------------------------------------------------------- MuseAI (configurable)
async def museai(prompt: str, out: Path, ctx: VideoContext) -> Path:
    """Generic async REST adapter. Defaults follow the common submit/poll pattern;
    every path and JSON field can be remapped in the project's provider settings
    so it matches the vendor's current API without touching code."""
    s = {
        "base_url": "https://api.museai.example/v1",
        "create_path": "/video/generate",
        "status_path": "/video/tasks/{id}",
        "id_field": "id",
        "status_field": "status",
        "url_field": "video_url",
        "success_values": "completed,succeeded,success,done",
        "failure_values": "failed,error,cancelled",
        "auth_header": "Authorization",
        "auth_prefix": "Bearer ",
        **ctx.settings,
    }
    if "example" in s["base_url"]:
        raise VideoError("Custom video API base URL not configured. Open the project → Advanced provider settings.")
    headers = {s["auth_header"]: f"{s['auth_prefix']}{ctx.api_key}"}
    ok = {v.strip().lower() for v in s["success_values"].split(",")}
    bad = {v.strip().lower() for v in s["failure_values"].split(",")}
    async with httpx.AsyncClient(base_url=s["base_url"], timeout=HTTP_TIMEOUT, headers=headers) as c:
        body = {"prompt": prompt, "aspect_ratio": ctx.aspect, "duration": ctx.seconds}
        task_id = _dig(_check(await c.post(s["create_path"], json=body), "MuseAI"), s["id_field"])
        if not task_id:
            raise VideoError("MuseAI: no task id in response — check 'id_field'.")

        async def fetch():
            return _check(await c.get(s["status_path"].format(id=task_id)), "MuseAI")

        def done(d):
            st = str(_dig(d, s["status_field"]) or "").lower()
            return "ok" if st in ok else "fail" if st in bad else None

        result = await _poll(fetch, done, "MuseAI", ctx)
    url = _dig(result, s["url_field"])
    if not url:
        raise VideoError("MuseAI: finished but no video URL — check 'url_field'.")
    return await _download(url, out)


# ---------------------------------------------------------------- OpenAI Images (animated stills)
async def openai_image(prompt: str, out: Path, ctx: VideoContext) -> Path:
    import base64

    from ..pipeline.ffmpeg import make_motion_clip

    model = ctx.settings.get("model") or VIDEO_PROVIDERS["openai_image"]["default_model"]
    size = "1024x1536" if ctx.aspect == "9:16" else "1536x1024"
    full_prompt = (f"{prompt}. Photorealistic cinematic still frame from a video, natural lighting, "
                   "no text, no captions, no logos, no watermarks.")
    async with httpx.AsyncClient(timeout=httpx.Timeout(180.0, connect=15.0)) as c:
        r = await c.post("https://api.openai.com/v1/images/generations",
                         headers={"Authorization": f"Bearer {ctx.api_key}"},
                         json={"model": model, "prompt": full_prompt[:3500], "size": size, "n": 1,
                               "quality": ctx.settings.get("quality", "medium")})
        data = _check(r, f"OpenAI image {model}")
        item = (data.get("data") or [{}])[0]
        image_path = out.with_suffix(".png")
        if item.get("b64_json"):
            image_path.write_bytes(base64.b64decode(item["b64_json"]))
        elif item.get("url"):
            img = await c.get(item["url"])
            img.raise_for_status()
            image_path.write_bytes(img.content)
        else:
            raise VideoError(f"OpenAI image: no image returned: {str(data)[:200]}")
    # Long enough to cover a scene's narration without looping the camera move.
    seconds = int(ctx.settings.get("image_clip_seconds", 15))
    await asyncio.to_thread(make_motion_clip, image_path, out, ctx.aspect, seconds, hash(prompt))
    return out


# ---------------------------------------------------------------- OpenAI Sora (video)
async def openai_sora(prompt: str, out: Path, ctx: VideoContext) -> Path:
    model = ctx.settings.get("model") or VIDEO_PROVIDERS["openai_sora"]["default_model"]
    size = "720x1280" if ctx.aspect == "9:16" else "1280x720"
    seconds = "8" if ctx.seconds > 5 else "4"
    headers = {"Authorization": f"Bearer {ctx.api_key}"}
    async with httpx.AsyncClient(base_url="https://api.openai.com/v1", timeout=HTTP_TIMEOUT, headers=headers) as c:
        data = _check(await c.post("/videos", json={"model": model, "prompt": prompt[:3000], "size": size,
                                                    "seconds": seconds}), f"OpenAI {model}")
        vid = data.get("id")
        if not vid:
            raise VideoError(f"OpenAI Sora: no video id: {str(data)[:200]}")

        async def fetch():
            return _check(await c.get(f"/videos/{vid}"), "OpenAI Sora")

        def done(d):
            st = str(d.get("status", "")).lower()
            return "ok" if st == "completed" else "fail" if st in ("failed", "cancelled") else None

        await _poll(fetch, done, f"OpenAI {model}", ctx)
        return await _download(f"https://api.openai.com/v1/videos/{vid}/content", out, headers=headers)


# ---------------------------------------------------------------- MuApi
async def muapi(prompt: str, out: Path, ctx: VideoContext) -> Path:
    """MuApi: POST /api/v1/<model> -> request_id; poll /predictions/<id>/result -> outputs[0]."""
    model = ctx.settings.get("model") or VIDEO_PROVIDERS["muapi"]["default_model"]
    base = ctx.settings.get("base_url", "https://api.muapi.ai/api/v1")
    headers = {"x-api-key": ctx.api_key}
    async with httpx.AsyncClient(base_url=base, timeout=HTTP_TIMEOUT, headers=headers) as c:
        # Models accept different optional fields; fall back to fewer fields if one is rejected.
        bodies = [{"prompt": prompt[:2000], "aspect_ratio": ctx.aspect, "duration": ctx.seconds},
                  {"prompt": prompt[:2000], "aspect_ratio": ctx.aspect},
                  {"prompt": prompt[:2000]}]
        r = None
        for body in bodies:
            r = await c.post(f"/{model}", json=body)
            if r.status_code not in (400, 422):
                break
        data = _check(r, f"MuApi {model}")
        request_id = data.get("request_id") or data.get("id")
        if not request_id:
            raise VideoError(f"MuApi: no request_id in response: {str(data)[:200]}")

        async def fetch():
            return _check(await c.get(f"/predictions/{request_id}/result"), "MuApi")

        def done(d):
            st = str(d.get("status", "")).lower()
            return "ok" if st == "completed" else "fail" if st in ("failed", "cancelled") else None

        result = await _poll(fetch, done, f"MuApi {model}", ctx)
    outputs = result.get("outputs") or []
    url = next((u for u in outputs if isinstance(u, str) and u.split("?")[0].lower().endswith((".mp4", ".mov", ".webm"))),
               outputs[0] if outputs else None)
    if not url:
        raise VideoError(f"MuApi: finished without a video: {str(result)[:200]}")
    return await _download(url, out)


# ---------------------------------------------------------------- Kling
def _kling_token(access_key: str, secret_key: str) -> str:
    import jwt

    now = int(time.time())
    return jwt.encode({"iss": access_key, "exp": now + 1800, "nbf": now - 5}, secret_key,
                      algorithm="HS256", headers={"alg": "HS256", "typ": "JWT"})


async def kling(prompt: str, out: Path, ctx: VideoContext) -> Path:
    if not (ctx.api_key and ctx.api_secret):
        raise VideoError("Kling needs both Access Key and Secret Key.")
    base = ctx.settings.get("base_url", "https://api-singapore.klingai.com")
    model = ctx.settings.get("model", "kling-v2-1")

    def headers():
        return {"Authorization": f"Bearer {_kling_token(ctx.api_key, ctx.api_secret)}"}

    async with httpx.AsyncClient(base_url=base, timeout=HTTP_TIMEOUT) as c:
        body = {"model_name": model, "prompt": prompt[:2500], "aspect_ratio": ctx.aspect,
                "duration": "10" if ctx.seconds > 5 else "5", "mode": ctx.settings.get("mode", "std")}
        data = _check(await c.post("/v1/videos/text2video", json=body, headers=headers()), "Kling")
        task_id = _dig(data, "data.task_id")
        if not task_id:
            raise VideoError(f"Kling: unexpected response {data}")

        async def fetch():
            return _check(await c.get(f"/v1/videos/text2video/{task_id}", headers=headers()), "Kling")

        def done(d):
            st = _dig(d, "data.task_status")
            return "ok" if st == "succeed" else "fail" if st == "failed" else None

        result = await _poll(fetch, done, "Kling", ctx)
    return await _download(_dig(result, "data.task_result.videos.0.url"), out)


# ---------------------------------------------------------------- Luma
async def luma(prompt: str, out: Path, ctx: VideoContext) -> Path:
    base = "https://api.lumalabs.ai/dream-machine/v1"
    headers = {"Authorization": f"Bearer {ctx.api_key}"}
    async with httpx.AsyncClient(base_url=base, timeout=HTTP_TIMEOUT, headers=headers) as c:
        body = {"prompt": prompt, "model": ctx.settings.get("model", "ray-2"), "aspect_ratio": ctx.aspect,
                "duration": "9s" if ctx.seconds > 5 else "5s", "resolution": ctx.settings.get("resolution", "720p")}
        gen_id = _check(await c.post("/generations", json=body), "Luma").get("id")

        async def fetch():
            return _check(await c.get(f"/generations/{gen_id}"), "Luma")

        def done(d):
            st = d.get("state")
            return "ok" if st == "completed" else "fail" if st == "failed" else None

        result = await _poll(fetch, done, "Luma", ctx)
    return await _download(_dig(result, "assets.video"), out)


# ---------------------------------------------------------------- Hailuo / MiniMax
async def hailuo(prompt: str, out: Path, ctx: VideoContext) -> Path:
    base = ctx.settings.get("base_url", "https://api.minimax.io/v1")
    headers = {"Authorization": f"Bearer {ctx.api_key}"}
    async with httpx.AsyncClient(base_url=base, timeout=HTTP_TIMEOUT, headers=headers) as c:
        body = {"model": ctx.settings.get("model", "MiniMax-Hailuo-02"), "prompt": prompt[:2000],
                "duration": 10 if ctx.seconds > 6 else 6, "resolution": ctx.settings.get("resolution", "768P")}
        task_id = _check(await c.post("/video_generation", json=body), "Hailuo").get("task_id")
        if not task_id:
            raise VideoError("Hailuo: no task_id returned")

        async def fetch():
            return _check(await c.get("/query/video_generation", params={"task_id": task_id}), "Hailuo")

        def done(d):
            st = d.get("status")
            return "ok" if st == "Success" else "fail" if st == "Fail" else None

        result = await _poll(fetch, done, "Hailuo", ctx)
        file_info = _check(await c.get("/files/retrieve", params={"file_id": result["file_id"]}), "Hailuo")
    return await _download(_dig(file_info, "file.download_url"), out)


def _stock_queries(prompt: str, ctx: VideoContext) -> list[str]:
    """Search terms from most to least specific. Stock sites match every word, so we search
    one short phrase at a time (keywords often arrive as "dorm hallway, old elevator"),
    always paired with the main mood word, and only fall back to the mood alone at the end."""
    raw = ctx.settings.get("_keywords") or " ".join(prompt.split()[:3])
    phrases = [" ".join(ph.split()[:3]) for ph in raw.replace(";", ",").split(",") if ph.strip()]
    mood_word = ((ctx.settings.get("_mood") or "").split() or [""])[0]
    # Concrete scene nouns first ("train platform"): they decide what is on screen. Generic mood words
    # ("playful") pull in unrelated clips (puppies, sunsets), so they only narrow dark/horror-style looks
    # and are never searched on their own.
    narrowing = mood_word.lower() in {"dark", "creepy", "eerie", "night", "horror", "spooky", "gloomy", "noir"}
    candidates = ([f"{ph} {mood_word}" for ph in phrases] if narrowing else []) + phrases
    candidates += [" ".join(ph.split()[-2:]) for ph in phrases] + [ph.split()[-1] for ph in phrases]
    seen, out = set(), []
    for q in candidates:
        q = " ".join(q.split())
        if q and q.lower() not in seen:
            seen.add(q.lower())
            out.append(q)
    return out or ["cinematic"]


# ---------------------------------------------------------------- Pexels (free stock)
async def pexels(prompt: str, out: Path, ctx: VideoContext) -> Path:
    """Searches stock footage using the scene's short keyword query."""
    orientation = "portrait" if ctx.aspect == "9:16" else "landscape"
    queries = _stock_queries(prompt, ctx)
    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as c:
        for q in queries:
            d = _check(await c.get("https://api.pexels.com/videos/search", headers={"Authorization": ctx.api_key},
                                   params={"query": q, "orientation": orientation, "per_page": 15}), "Pexels")
            videos = d.get("videos", [])
            if videos:
                break
        else:
            raise VideoError(f"Pexels: no footage for {queries}")
    video = random.choice(videos[:8])
    files = [f for f in video.get("video_files", []) if f.get("file_type") == "video/mp4" and f.get("height")]
    target = 1920 if ctx.aspect == "9:16" else 1080
    best = min(files, key=lambda f: abs(max(f["height"], f["width"]) - target))
    return await _download(best["link"], out)


# ---------------------------------------------------------------- Pixabay (free stock)
async def pixabay(prompt: str, out: Path, ctx: VideoContext) -> Path:
    queries = _stock_queries(prompt, ctx)
    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as c:
        for q in queries:
            d = _check(await c.get("https://pixabay.com/api/videos/",
                                   params={"key": ctx.api_key, "q": q[:100], "per_page": 20, "safesearch": "true",
                                           "video_type": "film"}),  # real footage, no animations
                       "Pixabay")
            hits = d.get("hits", [])
            if hits:
                break
        else:
            raise VideoError(f"Pixabay: no footage for {queries}")
    want_portrait = ctx.aspect == "9:16"
    # Prefer clips whose orientation matches the target frame; we crop the rest.
    matching = [h for h in hits if (h["videos"]["medium"]["height"] > h["videos"]["medium"]["width"]) == want_portrait]
    hit = random.choice((matching or hits)[:8])
    files = [f for f in (hit["videos"].get(k) for k in ("large", "medium", "small")) if f and f.get("url")]
    return await _download(files[0]["url"], out)


# ---------------------------------------------------------------- Local (testing)
async def local(prompt: str, out: Path, ctx: VideoContext) -> Path:
    from ..pipeline.ffmpeg import make_test_clip

    await asyncio.to_thread(make_test_clip, out, ctx.aspect, ctx.seconds, seed=hash(prompt))
    return out


GENERATORS = {"openai_image": openai_image, "openai_sora": openai_sora, "muapi": muapi, "museai": museai, "kling": kling, "luma": luma, "hailuo": hailuo, "pexels": pexels, "pixabay": pixabay, "local": local}


async def generate_scene(provider: str, prompt: str, out: Path, ctx: VideoContext, retries: int = 2) -> Path:
    if provider not in GENERATORS:
        raise VideoError(f"Unknown video provider '{provider}'")
    if VIDEO_PROVIDERS[provider].get("needs_key") and not ctx.api_key:
        raise VideoError(f"No video API key set for {VIDEO_PROVIDERS[provider]['label']}")
    last: Exception | None = None
    for attempt in range(retries + 1):
        try:
            return await GENERATORS[provider](prompt, out, ctx)
        except (VideoError, httpx.HTTPError) as exc:
            last = exc
            ctx.log(f"Scene render attempt {attempt + 1} failed: {exc}")
            await asyncio.sleep(15 * (attempt + 1))
    raise VideoError(str(last))
