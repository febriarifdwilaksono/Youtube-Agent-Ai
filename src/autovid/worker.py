"""Autopilot engine (runs in the `worker` container).

Every minute:
  1. For each active project, create a queued Job for every posting slot that is due.
  2. Start queued jobs (respecting MAX_CONCURRENT_JOBS and retry back-off).
Every night: delete old MP4s, temp folders and log lines so the disk never fills up.
"""
from __future__ import annotations

import shutil
import signal
import sys
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from apscheduler.schedulers.blocking import BlockingScheduler
from sqlalchemy import delete, or_

from .config import (KEEP_LOGS_DAYS, KEEP_VIDEOS_DAYS, MAX_CONCURRENT_JOBS, MAX_JOB_ATTEMPTS,
                     MISSED_SLOT_GRACE_MINUTES, OUTPUT_DIR, SCHEDULER_TICK_SECONDS, WORK_DIR)
from .db import Job, LogEntry, Project, init_db, log, select, session_scope, set_setting, utcnow
from .pipeline.runner import run_job

pool = ThreadPoolExecutor(max_workers=MAX_CONCURRENT_JOBS, thread_name_prefix="job")
running: dict[int, Future] = {}


def parse_times(spec: str) -> list[tuple[int, int]]:
    out = []
    for part in (spec or "").replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            h, m = part.split(":")
            h, m = int(h), int(m)
            if 0 <= h < 24 and 0 <= m < 60:
                out.append((h, m))
        except ValueError:
            continue
    return sorted(set(out))


def _tz(project: Project) -> ZoneInfo:
    try:
        return ZoneInfo(project.timezone or "UTC")
    except Exception:
        return ZoneInfo("UTC")


def release_times(project: Project, start_utc: datetime, end_utc: datetime,
                  times: str, days: str) -> list[datetime]:
    """Naive-UTC release times between start and end on the allowed weekdays (0=Mon)."""
    tz = _tz(project)
    allowed = {int(d) for d in (days or "0123456") if d.isdigit()}
    a = start_utc.replace(tzinfo=timezone.utc).astimezone(tz).date()
    b = end_utc.replace(tzinfo=timezone.utc).astimezone(tz).date()
    out, day = [], a
    while day <= b:
        if day.weekday() in allowed:
            for h, m in parse_times(times):
                t = datetime(day.year, day.month, day.day, h, m, tzinfo=tz).astimezone(timezone.utc).replace(tzinfo=None)
                if start_utc <= t <= end_utc:
                    out.append(t)
        day += timedelta(days=1)
    return sorted(out)


def lead_for(project: Project) -> timedelta:
    """Scheduled mode builds the video ahead of its release time; immediate mode at release time."""
    return timedelta(minutes=max(project.lead_minutes or 0, 20)) if project.release_mode == "scheduled" else timedelta(0)


def due_slots(project: Project, now_utc: datetime, times: str | None = None, days: str | None = None) -> list[datetime]:
    """Release times whose build moment (release - lead) has come, within the grace window."""
    lead = lead_for(project)
    grace = timedelta(minutes=MISSED_SLOT_GRACE_MINUTES)
    return release_times(project, now_utc + lead - grace, now_utc + lead,
                         project.post_times if times is None else times,
                         project.main_days if days is None else days)


def upcoming_releases(project: Project, now_utc: datetime, count: int = 8) -> list[tuple[datetime, str]]:
    """Next planned releases (UTC, format) for the dashboard preview."""
    end = now_utc + timedelta(days=14)
    items = [(t, project.video_format) for t in release_times(project, now_utc, end, project.post_times, project.main_days)]
    items += [(t, "shorts") for t in release_times(project, now_utc, end, project.shorts_post_times, project.shorts_days)]
    return sorted(items)[:count]


def enqueue_due() -> None:
    now = utcnow()
    with session_scope() as s:
        for p in s.scalars(select(Project).where(Project.active.is_(True))):
            # Main schedule uses the project's format; the extra Shorts schedule always makes Shorts.
            slots = [(slot, p.video_format) for slot in due_slots(p, now)]
            slots += [(slot, "shorts") for slot in due_slots(p, now, p.shorts_post_times, p.shorts_days)]
            for slot, fmt in slots:
                exists = s.scalar(select(Job.id).where(Job.project_id == p.project_id, Job.scheduled_for == slot,
                                                       Job.video_format == fmt))
                if exists:
                    continue
                if p.auto_upload and not p.youtube_connected:
                    log("Slot due but YouTube is not connected — skipped. Connect it in the dashboard.",
                        "WARN", project_id=p.project_id)
                    s.add(Job(project_id=p.project_id, scheduled_for=slot, status="failed", video_format=fmt,
                              error="YouTube not connected", finished_at=now))
                    continue
                s.add(Job(project_id=p.project_id, scheduled_for=slot, status="queued", video_format=fmt,
                          publish_at=slot))
                log(f"Queued {'Short' if fmt == 'shorts' else 'long video'} for slot {slot:%Y-%m-%d %H:%M} UTC",
                    project_id=p.project_id)


def dispatch() -> None:
    for jid in [j for j, f in running.items() if f.done()]:
        running.pop(jid)
    free = MAX_CONCURRENT_JOBS - len(running)
    if free <= 0:
        return
    now = utcnow()
    with session_scope() as s:
        jobs = list(s.scalars(
            select(Job).where(Job.status == "queued", or_(Job.not_before.is_(None), Job.not_before <= now))
            .order_by(Job.created_at).limit(free)))
        ids = []
        for job in jobs:
            job.status, job.started_at, job.attempts = "running", now, job.attempts + 1
            job.stage = "starting"
            ids.append((job.id, job.project_id, job.attempts))
    for jid, pid, attempt in ids:
        log(f"Starting job (attempt {attempt}/{MAX_JOB_ATTEMPTS})", project_id=pid, job_id=jid)
        running[jid] = pool.submit(run_job, jid)


def tick() -> None:
    try:
        set_setting("worker_heartbeat", utcnow().isoformat())
        enqueue_due()
        dispatch()
    except Exception as exc:  # keep the scheduler alive no matter what
        log(f"Scheduler tick error: {exc}", "ERROR")


def cleanup() -> None:
    now = utcnow()
    cutoff_files = (now - timedelta(days=KEEP_VIDEOS_DAYS)).timestamp()
    removed = 0
    for f in OUTPUT_DIR.glob("*.mp4"):
        if f.stat().st_mtime < cutoff_files:
            f.unlink(missing_ok=True)
            removed += 1
    active = {f"job_{j}" for j in running}
    for d in WORK_DIR.glob("job_*"):
        if d.name not in active and d.stat().st_mtime < (now - timedelta(days=2)).timestamp():
            shutil.rmtree(d, ignore_errors=True)
    with session_scope() as s:
        s.execute(delete(LogEntry).where(LogEntry.created_at < now - timedelta(days=KEEP_LOGS_DAYS)))
    with session_scope() as s:
        s.connection().exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)")
    log(f"Nightly cleanup done ({removed} old videos removed)")


def recover_interrupted() -> None:
    """Jobs left 'running' by a crash/restart go back to the queue (their files are reused)."""
    with session_scope() as s:
        for job in s.scalars(select(Job).where(Job.status == "running")):
            job.status = "queued" if job.attempts < MAX_JOB_ATTEMPTS else "failed"
            job.error = (job.error + "\nInterrupted by restart").strip()
            log(f"Recovered interrupted job -> {job.status}", "WARN", project_id=job.project_id, job_id=job.id)


def main() -> None:
    init_db()
    recover_interrupted()
    log(f"Worker started (max {MAX_CONCURRENT_JOBS} concurrent jobs)")
    sched = BlockingScheduler(timezone="UTC", job_defaults={"coalesce": True, "max_instances": 1})
    sched.add_job(tick, "interval", seconds=SCHEDULER_TICK_SECONDS, next_run_time=datetime.now(timezone.utc))
    sched.add_job(cleanup, "cron", hour=3, minute=30)

    def stop(*_):
        log("Worker stopping…")
        sched.shutdown(wait=False)
        pool.shutdown(wait=False, cancel_futures=True)
        sys.exit(0)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    sched.start()


if __name__ == "__main__":
    main()
