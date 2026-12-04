"""Pure logic for the book club bot: meeting schedule math and checkpoint parsing.

Nothing in here touches Discord or the database, so it is easy to test.
"""
from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
ET = "America/New_York"  # every club runs on US Eastern time (EST/EDT)
ET_ZONE = ZoneInfo(ET)


# ---------------------------------------------------------------- meetings

def parse_time(text: str) -> time:
    """Accepts '19:00', '7pm', '7:30 PM', '0730'."""
    t = text.strip().lower().replace(" ", "")
    m = re.fullmatch(r"(\d{1,2})(?::?(\d{2}))?(am|pm)?", t)
    if not m:
        raise ValueError(f"Can't read time '{text}'. Try 19:00 or 7pm.")
    hour, minute, ampm = int(m.group(1)), int(m.group(2) or 0), m.group(3)
    if ampm:
        if not 1 <= hour <= 12:
            raise ValueError(f"'{text}' isn't a valid 12-hour time.")
        hour = hour % 12 + (12 if ampm == "pm" else 0)
    if hour > 23 or minute > 59:
        raise ValueError(f"'{text}' isn't a valid time.")
    return time(hour, minute)


def parse_date(text: str) -> date:
    try:
        return date.fromisoformat(text.strip())
    except ValueError:
        raise ValueError(f"Can't read date '{text}'. Use YYYY-MM-DD, e.g. 2026-12-15.")


def get_zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except Exception:
        raise ValueError(
            f"Unknown timezone '{name}'. Use a name like America/New_York or Europe/London."
        )


@dataclass
class WeeklySchedule:
    weekday: int  # 0 = Monday
    at: time
    tz: str


def weekly_occurrences(sched: WeeklySchedule, after: datetime, count: int) -> list[datetime]:
    """The next `count` weekly meetings strictly after `after` (aware UTC datetimes)."""
    zone = get_zone(sched.tz)
    local_after = after.astimezone(zone)
    days_ahead = (sched.weekday - local_after.weekday()) % 7
    d = local_after.date() + timedelta(days=days_ahead)
    out: list[datetime] = []
    while len(out) < count:
        dt = datetime.combine(d, sched.at, tzinfo=zone)
        if dt > local_after:
            out.append(dt.astimezone(ZoneInfo("UTC")))
        d += timedelta(days=7)
    return out


def occurrences_until(sched: WeeklySchedule, after: datetime, until: datetime) -> list[datetime]:
    """All weekly meetings in (after, until]."""
    weeks = max(1, (until - after).days // 7 + 2)
    return [dt for dt in weekly_occurrences(sched, after, weeks) if dt <= until]


_OFFSET = re.compile(r"\+?(\d+)\s*(m|mins?|minutes?|h|hrs?|hours?|d|days?)?")
_WHEN = re.compile(r"(?:(?P<day>.+?)\s+)?(?P<time>\d{1,2}(?::\d{2})?\s*(?:am|pm)?)")
_UNIT = {"m": timedelta(minutes=1), "h": timedelta(hours=1), "d": timedelta(days=1)}


def parse_when(text: str, now: datetime) -> datetime:
    """When a meeting is, in Eastern time.

    '90' / '+90' / '90m' -> 90 minutes from now ('2h', '3d' work too)
    '6:30pm'             -> today at 6:30pm ET, or tomorrow if that has passed
    'tomorrow 7pm', 'fri 7pm', '12/5 6:30pm', '2026-12-05 18:30'
    """
    t = " ".join(text.strip().lower().split())
    local_now = now.astimezone(ET_ZONE)
    if (m := _OFFSET.fullmatch(t)):
        n = int(m.group(1))
        if n == 0:
            raise ValueError("The offset has to be at least 1 minute.")
        return (now + n * _UNIT[(m.group(2) or "m")[0]]).replace(microsecond=0)
    m = _WHEN.fullmatch(t)
    if not m:
        raise ValueError(f"Can't read '{text}'. Try 90 (minutes from now), 6:30pm, fri 7pm or 12/5 6:30pm.")
    at_time, day = parse_time(m.group("time")), m.group("day")
    today = local_now.date()
    if day is None or day == "today":
        d = today
        if day is None and datetime.combine(d, at_time, ET_ZONE) <= local_now:
            d += timedelta(days=1)
    elif day in ("tomorrow", "tmrw", "tmr"):
        d = today + timedelta(days=1)
    elif (wd := next((i for i, w in enumerate(WEEKDAYS) if len(day) >= 3 and w.startswith(day)), None)) is not None:
        d = today + timedelta(days=(wd - today.weekday()) % 7)
        if datetime.combine(d, at_time, ET_ZONE) <= local_now:
            d += timedelta(days=7)
    elif (md := re.fullmatch(r"(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?", day)):
        month, dom, year = int(md.group(1)), int(md.group(2)), md.group(3)
        y = (int(year) + (2000 if len(year) == 2 else 0)) if year else today.year
        try:
            d = date(y, month, dom)
        except ValueError:
            raise ValueError(f"'{day}' isn't a real date.")
        if not year and datetime.combine(d, at_time, ET_ZONE) <= local_now:
            d = d.replace(year=y + 1)
    else:
        d = parse_date(day)
    at = datetime.combine(d, at_time, ET_ZONE)
    if at <= local_now:
        raise ValueError("That time is in the past.")
    return at


CADENCES = {"daily": "Daily", "weekly": "Weekly", "biweekly": "Every 2 weeks", "monthly": "Monthly"}


def series_dates(first: datetime, count: int, every: str) -> list[datetime]:
    """`count` sessions starting at `first`, same Eastern wall-clock time each time.

    Keeps 7pm at 7pm across daylight-saving changes. Monthly uses the same day of
    the month, or the last day for short months (Jan 31 -> Feb 28).
    """
    if every not in CADENCES:
        raise ValueError(f"Unknown cadence '{every}'.")
    local = first.astimezone(ET_ZONE)
    clock = local.time()
    out = []
    for i in range(count):
        if every == "monthly":
            y, m = divmod(local.month - 1 + i, 12)
            year, month = local.year + y, m + 1
            d = date(year, month, min(local.day, calendar.monthrange(year, month)[1]))
        else:
            step = {"daily": 1, "weekly": 7, "biweekly": 14}[every]
            d = local.date() + timedelta(days=step * i)
        out.append(datetime.combine(d, clock, ET_ZONE))
    return out


def reminder_time(at: datetime, created: datetime) -> datetime | None:
    """Reminders only for meetings set more than 24h ahead: 2 days before.

    If the meeting was set 24-48h ahead, "2 days before" has already passed,
    so the reminder goes out 24h before instead.
    """
    lead = at - created
    if lead <= timedelta(hours=24):
        return None
    return at - (timedelta(days=2) if lead > timedelta(days=2) else timedelta(days=1))


def et_str(dt: datetime) -> str:
    """'Fri Dec 5, 6:30 PM ET' (no %-d: Windows strftime lacks it)."""
    local = dt.astimezone(ET_ZONE)
    hour = local.hour % 12 or 12
    return f"{local:%a %b} {local.day}, {hour}:{local:%M %p} ET"


def ts(dt: datetime, style: str = "F") -> str:
    """Discord timestamp markup: every reader sees it in their own time zone."""
    return f"<t:{int(dt.timestamp())}:{style}>"


# ------------------------------------------------------------- checkpoints

def parse_checkpoints(text: str) -> list[str]:
    """Split a schedule like 'Ch 1-4; Ch 5-9; pages 200-260' into weekly labels.

    Semicolons or new lines separate weeks. Commas are kept so a single week can
    read 'Ch 1, 2 and the prologue'.
    """
    parts = [p.strip() for p in re.split(r"[;\n]", text) if p.strip()]
    if not parts:
        raise ValueError("No checkpoints found. Separate weeks with semicolons: Ch 1-4; Ch 5-9")
    if len(parts) > 52:
        raise ValueError("That's more than 52 weeks of checkpoints.")
    for p in parts:
        if len(p) > 200:
            raise ValueError(f"Checkpoint too long (200 characters max): '{p[:40]}...'")
    return parts


def checkpoint_due_dates(start: date, n: int) -> list[date]:
    """Checkpoint i (0-based) is due start + 7*i days."""
    return [start + timedelta(days=7 * i) for i in range(n)]


def current_checkpoint_index(start: date, n: int, today: date) -> int | None:
    """Index of the checkpoint to read for next: the first one due today or later.

    Returns None when the book is finished.
    """
    for i, due in enumerate(checkpoint_due_dates(start, n)):
        if due >= today:
            return i
    return None
