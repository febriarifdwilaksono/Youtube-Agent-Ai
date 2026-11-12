"""SQLite schema (SQLAlchemy 2.0). Every row that matters is scoped to a Project."""
from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterator

from sqlalchemy import (
    Boolean, DateTime, ForeignKey, Integer, String, Text, create_engine, event, select,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker

from .config import DB_PATH
from .security import decrypt, encrypt


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)  # stored as naive UTC


class Base(DeclarativeBase):
    pass


class Project(Base):
    """One YouTube channel with its own niche, providers, keys and schedule."""

    __tablename__ = "projects"

    project_id: Mapped[int] = mapped_column("Project_ID", Integer, primary_key=True)
    channel_name: Mapped[str] = mapped_column("Channel_Name", String(120))
    seed_niche: Mapped[str] = mapped_column("Seed_Niche", String(255))
    language: Mapped[str] = mapped_column(String(40), default="English")
    active: Mapped[bool] = mapped_column(Boolean, default=False)

    # Provider choices
    llm_provider: Mapped[str] = mapped_column(String(30), default="anthropic")
    llm_model: Mapped[str] = mapped_column(String(80), default="")
    voice_provider: Mapped[str] = mapped_column(String(30), default="edge")
    voice_name: Mapped[str] = mapped_column(String(80), default="en-US-GuyNeural")
    voice_style: Mapped[str] = mapped_column(String(20), default="natural")  # routers.voice.VOICE_STYLES key
    video_provider: Mapped[str] = mapped_column(String(30), default="local")
    video_settings_json: Mapped[str] = mapped_column(Text, default="{}")  # provider extras

    # Encrypted API keys, isolated per project
    llm_api_key_enc: Mapped[str | None] = mapped_column("LLM_API_Key", Text, nullable=True)
    video_api_key_enc: Mapped[str | None] = mapped_column("Video_API_Key", Text, nullable=True)
    video_api_secret_enc: Mapped[str | None] = mapped_column(Text, nullable=True)  # Kling secret
    audio_api_key_enc: Mapped[str | None] = mapped_column("Audio_API_Key", Text, nullable=True)
    youtube_tokens_enc: Mapped[str | None] = mapped_column("YouTube_OAuth_Tokens", Text, nullable=True)
    youtube_channel_title: Mapped[str] = mapped_column(String(200), default="")

    # Output & schedule
    # Main schedule format. Long videos use scenes_per_video/target_seconds,
    # Shorts use shorts_scenes/shorts_seconds — whichever schedule they come from.
    video_format: Mapped[str] = mapped_column(String(10), default="shorts")  # shorts | landscape
    scenes_per_video: Mapped[int] = mapped_column(Integer, default=8)
    target_seconds: Mapped[int] = mapped_column(Integer, default=300)
    shorts_scenes: Mapped[int] = mapped_column(Integer, default=5)
    shorts_seconds: Mapped[int] = mapped_column(Integer, default=45)
    shorts_post_times: Mapped[str] = mapped_column(String(200), default="")  # extra Shorts slots
    brand_dna_json: Mapped[str] = mapped_column(Text, default="{}")
    upload_settings_json: Mapped[str] = mapped_column(Text, default="{}")  # {"shorts": {...}, "long": {...}}
    # Backup APIs per role, tried in order when the primary fails (quota, invalid key, outage).
    # {"llm": [{"provider","model","key_enc"}], "voice": [{"provider","voice","key_enc"}],
    #  "video": [{"provider","key_enc","secret_enc"}]}  — keys encrypted like the primary keys.
    backups_json: Mapped[str] = mapped_column(Text, default="{}")
    main_days: Mapped[str] = mapped_column(String(7), default="0123456")    # 0=Mon … 6=Sun
    shorts_days: Mapped[str] = mapped_column(String(7), default="0123456")
    release_mode: Mapped[str] = mapped_column(String(12), default="immediate")  # immediate | scheduled
    lead_minutes: Mapped[int] = mapped_column(Integer, default=90)
    burn_captions: Mapped[bool] = mapped_column(Boolean, default=True)
    background_music: Mapped[bool] = mapped_column(Boolean, default=False)
    post_times: Mapped[str] = mapped_column(String(200), default="09:00")  # "09:00,18:00"
    timezone: Mapped[str] = mapped_column(String(60), default="UTC")
    privacy_status: Mapped[str] = mapped_column(String(10), default="private")
    category_id: Mapped[str] = mapped_column(String(4), default="24")  # 24 = Entertainment
    auto_upload: Mapped[bool] = mapped_column(Boolean, default=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    topics: Mapped[list["Topic"]] = relationship(back_populates="project", cascade="all, delete-orphan")
    jobs: Mapped[list["Job"]] = relationship(back_populates="project", cascade="all, delete-orphan")

    # --- encrypted field helpers -------------------------------------------------
    def get_secret(self, field: str) -> str:
        return decrypt(getattr(self, f"{field}_enc"))

    def set_secret(self, field: str, value: str | None) -> None:
        setattr(self, f"{field}_enc", encrypt(value.strip()) if value else None)

    # --- backup API chains ------------------------------------------------------
    def backups(self, role: str) -> list[dict]:
        """Decrypted backup entries for a role ('llm', 'voice', 'video')."""
        try:
            raw = json.loads(self.backups_json or "{}").get(role, [])
        except json.JSONDecodeError:
            raw = []
        out = []
        for e in raw:
            d = {k: v for k, v in e.items() if not k.endswith("_enc")}
            d["key"] = decrypt(e.get("key_enc"))
            d["secret"] = decrypt(e.get("secret_enc"))
            if d.get("provider"):
                out.append(d)
        return out

    def set_backups(self, role: str, entries: list[dict]) -> None:
        """Store backup entries; an empty 'key' keeps the previously saved key at that position."""
        try:
            data = json.loads(self.backups_json or "{}")
        except json.JSONDecodeError:
            data = {}
        old = data.get(role, [])
        stored = []
        for i, e in enumerate(entries):
            if not e.get("provider"):
                continue
            prev = old[i] if i < len(old) and old[i].get("provider") == e["provider"] else {}
            item = {k: v for k, v in e.items() if k not in ("key", "secret")}
            item["key_enc"] = encrypt(e["key"].strip()) if e.get("key") else prev.get("key_enc")
            item["secret_enc"] = encrypt(e["secret"].strip()) if e.get("secret") else prev.get("secret_enc")
            stored.append(item)
        data[role] = stored
        self.backups_json = json.dumps(data)

    def chain(self, role: str) -> list[dict]:
        """Primary + backups, in the order they are tried."""
        if role == "llm":
            first = {"provider": self.llm_provider, "model": self.llm_model, "key": self.get_secret("llm_api_key")}
        elif role == "voice":
            first = {"provider": self.voice_provider, "voice": self.voice_name, "key": self.get_secret("audio_api_key")}
        else:
            first = {"provider": self.video_provider, "key": self.get_secret("video_api_key"),
                     "secret": self.get_secret("video_api_secret")}
        return [first] + self.backups(role)

    @property
    def video_settings(self) -> dict:
        try:
            return json.loads(self.video_settings_json or "{}")
        except json.JSONDecodeError:
            return {}

    @property
    def brand_dna(self) -> dict:
        try:
            return json.loads(self.brand_dna_json or "{}")
        except json.JSONDecodeError:
            return {}

    def upload_cfg(self, fmt: str) -> dict:
        """Upload settings for a format, with sensible defaults."""
        try:
            all_cfg = json.loads(self.upload_settings_json or "{}")
        except json.JSONDecodeError:
            all_cfg = {}
        key = "shorts" if fmt == "shorts" else "long"
        base = {"privacy": self.privacy_status or "private", "category": self.category_id or "24",
                "title_prefix": "", "title_suffix": "", "description_footer": "", "extra_tags": "",
                "notify_subscribers": True}
        base.update({k: v for k, v in (all_cfg.get(key) or {}).items() if v is not None})
        return base

    def length_for(self, fmt: str) -> tuple[int, int]:
        """(scenes, seconds) for a video format."""
        if fmt == "shorts":
            return self.shorts_scenes or 5, self.shorts_seconds or 45
        return self.scenes_per_video or 8, self.target_seconds or 300

    @property
    def youtube_connected(self) -> bool:
        return bool(self.youtube_tokens_enc)


class Topic(Base):
    __tablename__ = "topics"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.Project_ID", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(300))
    angle: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    project: Mapped[Project] = relationship(back_populates="topics")


class Job(Base):
    """One video run: queued -> running -> done | failed."""

    __tablename__ = "jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.Project_ID", ondelete="CASCADE"), index=True)
    topic_id: Mapped[int | None] = mapped_column(ForeignKey("topics.id", ondelete="SET NULL"), nullable=True)
    status: Mapped[str] = mapped_column(String(12), default="queued", index=True)
    stage: Mapped[str] = mapped_column(String(40), default="")
    scheduled_for: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)  # slot (UTC)
    not_before: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)     # retry backoff
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    script_json: Mapped[str] = mapped_column(Text, default="")
    video_title: Mapped[str] = mapped_column(String(200), default="")
    output_path: Mapped[str] = mapped_column(String(500), default="")
    youtube_video_id: Mapped[str] = mapped_column(String(40), default="")
    video_format: Mapped[str] = mapped_column(String(10), default="")  # "" = project's main format
    publish_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)  # planned release (UTC)
    error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    project: Mapped[Project] = relationship(back_populates="jobs")


class LogEntry(Base):
    __tablename__ = "logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    job_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    level: Mapped[str] = mapped_column(String(10), default="INFO")
    message: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class Setting(Base):
    """Global key/value store (Google OAuth client, pending OAuth states, heartbeat)."""

    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(120), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")


# --- engine / session ----------------------------------------------------------------
engine = create_engine(
    f"sqlite:///{DB_PATH}",
    connect_args={"check_same_thread": False, "timeout": 30},
    pool_pre_ping=True,
)


@event.listens_for(engine, "connect")
def _sqlite_pragmas(dbapi_conn, _):
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA journal_mode=WAL")      # dashboard + worker read/write concurrently
    cur.execute("PRAGMA busy_timeout=30000")
    cur.execute("PRAGMA foreign_keys=ON")
    cur.close()


SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def init_db() -> None:
    Base.metadata.create_all(engine)
    _add_missing_columns()


def _add_missing_columns() -> None:
    """Tiny auto-migration: new releases add columns, existing buyer databases get them
    on the next start without losing data (SQLite create_all never alters tables)."""
    from sqlalchemy import inspect, text

    insp = inspect(engine)
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            existing = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name in existing:
                    continue
                ddl_type = col.type.compile(dialect=engine.dialect)
                default = col.default.arg if col.default is not None and not callable(col.default.arg) else None
                sql = f'ALTER TABLE {table.name} ADD COLUMN "{col.name}" {ddl_type}'
                if default is not None:
                    lit = int(default) if isinstance(default, bool) else default
                    sql += f" DEFAULT {lit!r}" if isinstance(lit, str) else f" DEFAULT {lit}"
                conn.execute(text(sql))


@contextmanager
def session_scope() -> Iterator:
    s = SessionLocal()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def get_setting(key: str, default: str = "", secret: bool = False) -> str:
    with session_scope() as s:
        row = s.get(Setting, key)
        if not row:
            return default
        return decrypt(row.value) if secret else row.value


def set_setting(key: str, value: str, secret: bool = False) -> None:
    with session_scope() as s:
        row = s.get(Setting, key) or Setting(key=key)
        row.value = encrypt(value) if secret else value
        s.merge(row)


def delete_setting(key: str) -> None:
    with session_scope() as s:
        row = s.get(Setting, key)
        if row:
            s.delete(row)


def log(message: str, level: str = "INFO", project_id: int | None = None, job_id: int | None = None) -> None:
    """Write a log line to the DB (shown in the dashboard) and to stdout (docker logs)."""
    print(f"[{utcnow():%Y-%m-%d %H:%M:%S}] {level:<5} p={project_id} j={job_id} {message}", flush=True)
    try:
        with session_scope() as s:
            s.add(LogEntry(project_id=project_id, job_id=job_id, level=level, message=message[:4000]))
    except Exception as exc:  # never let logging crash the pipeline
        print(f"log write failed: {exc}", flush=True)


__all__ = [
    "Project", "Topic", "Job", "LogEntry", "Setting", "init_db", "session_scope",
    "get_setting", "set_setting", "delete_setting", "log", "utcnow", "select",
]
