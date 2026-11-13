"""AutoVid AI Agent — buyer dashboard (Streamlit).

Run inside Docker:  streamlit run ui/app.py   (done for you by docker compose)
"""
from __future__ import annotations

import hmac
import json
import secrets
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import available_timezones

import pandas as pd
import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from autovid import __version__  # noqa: E402
from autovid.config import DASHBOARD_PASSWORD, OAUTH_REDIRECT_URI  # noqa: E402
from autovid.db import (  # noqa: E402
    Job, LogEntry, Project, Topic, delete_setting, get_setting, init_db, log, select,
    session_scope, set_setting, utcnow,
)
from autovid.routers.llm import LLM_PROVIDERS  # noqa: E402
from autovid.routers.video import VIDEO_PROVIDERS  # noqa: E402
from autovid.routers.voice import VOICE_PROVIDERS  # noqa: E402
from autovid.security import mask  # noqa: E402

st.set_page_config(page_title="AutoVid AI Agent", page_icon="🎬", layout="wide",
                   initial_sidebar_state="expanded")
init_db()

STATUS_ICON = {"queued": "🕒", "running": "⚙️", "done": "✅", "failed": "❌"}
TIMEZONES = sorted(available_timezones())


# ------------------------------------------------------------------ login
def require_login() -> None:
    if not DASHBOARD_PASSWORD or st.session_state.get("authed"):
        return
    st.title("🎬 AutoVid AI Agent")
    pw = st.text_input("Dashboard password", type="password")
    if st.button("Log in", type="primary"):
        if hmac.compare_digest(pw, DASHBOARD_PASSWORD):
            st.session_state.authed = True
            st.rerun()
        st.error("Wrong password")
    st.stop()


# ------------------------------------------------------------------ OAuth callback
def handle_oauth_callback() -> None:
    """Google redirects back to http://localhost:8501/?code=...&state=..."""
    qp = st.query_params
    if "code" not in qp or "state" not in qp:
        return
    state, code = qp["state"], qp["code"]
    project_id = get_setting(f"oauth_state:{state}")
    st.query_params.clear()
    if not project_id:
        st.error("This Google sign-in link expired. Start the connection again from the YouTube page.")
        return
    delete_setting(f"oauth_state:{state}")
    try:
        from autovid.pipeline.youtube import exchange_code

        client = json.loads(get_setting("google_client_config", secret=True))
        token_json, title = exchange_code(client, code)
        with session_scope() as s:
            p = s.get(Project, int(project_id))
            p.set_secret("youtube_tokens", token_json)
            p.youtube_channel_title = title
        log(f"YouTube connected: {title}", project_id=int(project_id))
        st.success(f"✅ YouTube channel connected: **{title}**")
    except Exception as exc:  # noqa: BLE001
        st.error(f"Could not connect YouTube: {exc}")


# ------------------------------------------------------------------ helpers
def projects() -> list[Project]:
    with session_scope() as s:
        return list(s.scalars(select(Project).order_by(Project.project_id)))


def worker_status() -> tuple[bool, str]:
    hb = get_setting("worker_heartbeat")
    if not hb:
        return False, "never seen"
    age = utcnow() - datetime.fromisoformat(hb)
    return age < timedelta(minutes=3), f"{int(age.total_seconds())}s ago"


def project_picker(key: str) -> Project | None:
    ps = projects()
    if not ps:
        st.info("No projects yet. Create one on the **Projects** page.")
        return None
    labels = {f"#{p.project_id} · {p.channel_name}": p for p in ps}
    return labels[st.selectbox("Project", list(labels), key=key)]


# ------------------------------------------------------------------ pages
def page_dashboard() -> None:
    st.title("📊 Dashboard")
    alive, age = worker_status()
    c = st.columns(5)
    with session_scope() as s:
        jobs = list(s.scalars(select(Job).order_by(Job.id.desc()).limit(300)))
        names = {p.project_id: p.channel_name for p in s.scalars(select(Project))}
    c[0].metric("Autopilot engine", "Running" if alive else "Offline", age)
    c[1].metric("Projects", len(names))
    c[2].metric("Videos published", sum(1 for j in jobs if j.youtube_video_id))
    c[3].metric("In progress", sum(1 for j in jobs if j.status in ("queued", "running")))
    c[4].metric("Failed", sum(1 for j in jobs if j.status == "failed"))
    if not alive:
        st.warning("The worker container is not running. Run `docker compose up -d` and check "
                   "`docker compose logs worker`.")

    st.subheader("Recent videos")
    if not jobs:
        st.caption("Nothing yet. Activate a project or press **Generate a Short now**.")
        return
    rows = [{
        "Job": j.id, "Channel": names.get(j.project_id, "?"),
        "Status": f"{STATUS_ICON.get(j.status, '')} {j.status}", "Stage": j.stage,
        "Format": "📱 Short" if (j.video_format or "shorts") == "shorts" else "🖥️ Long",
        "Title": j.video_title, "Attempts": j.attempts,
        "YouTube": f"https://youtu.be/{j.youtube_video_id}" if j.youtube_video_id else "",
        "Created (UTC)": j.created_at.strftime("%Y-%m-%d %H:%M"),
        "Error": (j.error or "")[:120],
    } for j in jobs[:100]]
    st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True,
                 column_config={"YouTube": st.column_config.LinkColumn("YouTube")})

    failed = [j for j in jobs if j.status == "failed"][:20]
    if failed:
        with st.expander("Retry failed jobs"):
            pick = st.selectbox("Failed job", [j.id for j in failed])
            if st.button("Retry this job"):
                with session_scope() as s:
                    j = s.get(Job, pick)
                    j.status, j.attempts, j.not_before, j.error = "queued", 0, None, ""
                st.success("Re-queued. The worker picks it up within a minute.")


def provider_fields(p: Project | None, prefix: str) -> dict:
    """Provider dropdowns + API key inputs. Returns the form values."""
    v: dict = {}
    st.markdown("#### 🧠 Script writer (LLM)")
    llm_keys = list(LLM_PROVIDERS)
    v["llm_provider"] = st.selectbox(
        "LLM provider", llm_keys, format_func=lambda k: LLM_PROVIDERS[k]["label"],
        index=llm_keys.index(p.llm_provider) if p else 0, key=f"{prefix}llm")
    v["llm_model"] = model_picker(v["llm_provider"], p.llm_model if p and p.llm_provider == v["llm_provider"] else "",
                                  f"{prefix}llm_model")
    cur = p.get_secret("llm_api_key") if p else ""
    v["llm_api_key"] = st.text_input(
        f"LLM API key {('(saved: ' + mask(cur) + ')') if cur else ''}", type="password",
        help="Leave empty to keep the saved key.", key=f"{prefix}llm_key")

    st.markdown("#### 🎙️ Voice")
    voice_keys = list(VOICE_PROVIDERS)
    v["voice_provider"] = st.selectbox(
        "Voice provider", voice_keys, format_func=lambda k: VOICE_PROVIDERS[k]["label"],
        index=voice_keys.index(p.voice_provider) if p else 0, key=f"{prefix}voice")
    if v["voice_provider"] == "edge":
        st.caption("Free, but it can still sound a bit synthetic. For a voice that sounds like a real person, use "
                   "ElevenLabs (most human) or OpenAI TTS — and add Edge-TTS as a free backup below.")
    current = p.voice_name if p and p.voice_provider == v["voice_provider"] else ""
    v["voice_name"] = voice_picker(v["voice_provider"], current, p.language if p else "", f"{prefix}vn")
    from autovid.routers.voice import VOICE_STYLES

    styles = list(VOICE_STYLES)
    cur_style = p.voice_style if p and p.voice_style in VOICE_STYLES else "natural"
    v["voice_style"] = st.selectbox("Delivery style", styles, index=styles.index(cur_style),
                                    format_func=lambda k: VOICE_STYLES[k]["label"], key=f"{prefix}vstyle",
                                    help="How the narrator performs. Strongest effect with OpenAI and ElevenLabs; "
                                         "Edge only changes speed and pitch. Also used by the backup voices.")
    if VOICE_PROVIDERS[v["voice_provider"]]["needs_key"]:
        cur = p.get_secret("audio_api_key") if p else ""
        v["audio_api_key"] = st.text_input(
            f"Voice API key {('(saved: ' + mask(cur) + ')') if cur else ''}", type="password", key=f"{prefix}audio_key")
    if p and st.button("▶️ Preview this voice", key=f"{prefix}vprev",
                       help="Uses the saved key for paid voices. Save first if you just typed a new key."):
        preview_voice(p, v["voice_provider"], v["voice_name"],
                      v.get("audio_api_key") or p.get_secret("audio_api_key"), v["voice_style"])

    st.markdown("#### 🎞️ Video scenes")
    video_keys = list(VIDEO_PROVIDERS)
    v["video_provider"] = st.selectbox(
        "Video provider", video_keys, format_func=lambda k: VIDEO_PROVIDERS[k]["label"],
        index=video_keys.index(p.video_provider) if p else video_keys.index("local"), key=f"{prefix}video")
    meta = VIDEO_PROVIDERS[v["video_provider"]]
    st.caption(meta.get("help", ""))
    video_model = None
    if meta.get("models"):
        saved_model = (p.video_settings.get("model", "") if p and p.video_provider == v["video_provider"] else "")
        video_model = video_model_picker(v["video_provider"], saved_model, f"{prefix}vmodel")
    if meta.get("needs_key"):
        cur = p.get_secret("video_api_key") if p else ""
        label = "Access Key" if meta.get("needs_secret") else "Video API key"
        v["video_api_key"] = st.text_input(
            f"{label} {('(saved: ' + mask(cur) + ')') if cur else ''}", type="password", key=f"{prefix}video_key")
    if meta.get("needs_secret"):
        cur = p.get_secret("video_api_secret") if p else ""
        v["video_api_secret"] = st.text_input(
            f"Secret Key {('(saved: ' + mask(cur) + ')') if cur else ''}", type="password", key=f"{prefix}video_secret")
    v["_backups"] = backup_fields(p, prefix)
    with st.expander("Advanced provider settings (JSON)"):
        st.caption('Common keys: "max_parallel" (scenes rendered at once), "clip_seconds", "model", '
                   '"timeout_seconds". MuseAI: "base_url", "create_path", "status_path", "id_field", '
                   '"status_field", "url_field".')
        v["video_settings_json"] = st.text_area(
            "Settings", value=p.video_settings_json if p else '{"max_parallel": 3, "clip_seconds": 5}',
            height=120, key=f"{prefix}video_json")
    if video_model:  # the model dropdown wins over the JSON box
        try:
            js = json.loads(v["video_settings_json"] or "{}")
        except json.JSONDecodeError:
            js = None
        if js is not None:
            js["model"] = video_model
            v["video_settings_json"] = json.dumps(js)
    return v


def video_model_picker(provider: str, current: str, key: str) -> str:
    meta = VIDEO_PROVIDERS[provider]
    models = meta["models"]
    options = list(models) + ["__custom__"]
    cur = current or meta.get("default_model") or options[0]
    idx = options.index(cur) if cur in models else len(options) - 1
    choice = st.selectbox("Video model", options, index=idx, key=f"{key}_{provider}",
                          format_func=lambda k: "✏️ Other model slug…" if k == "__custom__" else f"{models[k]}  ({k})")
    if choice == "__custom__":
        return st.text_input("Model slug (as on the provider's API page)", value="" if cur in models else cur,
                             key=f"{key}_{provider}_custom")
    return choice


def model_picker(provider: str, current: str, key: str) -> str:
    models = LLM_PROVIDERS[provider].get("models", {})
    options = list(models) + ["__custom__"]
    cur = current or LLM_PROVIDERS[provider]["default_model"]
    idx = options.index(cur) if cur in models else len(options) - 1
    choice = st.selectbox("Model", options, index=idx, key=f"{key}_{provider}",
                          format_func=lambda k: "✏️ Other model name…" if k == "__custom__" else models[k])
    if choice == "__custom__":
        return st.text_input("Model name", value="" if cur in models else cur, key=f"{key}_{provider}_custom",
                             help="Any model name the provider supports (e.g. a newer release).")
    return choice


def voice_picker(provider: str, current: str, language: str, key: str) -> str:
    from autovid.routers.voice import default_voice

    voices = VOICE_PROVIDERS[provider]["voices"]
    options = list(voices) + ["__custom__"]
    cur = current or default_voice(provider, language)
    idx = options.index(cur) if cur in voices else len(options) - 1
    choice = st.selectbox("Voice", options, index=idx, key=f"{key}_{provider}",
                          format_func=lambda k: "✏️ Other voice ID…" if k == "__custom__" else f"{voices[k]}  ({k})")
    if choice == "__custom__":
        return st.text_input("Voice ID", value="" if cur in voices else cur, key=f"{key}_{provider}_custom",
                             help="Any voice ID from the provider (e.g. a voice from the ElevenLabs Voice Library).")
    return choice


def preview_voice(p: Project, provider: str, voice: str, key: str, preset: str = "natural") -> None:
    import asyncio
    import tempfile
    from pathlib import Path as _P

    from autovid.routers.voice import synthesize

    sample = {"indonesian": "Malam itu... aku dengar ketukan pelan di pintu kos. Sekali. Dua kali. Terus sunyi.",
              "bahasa indonesia": "Malam itu... aku dengar ketukan pelan di pintu kos. Sekali. Dua kali. Terus sunyi."}
    text = sample.get((p.language or "").lower(), "Okay, watch this... he walks right up to the door, pushes, "
                                                    "and BAM! There's no door. He just high-fived the air. Again.")
    try:
        with st.spinner("Recording a sample…"):
            out = _P(tempfile.mkdtemp()) / "preview.mp3"
            asyncio.run(synthesize(provider, key, voice, text, out, style=p.brand_dna.get("tone", ""),
                                   language=p.language, preset=preset))
        st.audio(out.read_bytes(), format="audio/mp3")
    except Exception as exc:  # noqa: BLE001
        st.error(f"Preview failed: {exc}")


def backup_fields(p: Project | None, prefix: str) -> dict:
    """Up to 3 backup APIs per role. Tried in order when the one above fails (quota, bad key, outage)."""
    out = {}
    with st.expander("🔁 Backup APIs — used automatically when an API runs out or fails"):
        st.caption("Order matters: primary first, then backup 1, 2, 3. Add several keys of the same provider "
                   "(e.g. multiple free Groq accounts) or different providers. A video keeps one narrator: if the "
                   "voice fails, the backup re-records the whole video. Keys are stored encrypted.")
        roles = (("llm", "🧠 Script writer", LLM_PROVIDERS), ("voice", "🎙️ Voice", VOICE_PROVIDERS),
                 ("video", "🎞️ Video", VIDEO_PROVIDERS))
        tabs = st.tabs([r[1] for r in roles])
        for tab, (role, title, providers) in zip(tabs, roles):
            saved = p.backups(role) if p else []
            rows = []
            with tab:
                for i in range(3):
                    old = saved[i] if i < len(saved) else {}
                    c1, c2, c3 = st.columns([2, 2, 2])
                    opts = [""] + list(providers)
                    prov = c1.selectbox(f"Backup {i + 1}", opts, index=opts.index(old.get("provider", ""))
                                        if old.get("provider", "") in opts else 0,
                                        format_func=lambda k, pv=providers: "— none —" if not k else pv[k]["label"],
                                        key=f"{prefix}bk_{role}_{i}_p")
                    row = {"provider": prov}
                    if prov:
                        if role == "llm":
                            with c2:
                                row["model"] = model_picker(prov, old.get("model", "") if old.get("provider") == prov
                                                            else "", f"{prefix}bk_{role}_{i}_m")
                        elif role == "voice":
                            with c2:
                                row["voice"] = voice_picker(prov, old.get("voice", "") if old.get("provider") == prov
                                                            else "", p.language if p else "", f"{prefix}bk_{role}_{i}_v")
                        needs_key = role == "llm" or providers[prov].get("needs_key")
                        if needs_key:
                            k = old.get("key", "")
                            row["key"] = c3.text_input(f"API key {('(saved: ' + mask(k) + ')') if k else ''}",
                                                       type="password", key=f"{prefix}bk_{role}_{i}_k")
                        if role == "video" and providers[prov].get("models"):
                            with c2:
                                row["settings"] = {"model": video_model_picker(
                                    prov, (old.get("settings") or {}).get("model", "") if old.get("provider") == prov
                                    else "", f"{prefix}bk_{role}_{i}_vm")}
                        if role == "video" and providers[prov].get("needs_secret"):
                            k = old.get("secret", "")
                            row["secret"] = c3.text_input(f"Secret {('(saved: ' + mask(k) + ')') if k else ''}",
                                                          type="password", key=f"{prefix}bk_{role}_{i}_s")
                    rows.append(row)
            out[role] = rows
    return out


def content_fields(p: Project | None, prefix: str) -> dict:
    v: dict = {}
    c1, c2 = st.columns(2)
    v["channel_name"] = c1.text_input("Channel name", value=p.channel_name if p else "", key=f"{prefix}name")
    v["seed_niche"] = c2.text_input("Seed niche", value=p.seed_niche if p else "",
                                    placeholder="e.g. Horror Stories, Motivasi Bisnis", key=f"{prefix}niche")
    c1, c2, c3 = st.columns(3)
    v["language"] = c1.text_input("Video language", value=p.language if p else "English", key=f"{prefix}lang")
    fmt = ["shorts", "landscape"]
    v["video_format"] = c2.selectbox("Main format (main schedule)", fmt, index=fmt.index(p.video_format) if p else 0,
                                     format_func=lambda f: "YouTube Shorts 9:16" if f == "shorts" else "Long video 16:9",
                                     key=f"{prefix}fmt")
    v["burn_captions"] = c3.checkbox("Burn-in captions", value=p.burn_captions if p else True, key=f"{prefix}cap")
    st.markdown("**📱 Shorts** (vertical, under 60 s works best)")
    c1, c2, c3 = st.columns(3)
    v["shorts_scenes"] = c1.number_input("Scenes per Short", 2, 12, p.shorts_scenes if p else 5, key=f"{prefix}ssc")
    v["shorts_seconds"] = c2.number_input("Short length (seconds)", 15, 170, p.shorts_seconds if p else 45,
                                          key=f"{prefix}slen", help="YouTube allows up to 3 minutes; 30-60 s performs best.")
    v["background_music"] = c3.checkbox("Background music (from data/music)",
                                        value=p.background_music if p else False, key=f"{prefix}music")
    st.markdown("**🖥️ Long videos** (horizontal)")
    c1, c2, _ = st.columns(3)
    v["scenes_per_video"] = c1.number_input("Scenes per long video", 2, 40, p.scenes_per_video if p else 8,
                                            key=f"{prefix}sc")
    v["target_seconds"] = c2.number_input("Long video length (seconds)", 60, 1800, p.target_seconds if p else 300,
                                          key=f"{prefix}len")
    return v


DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
CATEGORIES = {"24": "Entertainment", "22": "People & Blogs", "27": "Education", "28": "Science & Tech",
              "1": "Film & Animation", "26": "Howto & Style", "10": "Music", "20": "Gaming"}
PRIVACY = ["private", "unlisted", "public"]


def _days_picker(label: str, value: str, key: str) -> str:
    picked = st.multiselect(label, DAY_NAMES, default=[DAY_NAMES[int(d)] for d in (value or "0123456") if d.isdigit()],
                            key=key)
    return "".join(str(DAY_NAMES.index(d)) for d in DAY_NAMES if d in picked)


def schedule_fields(p: Project | None, prefix: str) -> dict:
    v: dict = {}
    st.markdown("#### 🗓️ Release schedule")
    c1, c2 = st.columns(2)
    tz = p.timezone if p else "Asia/Jakarta"
    v["timezone"] = c1.selectbox("Timezone", TIMEZONES, index=TIMEZONES.index(tz) if tz in TIMEZONES else 0,
                                 key=f"{prefix}tz")
    modes = {"immediate": "Publish as soon as the video is ready",
             "scheduled": "Schedule release on YouTube (build early, go live exactly on time)"}
    mode = p.release_mode if p and p.release_mode in modes else "immediate"
    v["release_mode"] = c2.radio("Release mode", list(modes), format_func=modes.get,
                                 index=list(modes).index(mode), key=f"{prefix}rmode")
    if v["release_mode"] == "scheduled":
        v["lead_minutes"] = st.slider("Build the video this many minutes before release", 20, 360,
                                      p.lead_minutes if p else 90, step=10, key=f"{prefix}lead",
                                      help="Leaves time for rendering and retries. YouTube then publishes it at the "
                                           "exact release time.")
    c1, c2 = st.columns(2)
    with c1:
        st.markdown("**Main format** releases")
        v["post_times"] = st.text_input("Times (24h, comma-separated)", value=p.post_times if p else "09:00",
                                        help="e.g. 09:00,15:00,21:00", key=f"{prefix}times")
        v["main_days"] = _days_picker("Days", p.main_days if p else "0123456", f"{prefix}mdays")
    with c2:
        st.markdown("**Extra Shorts** releases (optional)")
        v["shorts_post_times"] = st.text_input("Times (24h, comma-separated)", value=p.shorts_post_times if p else "",
                                               help="Always makes Shorts, e.g. 12:00,19:00", key=f"{prefix}stimes")
        v["shorts_days"] = _days_picker("Days", p.shorts_days if p else "0123456", f"{prefix}sdays")
    if p:
        from autovid.worker import upcoming_releases
        from zoneinfo import ZoneInfo
        from datetime import timezone as _utc

        nxt = upcoming_releases(p, utcnow(), 6)
        if nxt:
            zone = ZoneInfo(p.timezone or "UTC")
            st.caption("Next releases (saved settings): " + " · ".join(
                f"{t.replace(tzinfo=_utc.utc).astimezone(zone):%a %d %b %H:%M} "
                f"{'📱' if f == 'shorts' else '🖥️'}" for t, f in nxt))
    v["auto_upload"] = st.checkbox("Upload to YouTube automatically", value=p.auto_upload if p else True,
                                   key=f"{prefix}up")
    return v


def upload_fields(p: Project | None, prefix: str) -> dict:
    """Separate YouTube upload settings for Shorts and long videos."""
    st.markdown("#### 📤 Upload settings")
    out = {}
    tabs = st.tabs(["📱 Shorts", "🖥️ Long videos"])
    for tab, fmt, key in ((tabs[0], "shorts", "shorts"), (tabs[1], "landscape", "long")):
        cfg = p.upload_cfg(fmt) if p else {"privacy": "private", "category": "24", "title_prefix": "",
                                           "title_suffix": "", "description_footer": "", "extra_tags": "",
                                           "notify_subscribers": True}
        with tab:
            c1, c2, c3 = st.columns(3)
            privacy = c1.selectbox("Visibility", PRIVACY, index=PRIVACY.index(cfg["privacy"]),
                                   key=f"{prefix}{key}_priv",
                                   help="Scheduled release mode only schedules PUBLIC videos (YouTube publishes "
                                        "them at the release time). Private/unlisted videos upload directly.")
            category = c2.selectbox("Category", list(CATEGORIES), format_func=CATEGORIES.get,
                                    index=list(CATEGORIES).index(cfg["category"]) if cfg["category"] in CATEGORIES else 0,
                                    key=f"{prefix}{key}_cat")
            notify = c3.checkbox("Notify subscribers", value=bool(cfg.get("notify_subscribers", True)),
                                 key=f"{prefix}{key}_notify")
            c1, c2 = st.columns(2)
            tp = c1.text_input("Title prefix (optional)", value=cfg.get("title_prefix", ""), key=f"{prefix}{key}_tp")
            ts = c2.text_input("Title suffix (optional)", value=cfg.get("title_suffix", ""), key=f"{prefix}{key}_ts",
                               placeholder="#shorts" if key == "shorts" else "| Channel name")
            footer = st.text_area("Description footer (added to every description)",
                                  value=cfg.get("description_footer", ""), key=f"{prefix}{key}_foot", height=80,
                                  placeholder="Links, social media, disclaimer…")
            tags = st.text_input("Extra tags (comma-separated)", value=cfg.get("extra_tags", ""),
                                 key=f"{prefix}{key}_tags")
        out[key] = {"privacy": privacy, "category": category, "notify_subscribers": notify, "title_prefix": tp,
                    "title_suffix": ts, "description_footer": footer, "extra_tags": tags}
    # long-video settings also fill the legacy columns used by older code paths
    return {"upload_settings_json": json.dumps(out, ensure_ascii=False),
            "privacy_status": out["long"]["privacy"], "category_id": out["long"]["category"]}


def project_revision(p: Project) -> str:
    import hashlib

    state = {c.name: getattr(p, c.key, None) for c in Project.__table__.columns if c.key != "created_at"}
    return hashlib.md5(repr(sorted(state.items(), key=lambda kv: kv[0])).encode()).hexdigest()[:8]


SECRET_FIELDS = ("llm_api_key", "audio_api_key", "video_api_key", "video_api_secret")


def save_project(p: Project, v: dict) -> None:
    for role, rows in (v.get("_backups") or {}).items():
        p.set_backups(role, rows)
    for k, val in v.items():
        if k == "_backups":
            continue
        if k in SECRET_FIELDS:
            if val:  # empty = keep existing key
                p.set_secret(k, val)
        else:
            setattr(p, k, val)


def validate(v: dict) -> str | None:
    if not v["channel_name"].strip() or not v["seed_niche"].strip():
        return "Channel name and seed niche are required."
    try:
        json.loads(v["video_settings_json"] or "{}")
    except json.JSONDecodeError as exc:
        return f"Advanced provider settings is not valid JSON: {exc}"
    if v["shorts_seconds"] > 170:
        return "Shorts must be under 3 minutes — lower the Short length."
    from autovid.worker import parse_times

    if v["post_times"].strip() and not v.get("main_days"):
        return "Pick at least one day for the main releases."
    if v["shorts_post_times"].strip() and not v.get("shorts_days"):
        return "Pick at least one day for the Shorts releases."
    for field, label in (("post_times", "Main release times"), ("shorts_post_times", "Shorts release times")):
        raw = [t for t in v[field].replace(";", ",").split(",") if t.strip()]
        if len(parse_times(v[field])) != len(set(t.strip() for t in raw)):
            return f"{label}: use 24h times like 09:00,18:30."
    return None


def page_projects() -> None:
    st.title("📁 Projects (channels)")
    # Existing projects open first, so buyers don't type keys into the "new project" form by mistake.
    if projects():
        tab_edit, tab_new = st.tabs(["✏️ Edit / control existing project", "➕ New project"])
    else:
        tab_new, tab_edit = st.tabs(["➕ New project", "✏️ Edit / control existing project"])

    # Plain widgets (not st.form) so key fields appear as soon as a provider is picked.
    with tab_new:
        v = content_fields(None, "n_")
        v |= provider_fields(None, "n_")
        v |= schedule_fields(None, "n_")
        v |= upload_fields(None, "n_")
        if st.button("Create project", type="primary", key="create_btn"):
            err = validate(v)
            if err:
                st.error(err)
            else:
                with session_scope() as s:
                    p = Project(channel_name=v["channel_name"], seed_niche=v["seed_niche"])
                    save_project(p, v)
                    s.add(p)
                st.success("Project created. Next: connect YouTube on the **YouTube** page, then activate it.")

    with tab_edit:
        p = project_picker("edit_pick")
        if not p:
            return
        c1, c2, c2b, c3, c4 = st.columns(5)
        if c1.button("⏸️ Pause autopilot" if p.active else "▶️ Activate autopilot", type="primary"):
            if not p.active and p.auto_upload and not p.youtube_connected:
                st.error("Connect YouTube first (YouTube page), or turn off automatic upload.")
            else:
                with session_scope() as s:
                    s.get(Project, p.project_id).active = not p.active
                log(f"Autopilot {'paused' if p.active else 'activated'}", project_id=p.project_id)
                st.rerun()
        for col, fmt, label in ((c2, "shorts", "📱 Generate a Short now"), (c2b, "landscape", "🖥️ Generate long video now")):
            if col.button(label, key=f"gen_{fmt}"):
                from autovid.pipeline.runner import preflight

                problems = preflight(p)
                if problems:
                    st.error("Cannot start yet: " + " ".join(problems))
                else:
                    with session_scope() as s:
                        s.add(Job(project_id=p.project_id, status="queued", video_format=fmt))
                    log(f"Manual {'Short' if fmt == 'shorts' else 'long video'} requested from dashboard",
                        project_id=p.project_id)
                    st.success("Queued — the worker starts it within a minute. Watch the Logs page.")
        c3.metric("Status", "🟢 Active" if p.active else "⚪ Paused")
        c4.metric("YouTube", p.youtube_channel_title or "not connected")

        if st.session_state.pop("flash", None):
            st.success("✅ Saved. The form below now shows what is stored.")
        with st.container(border=True):
            # The key prefix changes whenever the saved project changes, so every widget is
            # re-filled from the database instead of keeping stale values from this browser tab.
            pre = f"e{p.project_id}_{project_revision(p)}_"
            v = content_fields(p, pre)
            v |= provider_fields(p, pre)
            v |= schedule_fields(p, pre)
            v |= upload_fields(p, pre)
            if st.button("Save changes", type="primary", key=f"{pre}save"):
                err = validate(v)
                if err:
                    st.error(err)
                else:
                    with session_scope() as s:
                        save_project(s.get(Project, p.project_id), v)
                    st.session_state.flash = "Saved."
                    st.rerun()

        with st.expander("📚 Topic history"):
            with session_scope() as s:
                ts = list(s.scalars(select(Topic).where(Topic.project_id == p.project_id).order_by(Topic.id.desc())))
            st.dataframe(pd.DataFrame([{"Topic": t.title, "Created": t.created_at} for t in ts]),
                         use_container_width=True, hide_index=True)

        with st.expander("🗑️ Danger zone"):
            if st.checkbox(f"Yes, delete '{p.channel_name}' with its topics, jobs and saved keys"):
                if st.button("Delete project permanently"):
                    with session_scope() as s:
                        s.delete(s.get(Project, p.project_id))
                    st.rerun()


def page_youtube() -> None:
    st.title("▶️ YouTube connection")
    client_raw = get_setting("google_client_config", secret=True)
    with st.expander("Step 1 — Google OAuth client (one time, shared by all projects)", expanded=not client_raw):
        st.markdown(f"""
Create an **OAuth client ID** of type **Web application** in Google Cloud Console
(full walkthrough in the README) with this **Authorized redirect URI**:

```
{OAUTH_REDIRECT_URI}
```
Then download the JSON and upload it here.""")
        up = st.file_uploader("client_secret_....json", type="json")
        if up:
            try:
                cfg = json.loads(up.read())
                if "web" not in cfg:
                    st.error("This is not a *Web application* client. Create one of type 'Web application'.")
                else:
                    set_setting("google_client_config", json.dumps(cfg), secret=True)
                    st.success("Saved.")
                    client_raw = json.dumps(cfg)
            except json.JSONDecodeError:
                st.error("Not a valid JSON file.")
        if client_raw:
            st.caption(f"✅ Client saved: {json.loads(client_raw)['web'].get('client_id', '')[:28]}…")

    st.subheader("Step 2 — Connect a channel to a project")
    p = project_picker("yt_pick")
    if not p:
        return
    st.write(f"Currently: **{p.youtube_channel_title or 'not connected'}**")
    if not client_raw:
        st.warning("Upload the OAuth client JSON in Step 1 first.")
        return
    if st.button("🔗 Create Google sign-in link", type="primary"):
        from autovid.pipeline.youtube import authorization_url

        state = secrets.token_urlsafe(24)
        set_setting(f"oauth_state:{state}", str(p.project_id))
        st.session_state.auth_url = authorization_url(json.loads(client_raw), state)
    if st.session_state.get("auth_url"):
        st.link_button("Sign in with Google and pick the channel →", st.session_state.auth_url)
        st.caption("Open it in this same browser. Choose the Google account / Brand Account that owns the channel. "
                   "You'll come back here automatically.")
    if p.youtube_connected and st.button("Disconnect YouTube"):
        with session_scope() as s:
            q = s.get(Project, p.project_id)
            q.youtube_tokens_enc, q.youtube_channel_title, q.active = None, "", False
        st.rerun()


def page_brand() -> None:
    import asyncio

    from autovid.pipeline.brand import build_brand_dna, fetch_channel_profile
    from autovid.pipeline.content import BRAND_FIELDS

    st.title("🧬 Brand DNA")
    st.caption("The channel's personality. Every topic, script, title and description is written to match it. "
               "Leave it empty to use only the seed niche.")
    p = project_picker("brand_pick")
    if not p:
        return
    dna = p.brand_dna
    rev = project_revision(p)

    with st.expander("✨ Build it automatically", expanded=not any(dna.values()) if dna else True):
        from autovid.pipeline.brand import DOC_TYPES, extract_text

        files = st.file_uploader("📎 Upload brand documents (brand book, style guide, script examples, notes)",
                                 type=DOC_TYPES, accept_multiple_files=True, key=f"bfiles_{p.project_id}",
                                 help="PDF, Word (.docx), TXT, Markdown, CSV or JSON. AI screens them and keeps "
                                      "only what matters for writing videos.")
        notes = st.text_area("Your notes or reference material (optional)", key=f"bnotes_{p.project_id}",
                             placeholder="e.g. links/titles of channels you want to sound like, your audience, "
                                         "words you always use, things to avoid…", height=110)
        keep = st.checkbox("Merge with the current Brand DNA (keep what is already right)",
                           value=bool(dna and any(dna.values())), key=f"bmerge_{p.project_id}")
        c1, c2, c3 = st.columns(3)
        from_docs = c1.button("📎 Screen documents & apply", disabled=not files, type="primary")
        from_channel = c2.button("📺 Analyse my connected channel", disabled=not p.youtube_connected,
                                 help="Reads the channel description and its latest 30 video titles.")
        from_notes = c3.button("🧠 Build from niche + my notes")
        if from_docs or from_channel or from_notes:
            key = p.get_secret("llm_api_key")
            if not key:
                st.error("Add an LLM API key to this project first (Projects page).")
            else:
                with st.spinner("Analysing and writing the Brand DNA…"):
                    try:
                        profile = None
                        if from_channel:
                            from autovid.pipeline.youtube import load_credentials

                            creds, refreshed = load_credentials(p.get_secret("youtube_tokens"))
                            if refreshed:
                                with session_scope() as s:
                                    s.get(Project, p.project_id).set_secret("youtube_tokens", refreshed)
                            profile = fetch_channel_profile(creds)
                        docs = ""
                        if from_docs and files:
                            chunks = []
                            for f in files:
                                text = extract_text(f.name, f.getvalue())
                                if text:
                                    chunks.append(f"=== {f.name} ===\n{text}")
                            docs = "\n\n".join(chunks)
                            if not docs:
                                raise RuntimeError("No readable text in the uploaded files (scanned PDFs need OCR).")
                        from autovid.pipeline.runner import usable
                        from autovid.routers.llm import LLMChain

                        new = asyncio.run(build_brand_dna(LLMChain(usable(p, "llm")), p.seed_niche,
                                                          p.language, profile, notes, docs,
                                                          dna if keep else None))
                        with session_scope() as s:
                            s.get(Project, p.project_id).brand_dna_json = json.dumps(new, ensure_ascii=False)
                        n = len(profile["videos"]) if profile else 0
                        source = (f"{len(files)} document(s)" if from_docs else
                                  f"channel + {n} videos" if profile else "niche/notes")
                        log(f"Brand DNA generated from {source}",
                            project_id=p.project_id)
                        st.session_state.flash_brand = "Brand DNA generated — review and edit it below."
                        st.rerun()
                    except Exception as exc:  # noqa: BLE001
                        st.error(f"Could not build Brand DNA: {exc}")

    if st.session_state.pop("flash_brand", None):
        st.success("✅ Brand DNA generated — review and edit it below, then save.")

    values = {}
    for k, label in BRAND_FIELDS.items():
        big = k in ("pillars", "style_rules", "avoid", "reference_titles", "positioning")
        widget = st.text_area if big else st.text_input
        kwargs = {"height": 110} if big else {}
        values[k] = widget(label, value=dna.get(k, ""), key=f"dna_{p.project_id}_{rev}_{k}", **kwargs)
    c1, c2 = st.columns([1, 3])
    if c1.button("💾 Save Brand DNA", type="primary"):
        with session_scope() as s:
            s.get(Project, p.project_id).brand_dna_json = json.dumps(values, ensure_ascii=False)
        st.session_state.flash_brand_saved = True
        st.rerun()
    if c2.button("Clear"):
        with session_scope() as s:
            s.get(Project, p.project_id).brand_dna_json = "{}"
        st.rerun()
    if st.session_state.pop("flash_brand_saved", None):
        st.success("✅ Saved. New videos follow this Brand DNA.")


def page_logs() -> None:
    st.title("📜 Processing logs")
    ps = {0: "All projects"} | {p.project_id: p.channel_name for p in projects()}
    c1, c2, c3 = st.columns([2, 1, 1])
    pid = c1.selectbox("Project", list(ps), format_func=ps.get)
    level = c2.selectbox("Level", ["ALL", "INFO", "WARN", "ERROR"])
    limit = c3.number_input("Lines", 50, 2000, 300, step=50)
    q = select(LogEntry).order_by(LogEntry.id.desc()).limit(int(limit))
    if pid:
        q = q.where(LogEntry.project_id == pid)
    if level != "ALL":
        q = q.where(LogEntry.level == level)
    with session_scope() as s:
        rows = [{"Time (UTC)": r.created_at.strftime("%m-%d %H:%M:%S"), "Level": r.level,
                 "Project": ps.get(r.project_id, "-"), "Job": r.job_id or "", "Message": r.message}
                for r in s.scalars(q)]
    st.button("🔄 Refresh")
    st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True, height=600)


def page_help() -> None:
    st.title("❓ Quick start")
    st.markdown("""
1. **Projects → New project**: channel name, niche, language, providers and API keys.
   Pick *Local test clips* + *Edge-TTS* first to test for free (you only need an LLM key).
2. **YouTube**: upload your Google OAuth client JSON once, then connect each project's channel.
3. **🧬 Brand DNA**: let AI analyse your channel (or your notes) so videos match its style.
4. **Projects → Edit / control → Generate a Short now** to test. Watch **Logs**.
5. Happy with the result? Set posting times (main + extra Shorts) and press **Activate autopilot**.

Videos upload as *private* by default — switch to *public* once you trust the output.
Full guide: README.md in the download.
""")


# ------------------------------------------------------------------ main
require_login()
handle_oauth_callback()
PAGES = {"📊 Dashboard": page_dashboard, "📁 Projects": page_projects, "🧬 Brand DNA": page_brand,
         "▶️ YouTube": page_youtube,
         "📜 Logs": page_logs, "❓ Help": page_help}
with st.sidebar:
    st.markdown(f"## 🎬 AutoVid AI Agent\n<small>v{__version__}</small>", unsafe_allow_html=True)
    choice = st.radio("Navigation", list(PAGES), label_visibility="collapsed")
PAGES[choice]()
