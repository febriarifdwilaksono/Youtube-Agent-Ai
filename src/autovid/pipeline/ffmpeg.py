"""FFmpeg post-production: normalize scenes, crossfade, overlay narration,
optional background music and burned-in captions.

Sync model: scene i is shown exactly while its own narration plays.
Each non-final clip is rendered as (audio_i + XFADE) seconds and the crossfade
into scene i+1 starts at the cumulative narration time, so picture and voice
never drift no matter how many scenes there are.
"""
from __future__ import annotations

import json
import random
import re
import subprocess
from pathlib import Path

XFADE = 0.5
FPS = 30
RESOLUTIONS = {"9:16": (1080, 1920), "16:9": (1920, 1080)}


class FFmpegError(RuntimeError):
    pass


def _run(args: list[str], cwd: Path | None = None) -> None:
    proc = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args],
                          cwd=cwd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise FFmpegError(proc.stderr.strip()[-1500:] or "ffmpeg failed")


def probe_duration(path: Path) -> float:
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
        capture_output=True, text=True,
    )
    try:
        return float(json.loads(proc.stdout)["format"]["duration"])
    except (KeyError, ValueError, json.JSONDecodeError) as exc:
        raise FFmpegError(f"Cannot read duration of {path.name}") from exc


def make_test_clip(out: Path, aspect: str, seconds: int, seed: int = 0) -> Path:
    """Animated gradient placeholder used by the free 'local' video provider."""
    w, h = RESOLUTIONS.get(aspect, RESOLUTIONS["9:16"])
    rnd = random.Random(seed)
    c0, c1 = (f"0x{rnd.randint(0, 0xFFFFFF):06X}" for _ in range(2))
    out.parent.mkdir(parents=True, exist_ok=True)
    _run(["-f", "lavfi", "-i", f"gradients=s={w // 2}x{h // 2}:c0={c0}:c1={c1}:speed=0.02:d={seconds}:r={FPS}",
          "-vf", f"scale={w}:{h},format=yuv420p", "-c:v", "libx264", "-preset", "ultrafast", str(out)])
    return out


def make_motion_clip(image: Path, out: Path, aspect: str, seconds: int, seed: int = 0) -> Path:
    """Turn a still image into a moving shot (slow zoom + drift), like a documentary camera move."""
    w, h = RESOLUTIONS.get(aspect, RESOLUTIONS["9:16"])
    rnd = random.Random(seed)
    frames = max(1, int(seconds * FPS))
    zoom_in = rnd.random() < 0.7
    z = "min(1.0+0.0007*on,1.18)" if zoom_in else "max(1.18-0.0007*on,1.0)"
    drift = rnd.choice(["iw/2-(iw/zoom/2)", "(iw-iw/zoom)*on/{f}".format(f=frames), "(iw-iw/zoom)*(1-on/{f})".format(f=frames)])
    vf = (f"scale={w * 2}:{h * 2}:force_original_aspect_ratio=increase,crop={w * 2}:{h * 2},"
          f"zoompan=z='{z}':x='{drift}':y='ih/2-(ih/zoom/2)':d={frames}:s={w}x{h}:fps={FPS},format=yuv420p")
    out.parent.mkdir(parents=True, exist_ok=True)
    _run(["-loop", "1", "-i", str(image), "-vf", vf, "-frames:v", str(frames),
          "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", str(out)])
    return out


def normalize_scene(src: Path, out: Path, aspect: str, duration: float) -> Path:
    """Loop/trim the clip to `duration`, crop-fill to the target frame, fixed fps, no audio."""
    w, h = RESOLUTIONS[aspect]
    vf = (f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},"
          f"setsar=1,fps={FPS},format=yuv420p")
    _run(["-stream_loop", "-1", "-i", str(src), "-t", f"{duration:.3f}", "-vf", vf, "-an",
          "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", str(out)])
    return out


def _srt_time(t: float) -> str:
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02}:{m:02}:{s:02},{ms:03}"


def write_srt(narrations: list[str], durations: list[float], out: Path, words_per_cue: int = 5) -> Path:
    """Short word-group captions timed proportionally inside each scene."""
    cues, start, idx = [], 0.0, 1
    for text, dur in zip(narrations, durations):
        words = text.split()
        chunks = [" ".join(words[i : i + words_per_cue]) for i in range(0, len(words), words_per_cue)] or [""]
        total_chars = sum(len(c) for c in chunks) or 1
        t = start
        for c in chunks:
            d = dur * len(c) / total_chars
            cues.append(f"{idx}\n{_srt_time(t)} --> {_srt_time(t + d)}\n{c}\n")
            idx, t = idx + 1, t + d
        start += dur
    out.write_text("\n".join(cues), encoding="utf-8")
    return out


def stitch(
    scene_clips: list[Path],
    scene_audio: list[Path],
    narrations: list[str],
    out: Path,
    aspect: str,
    work_dir: Path,
    captions: bool = True,
    music: Path | None = None,
) -> Path:
    if not scene_clips or len(scene_clips) != len(scene_audio):
        raise FFmpegError("Scene clips and audio count mismatch")
    n = len(scene_clips)
    durations = [probe_duration(a) for a in scene_audio]

    # 1) normalize every scene to exact length (+ crossfade overlap for all but the last)
    norm: list[Path] = []
    for i, (clip, dur) in enumerate(zip(scene_clips, durations)):
        length = dur + (XFADE if i < n - 1 else 0.15)
        norm.append(normalize_scene(clip, work_dir / f"norm_{i:02}.mp4", aspect, length))

    # 2) build the filter graph
    inputs: list[str] = []
    for p in norm:
        inputs += ["-i", p.name]
    for a in scene_audio:
        inputs += ["-i", str(a.resolve())]
    music_idx = None
    if music:
        music_idx = 2 * n
        inputs += ["-stream_loop", "-1", "-i", str(music.resolve())]

    parts: list[str] = []
    prev, offset = "0:v", 0.0
    for i in range(1, n):
        offset += durations[i - 1]
        parts.append(f"[{prev}][{i}:v]xfade=transition=fade:duration={XFADE}:offset={offset:.3f}[x{i}]")
        prev = f"x{i}"
    if n == 1:
        parts.append("[0:v]null[x0]")
        prev = "x0"

    if captions:
        shorts = aspect == "9:16"
        # Shorts: 3 big words at a time, placed above the Shorts UI overlay.
        # Long videos: classic subtitle lines at the bottom.
        write_srt(narrations, durations, work_dir / "captions.srt", words_per_cue=3 if shorts else 7)
        style = ("FontName=DejaVu Sans,Bold=1,PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,"
                 "BorderStyle=1,Shadow=0,Alignment=2,"
                 + ("FontSize=17,Outline=3,MarginV=95" if shorts else "FontSize=11,Outline=2,MarginV=25"))
        parts.append(f"[{prev}]subtitles=captions.srt:force_style='{style}'[vout]")
    else:
        parts.append(f"[{prev}]null[vout]")

    for i in range(n):
        parts.append(f"[{n + i}:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo[a{i}]")
    parts.append("".join(f"[a{i}]" for i in range(n)) + f"concat=n={n}:v=0:a=1[narr]")
    if music_idx is not None:
        parts.append(f"[{music_idx}:a]aresample=44100,aformat=channel_layouts=stereo,volume=0.12[bg]")
        parts.append("[narr][bg]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[aout]")
    else:
        parts.append("[narr]anull[aout]")

    # paths in the graph are relative to work_dir (avoids Windows/colon escaping issues)
    _run([*inputs, "-filter_complex", ";".join(parts), "-map", "[vout]", "-map", "[aout]",
          "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p",
          "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", "-shortest", str(out.resolve())],
         cwd=work_dir)
    return out


def safe_filename(text: str, limit: int = 60) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "_", text).strip("_")[:limit] or "video"
