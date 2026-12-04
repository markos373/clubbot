"""SQLite storage.

A *club* is one Discord channel. Everything (meetings, RSVPs, books) hangs off the
channel id, so who can see a club is decided by Discord's own channel permissions.
"""
from __future__ import annotations

import sqlite3
import time as _time
from datetime import date, time

from core import ET, WeeklySchedule

SCHEMA = """
CREATE TABLE IF NOT EXISTS clubs (
    channel_id       INTEGER PRIMARY KEY,
    guild_id         INTEGER NOT NULL,
    name             TEXT NOT NULL,
    tz               TEXT NOT NULL,
    ping_role_id     INTEGER,             -- NULL = @everyone in the channel
    reminder_minutes INTEGER NOT NULL DEFAULT 60,
    rsvp_days        INTEGER NOT NULL DEFAULT 3,  -- post weekly RSVP cards this far ahead
    weekday          INTEGER,             -- weekly schedule; NULL = none
    meet_time        TEXT,
    weekly_title     TEXT
);
CREATE TABLE IF NOT EXISTS meetings (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_id      INTEGER NOT NULL,
    at_ts           INTEGER NOT NULL,
    title           TEXT NOT NULL,
    kind            TEXT NOT NULL,        -- 'weekly' or 'one_off'
    created_by      INTEGER,
    cancelled       INTEGER NOT NULL DEFAULT 0,
    card_message_id INTEGER,
    note            TEXT,
    created_ts      INTEGER,              -- when it was made; decides if it gets a reminder
    series_id       INTEGER,              -- id of the first session, for repeating meetings
    series_index    INTEGER,              -- 1-based session number
    series_total    INTEGER
);
CREATE UNIQUE INDEX IF NOT EXISTS weekly_once ON meetings(channel_id, at_ts) WHERE kind = 'weekly';
CREATE TABLE IF NOT EXISTS rsvps (
    meeting_id INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    status     TEXT NOT NULL,             -- 'yes' | 'maybe' | 'no'
    updated_ts INTEGER NOT NULL,
    PRIMARY KEY (meeting_id, user_id)
);
CREATE TABLE IF NOT EXISTS sent_reminders (
    meeting_id INTEGER NOT NULL,
    kind       TEXT NOT NULL,             -- 'early' | 'start'
    PRIMARY KEY (meeting_id, kind)
);
CREATE TABLE IF NOT EXISTS books (
    channel_id INTEGER PRIMARY KEY,
    title      TEXT NOT NULL,
    start_date TEXT NOT NULL,             -- date checkpoint 1 is due
    set_by     INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS checkpoints (
    channel_id INTEGER NOT NULL,
    idx        INTEGER NOT NULL,
    label      TEXT NOT NULL,
    PRIMARY KEY (channel_id, idx)
);
"""

CLUB_FIELDS = {"name", "tz", "ping_role_id", "reminder_minutes", "rsvp_days", "weekly_title"}


class Store:
    def __init__(self, path: str):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        # Upgrade databases made before these columns existed.
        cols = {r["name"] for r in self.db.execute("PRAGMA table_info(meetings)")}
        for col, kind in (("note", "TEXT"), ("created_ts", "INTEGER"), ("series_id", "INTEGER"),
                          ("series_index", "INTEGER"), ("series_total", "INTEGER")):
            if col not in cols:
                self.db.execute(f"ALTER TABLE meetings ADD COLUMN {col} {kind}")
        self.db.commit()

    def _one(self, sql, args=()):
        return self.db.execute(sql, args).fetchone()

    def _all(self, sql, args=()):
        return self.db.execute(sql, args).fetchall()

    # ---- clubs
    def club(self, channel_id: int) -> sqlite3.Row | None:
        return self._one("SELECT * FROM clubs WHERE channel_id = ?", (channel_id,))

    def clubs(self) -> list[sqlite3.Row]:
        return self._all("SELECT * FROM clubs")

    def create_club(self, channel_id: int, guild_id: int, name: str, tz: str) -> None:
        with self.db:
            self.db.execute(
                "INSERT INTO clubs (channel_id, guild_id, name, tz) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(channel_id) DO UPDATE SET name = excluded.name, tz = excluded.tz",
                (channel_id, guild_id, name, tz))

    def update_club(self, channel_id: int, **fields) -> None:
        bad = set(fields) - CLUB_FIELDS
        if bad:
            raise ValueError(f"unknown club fields {bad}")
        if fields:
            cols = ", ".join(f"{k} = ?" for k in fields)
            with self.db:
                self.db.execute(f"UPDATE clubs SET {cols} WHERE channel_id = ?",
                                (*fields.values(), channel_id))

    def delete_club(self, channel_id: int) -> None:
        with self.db:
            ids = "SELECT id FROM meetings WHERE channel_id = ?"
            self.db.execute(f"DELETE FROM rsvps WHERE meeting_id IN ({ids})", (channel_id,))
            self.db.execute(f"DELETE FROM sent_reminders WHERE meeting_id IN ({ids})", (channel_id,))
            for table in ("meetings", "books", "checkpoints", "clubs"):
                self.db.execute(f"DELETE FROM {table} WHERE channel_id = ?", (channel_id,))

    def set_weekly(self, channel_id: int, sched: WeeklySchedule | None, title: str | None) -> None:
        vals = (None, None, None) if sched is None else (
            sched.weekday, sched.at.strftime("%H:%M"), title)
        with self.db:
            self.db.execute(
                "UPDATE clubs SET weekday = ?, meet_time = ?, weekly_title = ? WHERE channel_id = ?",
                (*vals, channel_id))

    def weekly(self, channel_id: int) -> WeeklySchedule | None:
        c = self.club(channel_id)
        if not c or c["weekday"] is None:
            return None
        return WeeklySchedule(c["weekday"], time.fromisoformat(c["meet_time"]), ET)

    # ---- meetings
    def add_meeting(self, channel_id: int, at_ts: int, title: str, kind: str,
                    created_by: int | None = None, note: str | None = None,
                    created_ts: int | None = None) -> int | None:
        """Returns the new id, or None if that weekly occurrence already exists."""
        created_ts = int(_time.time()) if created_ts is None else created_ts
        with self.db:
            cur = self.db.execute(
                "INSERT OR IGNORE INTO meetings "
                "(channel_id, at_ts, title, kind, created_by, note, created_ts) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (channel_id, at_ts, title, kind, created_by, note, created_ts))
        return cur.lastrowid if cur.rowcount else None

    def add_series(self, channel_id: int, at_list: list[int], title: str, created_by: int,
                   note: str | None, created_ts: int) -> list[int]:
        """Create linked sessions; returns their ids in order."""
        total, ids = len(at_list), []
        with self.db:
            for i, at_ts in enumerate(at_list, start=1):
                cur = self.db.execute(
                    "INSERT INTO meetings (channel_id, at_ts, title, kind, created_by, note, "
                    "created_ts, series_index, series_total) VALUES (?, ?, ?, 'one_off', ?, ?, ?, ?, ?)",
                    (channel_id, at_ts, title, created_by, note, created_ts, i, total))
                ids.append(cur.lastrowid)
            self.db.execute(f"UPDATE meetings SET series_id = ? WHERE id IN ({','.join('?' * total)})",
                            (ids[0], *ids))
        return ids

    def remaining_series(self, meeting) -> list[sqlite3.Row]:
        """This session and the later, not-cancelled ones in its series."""
        if not meeting["series_id"]:
            return [meeting]
        return self._all(
            "SELECT * FROM meetings WHERE series_id = ? AND at_ts >= ? AND cancelled = 0 "
            "ORDER BY at_ts", (meeting["series_id"], meeting["at_ts"]))

    def meeting(self, meeting_id: int) -> sqlite3.Row | None:
        return self._one("SELECT * FROM meetings WHERE id = ?", (meeting_id,))

    def upcoming(self, channel_id: int, after_ts: int, limit: int = 25) -> list[sqlite3.Row]:
        return self._all(
            "SELECT * FROM meetings WHERE channel_id = ? AND at_ts > ? AND cancelled = 0 "
            "ORDER BY at_ts LIMIT ?", (channel_id, after_ts, limit))

    def future_weekly(self, channel_id: int, after_ts: int) -> list[sqlite3.Row]:
        return self._all(
            "SELECT * FROM meetings WHERE channel_id = ? AND kind = 'weekly' AND at_ts > ?",
            (channel_id, after_ts))

    def set_card(self, meeting_id: int, message_id: int) -> None:
        with self.db:
            self.db.execute("UPDATE meetings SET card_message_id = ? WHERE id = ?",
                            (message_id, meeting_id))

    def cancel_meeting(self, meeting_id: int) -> None:
        with self.db:
            self.db.execute("UPDATE meetings SET cancelled = 1 WHERE id = ?", (meeting_id,))

    def delete_meeting(self, meeting_id: int) -> None:
        with self.db:
            self.db.execute("DELETE FROM rsvps WHERE meeting_id = ?", (meeting_id,))
            self.db.execute("DELETE FROM meetings WHERE id = ?", (meeting_id,))

    # ---- RSVPs
    def set_rsvp(self, meeting_id: int, user_id: int, status: str) -> None:
        with self.db:
            self.db.execute(
                "INSERT INTO rsvps VALUES (?, ?, ?, ?) ON CONFLICT(meeting_id, user_id) "
                "DO UPDATE SET status = excluded.status, updated_ts = excluded.updated_ts",
                (meeting_id, user_id, status, int(_time.time())))

    def rsvps(self, meeting_id: int) -> dict[str, list[int]]:
        out: dict[str, list[int]] = {"yes": [], "maybe": [], "no": []}
        for r in self._all("SELECT user_id, status FROM rsvps WHERE meeting_id = ? "
                           "ORDER BY updated_ts", (meeting_id,)):
            out[r["status"]].append(r["user_id"])
        return out

    def mark_sent(self, meeting_id: int, kind: str) -> bool:
        """Record a reminder; returns False if it was already sent."""
        with self.db:
            cur = self.db.execute("INSERT OR IGNORE INTO sent_reminders VALUES (?, ?)",
                                  (meeting_id, kind))
        return cur.rowcount > 0

    # ---- books & checkpoints
    def book(self, channel_id: int) -> sqlite3.Row | None:
        return self._one("SELECT * FROM books WHERE channel_id = ?", (channel_id,))

    def checkpoints(self, channel_id: int) -> list[str]:
        return [r["label"] for r in self._all(
            "SELECT label FROM checkpoints WHERE channel_id = ? ORDER BY idx", (channel_id,))]

    def start_book(self, channel_id: int, title: str, start: date, labels: list[str],
                   user_id: int) -> None:
        with self.db:
            self.db.execute("DELETE FROM books WHERE channel_id = ?", (channel_id,))
            self.db.execute("DELETE FROM checkpoints WHERE channel_id = ?", (channel_id,))
            self.db.execute("INSERT INTO books VALUES (?, ?, ?, ?)",
                            (channel_id, title, start.isoformat(), user_id))
            self.db.executemany("INSERT INTO checkpoints VALUES (?, ?, ?)",
                                [(channel_id, i, label) for i, label in enumerate(labels)])

    def end_book(self, channel_id: int) -> None:
        with self.db:
            self.db.execute("DELETE FROM books WHERE channel_id = ?", (channel_id,))
            self.db.execute("DELETE FROM checkpoints WHERE channel_id = ?", (channel_id,))
