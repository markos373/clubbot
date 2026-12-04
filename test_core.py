from datetime import date, datetime, time, timedelta, timezone

import pytest

import core
from storage import Store

UTC = timezone.utc


def test_parse_time():
    assert core.parse_time("19:00") == time(19, 0)
    assert core.parse_time("6:30pm") == time(18, 30)
    assert core.parse_time("7:30 PM") == time(19, 30)
    assert core.parse_time("12am") == time(0, 0)
    assert core.parse_time("12pm") == time(12, 0)
    with pytest.raises(ValueError):
        core.parse_time("25:00")
    with pytest.raises(ValueError):
        core.parse_time("13pm")


def test_weekly_occurrences_respects_timezone_and_dst():
    sched = core.WeeklySchedule(3, time(19, 0), "America/New_York")  # Thursdays 7pm
    now = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)  # a Wednesday
    occ = core.weekly_occurrences(sched, now, 2)
    assert occ[0] == datetime(2026, 12, 4, 0, 0, tzinfo=UTC)  # EST = UTC-5
    assert occ[1] == datetime(2026, 12, 11, 0, 0, tzinfo=UTC)
    occ = core.weekly_occurrences(sched, datetime(2027, 3, 12, tzinfo=UTC), 1)
    assert occ[0] == datetime(2027, 3, 18, 23, 0, tzinfo=UTC)  # EDT after DST starts


def test_same_day_after_meeting_rolls_to_next_week():
    sched = core.WeeklySchedule(2, time(9, 0), "UTC")
    assert core.weekly_occurrences(sched, datetime(2026, 12, 2, 10, tzinfo=UTC), 1)[0].day == 9


def test_occurrences_until():
    sched = core.WeeklySchedule(3, time(19, 0), "UTC")
    now = datetime(2026, 12, 2, tzinfo=UTC)
    got = core.occurrences_until(sched, now, now + timedelta(days=28))
    assert [d.day for d in got] == [3, 10, 17, 24]


def test_parse_checkpoints():
    assert core.parse_checkpoints("Ch 1-4; Ch 5, 6 and 7 ;\nCh 8") == ["Ch 1-4", "Ch 5, 6 and 7", "Ch 8"]
    with pytest.raises(ValueError):
        core.parse_checkpoints(" ; ")


ET = core.ET_ZONE
# Wed Dec 2 2026, 5:00 PM Eastern
NOW = datetime(2026, 12, 2, 17, 0, tzinfo=ET).astimezone(UTC)


def et(*args):
    return datetime(*args, tzinfo=ET)


def test_parse_when_minute_offsets():
    assert core.parse_when("90", NOW) == NOW + timedelta(minutes=90)
    assert core.parse_when("+15", NOW) == NOW + timedelta(minutes=15)
    assert core.parse_when("45m", NOW) == NOW + timedelta(minutes=45)
    assert core.parse_when("2h", NOW) == NOW + timedelta(hours=2)
    assert core.parse_when("3 days", NOW) == NOW + timedelta(days=3)
    with pytest.raises(ValueError):
        core.parse_when("0", NOW)


def test_parse_when_clock_times_are_eastern():
    assert core.parse_when("6:30pm", NOW) == et(2026, 12, 2, 18, 30)       # later today
    assert core.parse_when("9am", NOW) == et(2026, 12, 3, 9, 0)            # passed -> tomorrow
    assert core.parse_when("tomorrow 7pm", NOW) == et(2026, 12, 3, 19, 0)
    assert core.parse_when("Fri 7:30 PM", NOW) == et(2026, 12, 4, 19, 30)
    assert core.parse_when("wed 4pm", NOW) == et(2026, 12, 9, 16, 0)       # passed today -> next week
    assert core.parse_when("12/5 6:30pm", NOW) == et(2026, 12, 5, 18, 30)
    assert core.parse_when("1/3 8pm", NOW) == et(2027, 1, 3, 20, 0)        # rolls to next year
    assert core.parse_when("2027-03-20 18:00", NOW) == et(2027, 3, 20, 18, 0)
    with pytest.raises(ValueError):
        core.parse_when("today 9am", NOW)                                   # in the past
    with pytest.raises(ValueError):
        core.parse_when("whenever", NOW)


def test_reminder_only_if_over_24h_and_2_days_before():
    at = NOW + timedelta(days=5)
    assert core.reminder_time(at, NOW) == at - timedelta(days=2)
    assert core.reminder_time(NOW + timedelta(hours=23), NOW) is None
    assert core.reminder_time(NOW + timedelta(hours=24), NOW) is None
    soon = NOW + timedelta(hours=30)  # 24-48h ahead: 2 days before already passed
    assert core.reminder_time(soon, NOW) == soon - timedelta(days=1)


def test_et_str():
    assert core.et_str(et(2026, 12, 5, 18, 30)) == "Sat Dec 5, 6:30 PM ET"
    assert core.et_str(et(2027, 7, 4, 0, 5)) == "Sun Jul 4, 12:05 AM ET"


def test_current_checkpoint():
    start = date(2026, 12, 3)
    assert core.current_checkpoint_index(start, 3, date(2026, 12, 1)) == 0
    assert core.current_checkpoint_index(start, 3, date(2026, 12, 3)) == 0
    assert core.current_checkpoint_index(start, 3, date(2026, 12, 4)) == 1
    assert core.current_checkpoint_index(start, 3, date(2026, 12, 18)) is None


def test_store_clubs_are_separate_per_channel(tmp_path):
    s = Store(str(tmp_path / "t.sqlite"))
    s.create_club(10, 1, "Book Club", "America/New_York")
    s.create_club(20, 1, "Honor and Swag", "America/New_York")
    a = s.add_meeting(10, 1_900_000_000, "Book club", "one_off", 7)
    b = s.add_meeting(20, 1_900_000_000, "Raid", "one_off", 8)
    assert [m["id"] for m in s.upcoming(10, 0)] == [a]
    assert [m["id"] for m in s.upcoming(20, 0)] == [b]
    s.start_book(10, "Dune", date(2026, 12, 3), ["Ch 1-4"], 7)
    assert s.book(20) is None


def test_rsvps_change_and_dedupe(tmp_path):
    s = Store(str(tmp_path / "t.sqlite"))
    s.create_club(10, 1, "Club", "UTC")
    mid = s.add_meeting(10, 1_900_000_000, "Game night", "one_off", 1)
    s.set_rsvp(mid, 100, "yes")
    s.set_rsvp(mid, 200, "no")
    s.set_rsvp(mid, 100, "maybe")  # changed their mind
    assert s.rsvps(mid) == {"yes": [], "maybe": [100], "no": [200]}
    assert s.mark_sent(mid, "early") and not s.mark_sent(mid, "early")


def test_weekly_occurrence_created_once(tmp_path):
    s = Store(str(tmp_path / "t.sqlite"))
    s.create_club(10, 1, "Club", "UTC")
    assert s.add_meeting(10, 1_900_000_000, "W", "weekly") is not None
    assert s.add_meeting(10, 1_900_000_000, "W", "weekly") is None


def test_delete_club_removes_everything(tmp_path):
    s = Store(str(tmp_path / "t.sqlite"))
    s.create_club(10, 1, "Club", "UTC")
    mid = s.add_meeting(10, 1_900_000_000, "W", "one_off")
    s.set_rsvp(mid, 1, "yes")
    s.delete_club(10)
    assert s.club(10) is None and s.meeting(mid) is None and s.rsvps(mid)["yes"] == []


def test_series_weekly_keeps_eastern_clock_across_dst():
    first = et(2027, 3, 4, 19, 0)  # Thursday 7pm EST; DST starts Mar 14
    got = core.series_dates(first, 3, "weekly")
    assert got == [et(2027, 3, 4, 19), et(2027, 3, 11, 19), et(2027, 3, 18, 19)]
    assert got[2].utcoffset() != got[0].utcoffset()  # EDT vs EST, still 7pm local


def test_series_other_cadences():
    first = et(2027, 1, 31, 18, 30)
    assert core.series_dates(first, 3, "daily")[2] == et(2027, 2, 2, 18, 30)
    assert core.series_dates(first, 2, "biweekly")[1] == et(2027, 2, 14, 18, 30)
    assert core.series_dates(first, 3, "monthly") == [
        et(2027, 1, 31, 18, 30), et(2027, 2, 28, 18, 30), et(2027, 3, 31, 18, 30)]
    with pytest.raises(ValueError):
        core.series_dates(first, 2, "yearly")
