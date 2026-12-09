"""SQLite tracker: one row per job, with its status, score and where the drafts live.

Status flow:  new -> scored -> drafted -> applied
                        \\-> skipped (low score, or you skipped it)
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict
from datetime import date, datetime, timezone
from pathlib import Path

from .sources import Job

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY, source TEXT, company TEXT, company_name TEXT, title TEXT,
    location TEXT, remote INTEGER, url TEXT, apply_url TEXT, description TEXT, posted_at TEXT,
    fetched_at TEXT, status TEXT NOT NULL DEFAULT 'new',
    score INTEGER, verdict TEXT, score_detail TEXT, materials_dir TEXT, applied_at TEXT, note TEXT
)
"""
# Workday postings already read, so later runs stop at the first page of familiar ones.
# `search` records which title filter was in force: change the titles and the memory is cleared.
SEEN_SCHEMA = "CREATE TABLE IF NOT EXISTS workday_seen (site TEXT, path TEXT, search TEXT, PRIMARY KEY (site, path))"
# Where to continue on a Workday site whose last read was cut short by its rate limit.
RESUME_SCHEMA = "CREATE TABLE IF NOT EXISTS workday_resume (site TEXT PRIMARY KEY, offset INTEGER, search TEXT)"
JOB_FIELDS = ("source", "company", "company_name", "title", "location", "remote",
              "url", "apply_url", "description", "posted_at")


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.execute(SCHEMA)
        self.db.execute(SEEN_SCHEMA)
        self.db.execute(RESUME_SCHEMA)
        self.db.commit()

    def workday_progress(self, search_key: str) -> tuple[dict[str, set[str]], dict[str, int]]:
        """(site -> paths already read, site -> where a paused read should continue).

        Both belong to one title filter: change the titles and they are forgotten.
        """
        for table in ("workday_seen", "workday_resume"):
            self.db.execute(f"DELETE FROM {table} WHERE search != ?", (search_key,))
        self.db.commit()
        seen: dict[str, set[str]] = {}
        for site, path in self.db.execute("SELECT site, path FROM workday_seen"):
            seen.setdefault(site, set()).add(path)
        return seen, dict(self.db.execute("SELECT site, offset FROM workday_resume").fetchall())

    def save_workday_progress(self, site: str, paths: list[str], resume: int | None, search_key: str) -> None:
        self.db.executemany("INSERT OR IGNORE INTO workday_seen VALUES (?, ?, ?)",
                            [(site, path, search_key) for path in paths])
        self.db.execute("DELETE FROM workday_resume WHERE site = ?", (site,))
        if resume is not None:
            self.db.execute("INSERT INTO workday_resume VALUES (?, ?, ?)", (site, resume, search_key))
        self.db.commit()

    def add_jobs(self, jobs: list[Job]) -> tuple[int, int]:
        """Insert new jobs; refresh the posting text of known ones without touching their status.

        A company often posts one role several times (once per office). Only the first copy is
        tracked, so you are never queued to apply to the same role twice. Returns (added, duplicates).
        """
        added = duplicates = 0
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        for job in jobs:
            row = asdict(job) | {"remote": int(job.remote), "fetched_at": now}
            if self.db.execute("SELECT 1 FROM jobs WHERE id = ?", (job.id,)).fetchone():
                sets = ", ".join(f"{f} = :{f}" for f in JOB_FIELDS)
                self.db.execute(f"UPDATE jobs SET {sets} WHERE id = :id", row)
            elif job.source != "link" and self.db.execute(
                    "SELECT 1 FROM jobs WHERE source = ? AND company = ? AND lower(title) = lower(?)",
                    (job.source, job.company, job.title)).fetchone():
                duplicates += 1
            else:
                cols = ("id",) + JOB_FIELDS + ("fetched_at",)
                self.db.execute(f"INSERT INTO jobs ({', '.join(cols)}) VALUES ({', '.join(':' + c for c in cols)})", row)
                added += 1
        self.db.commit()
        return added, duplicates

    def add_link(self, job: Job, score: int | None = None, verdict: str = "Added by you from a link."):
        """Track a job given by its link and put it in the apply queue, unless it is already further along."""
        self.add_jobs([job])
        self.db.execute("UPDATE jobs SET status = 'scored', score = ?, verdict = ? WHERE id = ? AND status = 'new'",
                        (score, verdict, job.id))
        self.db.commit()
        return self.db.execute("SELECT * FROM jobs WHERE id = ?", (job.id,)).fetchone()

    def by_status(self, *statuses: str) -> list[sqlite3.Row]:
        marks = ", ".join("?" * len(statuses))
        return self.db.execute(
            f"SELECT * FROM jobs WHERE status IN ({marks}) ORDER BY score DESC, posted_at DESC, id", statuses
        ).fetchall()

    def all(self) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM jobs ORDER BY score DESC, posted_at DESC, id").fetchall()

    def find(self, fragment: str) -> list[sqlite3.Row]:
        """Look a job up by full id or by any unique-enough part of it."""
        return self.db.execute("SELECT * FROM jobs WHERE id = ? OR id LIKE ?", (fragment, f"%{fragment}%")).fetchall()

    def set_score(self, job_id: str, score: int, verdict: str, detail: dict, min_score: int) -> str:
        status = "scored" if score >= min_score else "skipped"
        note = None if status == "scored" else f"score below {min_score}"
        self.db.execute("UPDATE jobs SET status = ?, score = ?, verdict = ?, score_detail = ?, note = ? WHERE id = ?",
                        (status, score, verdict, json.dumps(detail), note, job_id))
        self.db.commit()
        return status

    def set_drafted(self, job_id: str, materials_dir: Path) -> None:
        self.db.execute("UPDATE jobs SET status = 'drafted', materials_dir = ? WHERE id = ?",
                        (str(materials_dir), job_id))
        self.db.commit()

    def set_applied(self, job_id: str) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        self.db.execute("UPDATE jobs SET status = 'applied', applied_at = ? WHERE id = ?", (now, job_id))
        self.db.commit()

    def set_skipped(self, job_id: str, note: str) -> None:
        self.db.execute("UPDATE jobs SET status = 'skipped', note = ? WHERE id = ?", (note, job_id))
        self.db.commit()

    def applied_today(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM jobs WHERE status = 'applied' AND applied_at LIKE ?",
                               (date.today().isoformat() + "%",)).fetchone()[0]

    def counts(self) -> dict[str, int]:
        return dict(self.db.execute("SELECT status, COUNT(*) FROM jobs GROUP BY status").fetchall())
