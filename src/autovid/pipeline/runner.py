"""Job orchestrator: topic -> script -> (voice ‖ video scenes) -> stitch -> upload.

Checkpointed: a retried job reuses its saved script, already-rendered scene files
and the finished MP4, so a failure at the upload step never re-pays for AI renders.
"""
from __future__ import annotations

import asyncio
from datetime import timedelta
import dataclasses
import json
import random
import shutil
from pathlib import Path

from ..config import MAX_JOB_ATTEMPTS, MUSIC_DIR, OUTPUT_DIR, WORK_DIR, KEEP_VIDEOS_DAYS
from ..db import Job, Project, Topic, log, select, session_scope, utcnow
from ..routers.llm import LLMChain
from ..routers.video import VIDEO_PROVIDERS, VideoContext, generate_scene
from ..routers.voice import VOICE_PROVIDERS, synthesize, voice_label
from . import content, ffmpeg, youtube


class ConfigError(RuntimeError):
    """A setup problem (missing key, YouTube not connected). Retrying cannot fix it."""


def usable(p: Project, role: str) -> list[dict]:
    """Primary + backup entries that have the keys they need, in try order."""
    out = []
    for e in p.chain(role):
        if role == "llm":
            ok = bool(e.get("key"))
        elif role == "voice":
            ok = not VOICE_PROVIDERS.get(e["provider"], {}).get("needs_key") or bool(e.get("key"))
        else:
            meta = VIDEO_PROVIDERS.get(e["provider"], {})
            ok = (not meta.get("needs_key") or bool(e.get("key"))) and (not meta.get("needs_secret") or bool(e.get("secret")))
            if e["provider"] == "museai":  # needs its API address configured first
                cfg = {**(p.video_settings if e is p.chain(role)[0] or not e.get("settings") else {}), **e.get("settings", {})}
                ok = ok and "base_url" in cfg and "example" not in str(cfg.get("base_url"))
        if ok and e["provider"] in (VOICE_PROVIDERS if role == "voice" else VIDEO_PROVIDERS if role == "video" else {e["provider"]: 1}):
            out.append(e)
    return out


def preflight(p: Project) -> list[str]:
    """Problems that would make a job fail. Checked before spending any API money."""
    problems = []
    if not usable(p, "llm"):
        problems.append("LLM API key is missing.")
    if not usable(p, "voice"):
        problems.append("Voice API key is missing.")
    if not usable(p, "video"):
        problems.append("Video source not ready: API key, Kling secret or MuseAI address (Advanced provider settings) is missing.")
    if p.auto_upload and not p.youtube_connected:
        problems.append("YouTube is not connected (or turn off automatic upload).")
    return problems


def _set(job_id: int, **fields) -> None:
    with session_scope() as s:
        job = s.get(Job, job_id)
        for k, v in fields.items():
            setattr(job, k, v)


async def _gather_limited(coros, limit: int):
    sem = asyncio.Semaphore(limit)

    async def run(c):
        async with sem:
            return await c

    return await asyncio.gather(*(run(c) for c in coros))


async def _run(job_id: int) -> None:
    with session_scope() as s:
        job = s.get(Job, job_id)
        p = s.get(Project, job.project_id)
        s.expunge(p)
        topic_id, script_json, output_path = job.topic_id, job.script_json, job.output_path
        publish_at = job.publish_at
        fmt = job.video_format or p.video_format

    pid = p.project_id
    problems = preflight(p)
    if problems:
        raise ConfigError(" ".join(problems))
    say = lambda m, lvl="INFO": log(m, lvl, project_id=pid, job_id=job_id)
    llm = LLMChain(usable(p, "llm"), log=say)
    aspect = "9:16" if fmt == "shorts" else "16:9"
    scenes_n, seconds = p.length_for(fmt)
    dna = p.brand_dna
    work = WORK_DIR / f"job_{job_id}"
    work.mkdir(parents=True, exist_ok=True)

    # 1) TOPIC ------------------------------------------------------------------
    if not topic_id:
        _set(job_id, stage="topic")
        with session_scope() as s:
            past = list(s.scalars(select(Topic.title).where(Topic.project_id == pid).order_by(Topic.id)))
        t = await content.generate_topic(llm, p.seed_niche, p.language, past, fmt, dna, log=say)
        with session_scope() as s:
            row = Topic(project_id=pid, title=t["title"], angle=t["angle"])
            s.add(row)
            s.flush()
            topic_id = row.id
        _set(job_id, topic_id=topic_id)
        say(f"New topic: {t['title']}")
    with session_scope() as s:
        trow = s.get(Topic, topic_id)
        topic = {"title": trow.title, "angle": trow.angle}

    # 2) SCRIPT + SEO -----------------------------------------------------------
    if script_json:
        script = json.loads(script_json)
    else:
        _set(job_id, stage="script")
        script = await content.generate_script(
            llm, p.seed_niche, p.language, topic, scenes_n, seconds, aspect, dna)
        _set(job_id, script_json=json.dumps(script, ensure_ascii=False), video_title=script["seo"]["title"])
        say(f"Script ready ({'Short' if fmt == 'shorts' else 'long video'}): {len(script['scenes'])} scenes — {script['seo']['title']}")
    scenes = script["scenes"]

    # 3) VOICE + VIDEO in parallel ---------------------------------------------
    final = Path(output_path) if output_path else None
    if not (final and final.exists()):
        _set(job_id, stage="assets")
        tone = (dna or {}).get("tone", "")
        voices = usable(p, "voice")
        videos = usable(p, "video")
        mood = script.get("mood", "")

        # VOICE: one voice for the whole video. If an API fails, the next one re-records ALL scenes,
        # so the narrator never changes in the middle of a video.
        async def voice_track() -> list[Path]:
            marker = work / "voice_source.txt"
            errors = []
            for e in voices:
                label = voice_label(e)
                files = [work / f"voice_{i:02}.mp3" for i in range(len(scenes))]
                if not (marker.exists() and marker.read_text(encoding="utf-8") == label):
                    for f in files:
                        f.unlink(missing_ok=True)
                try:
                    async def one(i: int, sc: dict) -> Path:
                        if files[i].exists() and files[i].stat().st_size > 1000:
                            return files[i]
                        return await synthesize(e["provider"], e.get("key", ""), e.get("voice", ""), sc["narration"],
                                                files[i], style=tone, language=p.language,
                                                preset=p.voice_style or "natural")
                    result = await _gather_limited([one(i, sc) for i, sc in enumerate(scenes)], 4)
                    marker.write_text(label, encoding="utf-8")
                    if e is not voices[0]:
                        say(f"Voice switched to backup: {label}")
                    return result
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{label}: {str(exc)[:150]}")
                    say(f"Voice {label} failed ({str(exc)[:120]}) — trying next voice API", "WARN")
            raise RuntimeError("All voice APIs failed — " + " | ".join(errors))

        # VIDEO: each scene tries the current source first; after a failover the backup stays
        # the source for the remaining scenes, so the clips keep one consistent look.
        current = [0]

        async def scene(i: int, sc: dict) -> Path:
            out = work / f"scene_{i:02}.mp4"
            if out.exists() and out.stat().st_size > 10_000:
                return out
            errors = []
            for k in list(range(current[0], len(videos))) + list(range(0, current[0])):
                e = videos[k]
                ctx = VideoContext(api_key=e.get("key", ""), api_secret=e.get("secret", ""), aspect=aspect,
                                   seconds=int(p.video_settings.get("clip_seconds", 5)),
                                   settings={**(p.video_settings if k == 0 else {}), **e.get("settings", {}),
                                             "_keywords": sc["keywords"], "_mood": mood}, log=say)
                try:
                    path = await generate_scene(e["provider"], sc["visual_prompt"], out, ctx,
                                                retries=1 if len(videos) > 1 else 2)
                    if k != current[0]:
                        say(f"Video switched to backup: {VIDEO_PROVIDERS[e['provider']]['label']}")
                        current[0] = k
                    say(f"Scene {i + 1}/{len(scenes)} rendered ({e['provider']})")
                    return path
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{e['provider']}: {str(exc)[:150]}")
                    if len(videos) > 1:
                        say(f"Video API {e['provider']} failed on scene {i + 1} ({str(exc)[:120]}) — trying next", "WARN")
            raise RuntimeError(f"All video APIs failed on scene {i + 1} — " + " | ".join(errors))

        parallel = int(p.video_settings.get("max_parallel", 3))
        say(f"Rendering {len(scenes)} scenes with {videos[0]['provider']} (+{len(videos) - 1} backup) and voice "
            f"{voice_label(voices[0])} (+{len(voices) - 1} backup)")
        audio_files, clips = await asyncio.gather(
            voice_track(),
            _gather_limited([scene(i, sc) for i, sc in enumerate(scenes)], parallel),
        )

        # 4) POST-PRODUCTION ------------------------------------------------------
        _set(job_id, stage="stitch")
        music = None
        if p.background_music:
            tracks = sorted(MUSIC_DIR.glob("*.mp3"))
            music = random.choice(tracks) if tracks else None
            if not tracks:
                say("Background music is on but data/music has no .mp3 files — skipping music", "WARN")
        final = OUTPUT_DIR / f"p{pid}_job{job_id}_{ffmpeg.safe_filename(script['seo']['title'])}.mp4"
        await asyncio.to_thread(
            ffmpeg.stitch, list(clips), list(audio_files), [sc["narration"] for sc in scenes],
            final, aspect, work, p.burn_captions, music)
        _set(job_id, output_path=str(final))
        say(f"Video stitched ({ffmpeg.probe_duration(final):.0f}s): {final.name}")

    # 5) UPLOAD -----------------------------------------------------------------
    if p.auto_upload:
        _set(job_id, stage="upload")
        with session_scope() as s:
            token_json = s.get(Project, pid).get_secret("youtube_tokens")
        creds, refreshed = youtube.load_credentials(token_json)
        if refreshed:
            with session_scope() as s:
                s.get(Project, pid).set_secret("youtube_tokens", refreshed)
        cfg = p.upload_cfg(fmt)
        title, description, tags = apply_upload_cfg(script["seo"], cfg)
        # Scheduled release: upload now as private, YouTube publishes at the planned time.
        # Needs at least ~15 minutes in the future, otherwise publish right away. YouTube's scheduled
        # release always goes PUBLIC, so only schedule when the format's visibility is public.
        schedule = None
        if (p.release_mode == "scheduled" and cfg["privacy"] == "public" and publish_at
                and publish_at > utcnow() + timedelta(minutes=15)):
            schedule = publish_at.strftime("%Y-%m-%dT%H:%M:%S.000Z")
        vid = await asyncio.to_thread(
            youtube.upload_video, creds, final, title, description, tags,
            cfg["category"], cfg["privacy"], say, schedule, bool(cfg.get("notify_subscribers", True)))
        _set(job_id, youtube_video_id=vid)
        when = f"private now, goes public at {schedule} UTC" if schedule else cfg["privacy"]
        say(f"Uploaded {'Short' if fmt == 'shorts' else 'long video'}: https://youtu.be/{vid} ({when})")
        if KEEP_VIDEOS_DAYS == 0:
            final.unlink(missing_ok=True)
    else:
        say("Auto-upload is off — video kept in data/output for manual review.")

    shutil.rmtree(work, ignore_errors=True)


def apply_upload_cfg(seo: dict, cfg: dict) -> tuple[str, str, list[str]]:
    """Title prefix/suffix, description footer and extra tags from the format's upload settings."""
    title = f"{cfg.get('title_prefix', '').strip()} {seo['title']} {cfg.get('title_suffix', '').strip()}".strip()
    if len(title) > 100:  # keep the prefix/suffix, shorten the AI title
        room = 100 - len(title) + len(seo["title"]) - 1
        title = f"{cfg.get('title_prefix', '').strip()} {seo['title'][:max(room, 10)]}… " \
                f"{cfg.get('title_suffix', '').strip()}".strip()[:100]
    description = seo["description"]
    footer = str(cfg.get("description_footer", "")).strip()
    if footer:
        description = f"{description}\n\n{footer}"[:4900]
    tags = list(seo["tags"])
    total = sum(len(t) + 1 for t in tags)
    for t in str(cfg.get("extra_tags", "")).split(","):
        t = t.strip().replace("<", "").replace(">", "")[:60]
        if t and t not in tags and total + len(t) + 1 <= 480:
            tags.append(t)
            total += len(t) + 1
    return title, description, tags


def run_job(job_id: int) -> None:
    """Thread entry point used by the worker. Never raises."""
    try:
        asyncio.run(_run(job_id))
        _set(job_id, status="done", stage="done", finished_at=utcnow(), error="")
    except Exception as exc:  # noqa: BLE001 — every failure is recorded and retried
        with session_scope() as s:
            job = s.get(Job, job_id)
            pid = job.project_id
            msg = f"{type(exc).__name__}: {exc}"
            job.error = msg[:4000]
            text = str(exc)
            auth_problem = isinstance(exc, (youtube.YouTubeAuthError, ConfigError)) or any(
                code in text for code in (" 401", " 403", "invalid x-api-key", "Incorrect API key"))
            if job.attempts < MAX_JOB_ATTEMPTS and not auth_problem:
                from datetime import timedelta

                job.status = "queued"
                job.not_before = utcnow() + timedelta(minutes=30 * job.attempts)
                retry = f" — retry {job.attempts + 1}/{MAX_JOB_ATTEMPTS} in {30 * job.attempts} min"
            else:
                job.status = "failed"
                job.finished_at = utcnow()
                retry = " — fix the project settings, then press Retry" if auth_problem else " — giving up"
        log(f"Job failed at stage '{job.stage}': {msg}{retry}", "ERROR", project_id=pid, job_id=job_id)
