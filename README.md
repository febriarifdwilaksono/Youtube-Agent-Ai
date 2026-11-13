# 🎬 AutoVid AI Agent

**Zero-touch video generation & auto-posting for YouTube.**
You give it a niche. Every day it invents a new topic, writes the script, records the voiceover, renders the scenes, edits the video and uploads it to your channel with an SEO title, description and tags.

- 🖥️ Simple web dashboard, no coding needed
- 📦 One-command install with Docker (Python and FFmpeg are already inside)
- 📺 Run many channels at once, each with its own niche, API keys and schedule
- 🔀 Choose your providers: Claude / GPT-4o-mini / Groq · Edge-TTS (free) / ElevenLabs / OpenAI · MuseAI / Kling / Luma / Hailuo / Pixabay & Pexels (free)
- ♻️ Built to run unattended for months: automatic retries, crash recovery and nightly disk cleanup

---

## Table of contents
1. [What you need](#1-what-you-need)
2. [Download from GitHub](#2-download-from-github)
3. [Start the app with Docker](#3-start-the-app-with-docker)
4. [Set up the YouTube API in Google Cloud Console](#4-set-up-the-youtube-api-in-google-cloud-console)
5. [Create your first project](#5-create-your-first-project)
6. [Turn on the autopilot](#6-turn-on-the-autopilot)
7. [Providers and API keys](#7-providers-and-api-keys)
8. [Daily operation, updates and backups](#8-daily-operation-updates-and-backups)
9. [Running on a VPS (24/7)](#9-running-on-a-vps-247)
10. [Troubleshooting](#10-troubleshooting)
11. [YouTube rules you must know](#11-youtube-rules-you-must-know)
12. [For developers: architecture](#12-for-developers-architecture)

---

## 1. What you need

| Requirement | Notes |
|---|---|
| A computer or VPS that stays on | Windows 10/11, macOS or Linux. 4 GB RAM and 10 GB of free disk space are enough. |
| **Docker Desktop** (Windows/macOS) or **Docker Engine** (Linux) | Free: https://www.docker.com/products/docker-desktop |
| A Google account that owns a YouTube channel | Used for uploading |
| At least one **LLM API key** | Anthropic, OpenAI or Groq (Groq has a free tier) |
| *(optional)* Voice and video API keys | You can start 100% free with Edge-TTS plus Pixabay or Local clips |

> **Windows users:** during Docker Desktop setup, keep **"Use WSL 2"** ticked. Restart your PC after installing.

---

## 2. Download from GitHub

**Option A, no Git needed:**
1. Open the repository page on GitHub → **Releases** (right side) → download the latest `Source code (zip)`.
2. Unzip it somewhere simple, for example `C:\AutoVid` or `~/AutoVid`.

**Option B, with Git:**
```bash
git clone https://github.com/febriarifdwilaksono/Youtube-Agent-Ai.git
cd Youtube-Agent-Ai
```

---

## 3. Start the app with Docker

Open a terminal **inside the unzipped folder**:
- Windows: open the folder in File Explorer → click the address bar → type `powershell` → press Enter.
- macOS/Linux: open Terminal and `cd` into the folder.

**Step 1: create your settings file** (one time only):
```bash
cp .env.example .env
```
(On Windows PowerShell use `copy .env.example .env`.) The defaults work. If others can reach your machine, set `DASHBOARD_PASSWORD` in `.env`.

**Step 2: build and start:**
```bash
docker compose up -d --build
```
The first build takes 3–8 minutes. On older Docker versions the command is `docker-compose up -d --build`.

**Step 3: open the dashboard:** http://localhost:8501

Two containers are now running:
- `autovid-dashboard`: the web dashboard
- `autovid-worker`: the autopilot engine that creates and uploads videos

Both restart on their own after a reboot, as long as Docker Desktop starts with your computer (Docker Desktop → Settings → General → *Start Docker Desktop when you sign in*).

All your data (database, encrypted keys, videos) lives in the `data/` folder next to `docker-compose.yml`.

**Without Docker (Windows):** if you already have Python 3.11+ and FFmpeg installed, double-click `start-windows.bat`. It installs everything on first run and opens the dashboard.

---

## 4. Set up the YouTube API in Google Cloud Console

This takes about 10 minutes and you only do it once. One Google Cloud project can serve all your channels.

### 4.1 Create a project and enable the API
1. Go to https://console.cloud.google.com/ and sign in.
2. Use the project picker at the top → **New Project** → name it `AutoVid` → **Create** → select it.
3. Menu ☰ → **APIs & Services → Library** → search **"YouTube Data API v3"** → **Enable**.

### 4.2 Configure the OAuth consent screen
1. ☰ → **APIs & Services → OAuth consent screen** (newer consoles call it **Google Auth Platform → Branding / Audience**).
2. User type: **External** → Create.
3. App name `AutoVid`, your email as the support and developer contact → Save.
4. **Scopes / Data access** → *Add or remove scopes* → add:
   - `.../auth/youtube.upload`
   - `.../auth/youtube.readonly`
5. **Test users / Audience** → add the Google account(s) that own your channel(s).
6. ⚠️ **Important for long-term autopilot:** under **Publishing status**, click **Publish app → In production**.
   While the app stays in *Testing*, Google **expires your login every 7 days** and uploads stop.
   You do **not** need Google's verification for personal use. You will see an "unverified app" warning when you connect; click **Advanced → Go to AutoVid (unsafe)**. That warning is normal for your own private app.

### 4.3 Create the OAuth client
1. ☰ → **APIs & Services → Credentials → + Create credentials → OAuth client ID**.
2. Application type: **Web application** (not "Desktop").
3. Under **Authorized redirect URIs** add exactly:
   ```
   http://localhost:8501
   ```
4. **Create** → **Download JSON**.

### 4.4 Connect inside the dashboard
1. Dashboard → **▶️ YouTube** → *Step 1* → upload the JSON file.
2. *Step 2* → choose a project → **Create Google sign-in link** → sign in → choose the channel (or Brand Account).
3. You come back to the dashboard and see "✅ YouTube channel connected".

### 4.5 Quota and public uploads, please read
- **Quota:** each Google Cloud project gets 10,000 units per day, and one upload costs about 1,600. That is **about 6 uploads per day per Cloud project**, shared across every channel that uses it. For more, create another Cloud project with its own OAuth client, or request a quota increase.
- **Public visibility:** YouTube locks videos uploaded by *unaudited* API projects to **private**. To publish **public** videos automatically, submit the free **YouTube API Services Audit** form (search "YouTube API audit and quota extension form"). Until approval, keep privacy set to *private* and switch videos to public by hand in YouTube Studio.

---

## 5. Create your first project

Dashboard → **📁 Projects → ➕ New project**

| Field | Example | Tip |
|---|---|---|
| Channel name | `Midnight Tales` | Only a label |
| Seed niche | `Horror Stories` / `Motivasi Bisnis` | The more specific, the better the topics |
| Video language | `English` / `Indonesian` | The script, title and description use this language |
| Format | Shorts 9:16 | Shorts must be under 3 minutes |
| Scenes per video | 6 | Each scene is one AI clip, so more scenes cost more |
| LLM provider + key | Groq + free key | Writes the topic, script and SEO |
| Voice | Edge-TTS · `en-US-GuyNeural` | Free. For Indonesian try `id-ID-ArdiNeural` |
| Video | **Local test clips** | Free placeholder for your first test |

Click **Create project**.

**Test run:** **✏️ Edit / control** → **🎬 Generate a video now**, then open **📜 Logs**. You will see each stage: topic → script → scenes → stitch → upload. A finished test video appears in `data/output/` and, if YouTube is connected, as a private video on your channel.

When the test looks good, switch the video provider to a real one (MuseAI, Kling, Luma, Hailuo or Pexels), enter its key and **Save changes**.

---

## 6. Turn on the autopilot

1. In **Edit / control**, set **Posting times**, for example `09:00,18:00` (two videos per day), and your **Timezone**.
2. Press **▶️ Activate autopilot**.

From then on, the worker:
- creates a job at every posting time,
- asks the LLM for a **new topic** that does not repeat any past topic of that channel,
- writes the script, then renders voice and scenes **in parallel**,
- stitches everything with crossfades, captions and optional music,
- uploads it with an SEO title, description, tags and the AI-content disclosure.

If a step fails (API outage, quota limit), the job **retries automatically**: up to 3 attempts, 30 and 60 minutes apart, reusing the parts that already finished. You never pay twice for the same render.
If the computer was off at posting time, that slot is skipped when the app comes back, so you don't get a burst of videos.

**Background music (optional):** put royalty-free `.mp3` files in `data/music/` and tick *Background music*. Use only music you have the rights to.

### Shorts and long videos
Every project can make **YouTube Shorts** (9:16), **long videos** (16:9) or both:
- **Main format + Main posting times**: the project's regular schedule.
- **Extra Shorts posting times**: always produce Shorts, so one channel can post long videos and Shorts side by side.
- Shorts get their own length/scene settings, a Shorts-style script (hook in the first 2 seconds, one idea, loopable ending), big 3-word captions and `#Shorts`.
- Use **📱 Generate a Short now** or **🖥️ Generate long video now** to test each format.

### 🗓️ Release schedule
- Pick the **timezone**, **times** and **days of the week** separately for the main format and for extra Shorts.
- **Release mode**:
  - *Publish as soon as the video is ready*: the video is made and uploaded at the release time.
  - *Schedule release on YouTube*: the video is made earlier (lead time, default 90 minutes) and uploaded as private with a YouTube release time, so it goes live exactly on schedule. YouTube only schedules **public** releases, so this applies to formats whose visibility is Public.
- The dashboard previews the next releases.

### 📤 Upload settings (separate for Shorts and long videos)
Visibility, category, notify subscribers, title prefix/suffix, a description footer added to every video and extra tags.

### 🧬 Brand DNA
Open **🧬 Brand DNA** to give each channel its own personality: positioning, audience, tone, content pillars, style rules, things to avoid, title style, reference titles, signature lines and fixed hashtags.
- **📺 Analyse my connected channel** reads the channel description and its latest 30 video titles and writes the Brand DNA for you.
- **🧠 Build from niche + my notes** works for brand-new channels: paste reference titles or notes about channels you want to sound like.
- **📎 Upload brand documents** (PDF, Word, TXT, Markdown, CSV, JSON): a brand book, style guide or example scripts. AI screens them, keeps what matters for writing videos (ignores prices, contacts, legal text) and merges it into the current Brand DNA.
- Review, edit and **Save**. Every new topic, script, title and description follows it. AutoVid's honesty rules always win: it never presents invented stories as real.

---

## 7. Providers and API keys

Keys are saved **per project** and **encrypted** in the database. Each channel can use different accounts.

| Role | Provider | Where to get a key | Cost guide |
|---|---|---|---|
| LLM | Anthropic Claude (Haiku) | console.anthropic.com | very low |
| LLM | OpenAI GPT-4o-mini | platform.openai.com | very low |
| LLM | Groq (gpt-oss-120b) | console.groq.com | free tier |
| Voice | Edge-TTS | no key needed | free |
| Voice | ElevenLabs | elevenlabs.io → Profile → API key | paid, best quality |
| Voice | OpenAI TTS | platform.openai.com | low |
| Video | **MuApi** (Wan, Seedance, Kling, Hailuo, Veo 3, Runway, PixVerse, Vidu…) | muapi.ai/access-keys | per clip, depends on model |
| Video | Custom video API | any submit-and-poll API | see below |
| Video | Kling AI | Kling developer console (Access Key + Secret Key) | per clip |
| Video | Luma Dream Machine | lumalabs.ai/api | per clip |
| Video | Hailuo (MiniMax) | MiniMax platform | per clip |
| Video | Pixabay stock | log in at pixabay.com → pixabay.com/api/docs | free |
| Video | Pexels stock | pexels.com/api (new keys paused by Pexels in 2026) | free |
| Video | Local test clips | none | free (placeholder only) |

**Model names** can be edited per project (*Model name* field). When a provider retires a model, type the new name. No update is needed.

**MuApi:** pick the video model in the **Video model** dropdown (or type any model slug from muapi.ai). Backups can use a different MuApi model.

**Custom video API:** any other submit-and-poll video service can be wired through a configurable adapter. Open the project → *Advanced provider settings (JSON)* and fill in the values from your MuseAI API documentation, for example:
```json
{
  "max_parallel": 3,
  "clip_seconds": 5,
  "base_url": "https://<museai-api-host>/v1",
  "create_path": "/video/generate",
  "status_path": "/video/tasks/{id}",
  "id_field": "id",
  "status_field": "status",
  "url_field": "video_url"
}
```
Nested fields use dots, for example `data.task_id` or `data.videos.0.url`. The same adapter works with any other submit-and-poll video API.

**Other advanced settings:** `max_parallel` (scenes rendered at once, default 3), `clip_seconds` (5 or 10), `model` (Kling, Luma or Hailuo model name), `timeout_seconds` (default 1200).

---

### 🔁 Backup APIs (never run out)
In **Projects → 🔁 Backup APIs** add up to 3 backups each for the script writer, the voice and the video source (several free Groq keys, a second OpenAI key, Edge-TTS as a free voice backup, Pixabay as a free footage backup…).
- When an API fails (credits/quota used up, invalid key, outage) the next one takes over automatically.
- One video keeps **one narrator**: if the voice API fails, the backup re-records the whole video.
- After a video source fails over, the backup stays the source for the rest of that video, so the clips look consistent.

### 🎙️ Human-sounding voices
- **ElevenLabs** sounds the most human and is recommended; **OpenAI TTS** gets acting directions from your Brand DNA tone; **Edge-TTS** is free.
- Pick a voice by name and press **▶️ Preview this voice** to hear a sample before saving.
- Scripts are written for the ear (everyday spoken language, short sentences, natural pauses).

### 🎯 Niche accuracy
Every new topic is scored 0–10 for fit with the seed niche; ideas below 7 are rejected and replaced. Scripts are niche-locked: every scene, visual and stock keyword must clearly belong to the niche.

---

## 8. Daily operation, updates and backups

| Task | Command / place |
|---|---|
| See what's happening | Dashboard → 📊 Dashboard and 📜 Logs |
| Engine logs | `docker compose logs -f worker` |
| Stop everything | `docker compose down` |
| Start again | `docker compose up -d` |
| Update to a new release | Download the new release, copy your `data/` folder and `.env` into it, then run `docker compose up -d --build` |
| Back up | Copy the whole `data/` folder **and** `.env` |

> 🔑 **Back up `data/.secret.key`.** It decrypts your saved API keys and YouTube logins. If you lose it, you must re-enter all keys and reconnect your channels.

The worker cleans up on its own every night: finished MP4s older than `KEEP_VIDEOS_DAYS` (default 3), leftover temporary files and logs older than `KEEP_LOGS_DAYS` are deleted.

---

## 9. Running on a VPS (24/7)

Any Ubuntu VPS with 2 vCPU and 4 GB RAM works.
```bash
curl -fsSL https://get.docker.com | sh
git clone https://github.com/febriarifdwilaksono/Youtube-Agent-Ai.git && cd Youtube-Agent-Ai
cp .env.example .env && nano .env      # set DASHBOARD_PASSWORD
docker compose up -d --build
```
For safety the dashboard only listens on the server's localhost. Open it from your own PC through an SSH tunnel:
```bash
ssh -L 8501:localhost:8501 user@your-server-ip
```
Then browse to http://localhost:8501 on your PC. Because of the tunnel, the Google redirect URI `http://localhost:8501` keeps working.

---

## 10. Troubleshooting

| Symptom | Fix |
|---|---|
| Dashboard shows **Autopilot engine: Offline** | `docker compose up -d`, then check `docker compose logs worker` |
| `redirect_uri_mismatch` when connecting YouTube | The OAuth client must be **Web application** with redirect URI exactly `http://localhost:8501` (no trailing slash difference, same port) |
| "Access blocked: app has not completed verification" | Add your Google account as a **Test user**, or publish the app (section 4.2) |
| Uploads stop after about 7 days | OAuth app still in *Testing*. Publish it to *In production*, then reconnect the channel |
| `quotaExceeded` in logs | Daily YouTube quota used up. The job retries later. Use fewer posts per day or add another Cloud project |
| Videos stay private | Expected until your API project passes the YouTube audit (section 4.5) |
| `No LLM API key set` | Enter the key in the project and press **Save changes** |
| `Custom video API base URL not configured` | Fill in the *Advanced provider settings* (section 7) |
| Edge-TTS fails with `403` / handshake error | Microsoft changed its free endpoint. In `requirements.txt`, raise `edge-tts` to the newest version, then run `docker compose up -d --build` (or switch the project to ElevenLabs or OpenAI voice) |
| Port 8501 already in use | In `docker-compose.yml`, change `127.0.0.1:8501:8501` to `127.0.0.1:8502:8501`, then also change `OAUTH_REDIRECT_URI` in `.env` and the Google redirect URI to `http://localhost:8502` |

---

## 11. YouTube rules you must know

Automation does not exempt a channel from YouTube's policies. To keep your channels safe and monetizable:
- **AI disclosure:** every upload is marked as containing realistic altered/synthetic media (`containsSyntheticMedia`). Leave this on.
- **Repetitive / mass-produced content:** YouTube's monetization policy penalizes channels that publish near-identical, low-effort videos. Use specific niches, good voices and real video providers, and check your output regularly.
- **Copyright:** use only music and footage you have rights to (Pexels clips are free to use; read the Pexels license).
- **Posting volume:** start with 1–2 videos per day per channel.

---

## 12. For developers: architecture

### Directory structure
```
Youtube-Agent-Ai/
├── docker-compose.yml          # dashboard + worker services, shared ./data volume
├── docker/
│   └── Dockerfile              # python:3.12-slim + FFmpeg + fonts
├── .env.example                # runtime settings (copied to .env)
├── .streamlit/config.toml      # Streamlit server/theme config
├── requirements.txt
├── ui/
│   └── app.py                  # Streamlit buyer dashboard (projects, keys, OAuth, logs)
├── src/autovid/
│   ├── config.py               # env-driven settings, data paths
│   ├── security.py             # Fernet encryption for keys/tokens
│   ├── db.py                   # SQLAlchemy models: Project, Topic, Job, LogEntry, Setting
│   ├── worker.py               # APScheduler autopilot: slot queueing, dispatch, cleanup
│   ├── routers/
│   │   ├── llm.py              # Anthropic / OpenAI / Groq → JSON
│   │   ├── voice.py            # Edge-TTS / ElevenLabs / OpenAI TTS → MP3
│   │   └── video.py            # MuseAI / Kling / Luma / Hailuo / Pexels / Local, async polling
│   └── pipeline/
│       ├── content.py          # self-prompting topics (dedup) + script & SEO
│       ├── ffmpeg.py           # normalize, crossfade, captions, music mix
│       ├── youtube.py          # OAuth web flow + resumable upload
│       └── runner.py           # checkpointed job orchestrator
└── data/                       # created at runtime (DB, secret key, output, music)
```

### Flow
```
 Streamlit UI ──writes──▶ SQLite (WAL) ◀──reads/writes── Worker (APScheduler, every 60 s)
                                                           │
                         due slot / "Generate now" ─▶ Job(queued)
                                                           │  ThreadPool (MAX_CONCURRENT_JOBS)
                                                           ▼
   topic (LLM, dedup vs. history) → script+SEO (LLM, JSON)
        → asyncio.gather( voice per scene ‖ video per scene [submit → poll → download] )
        → FFmpeg: normalize → xfade chain synced to narration → captions → music → MP4
        → YouTube Data API v3 resumable upload → Job(done) → cleanup
```

### Design notes
- **Isolation:** every key, token, topic and job row is scoped to a `Project_ID`.
- **Checkpointing:** the script is stored on the job. Scene files are kept in `data/work/job_<id>/` until success, so retries skip finished steps.
- **Sync:** each scene clip lasts exactly as long as its narration (plus crossfade overlap), so picture and voice never drift.
- **Adding a provider:** write an `async def name(prompt, out, ctx)` in `routers/video.py` (or the voice/LLM equivalent) and register it in the provider dict. It appears in the UI dropdown automatically.
- **Local development without Docker:** `pip install -r requirements.txt`, install FFmpeg, then run `streamlit run ui/app.py` and, in a second terminal, `PYTHONPATH=src python -m autovid.worker`.

---

*AutoVid AI Agent. Licensed for use by the purchaser. Redistribution or resale of the source code is not permitted without written permission.*
