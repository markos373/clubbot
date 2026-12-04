"""Offline checks: commands build, weekly sync, RSVP cards, reminders."""
import asyncio
from datetime import date, datetime, time, timedelta, timezone

import core
import bot as B
from storage import Store

UTC = timezone.utc
NOW = datetime(2026, 12, 2, 12, tzinfo=UTC)  # Wednesday


def make_store(tmp_path):
    s = Store(str(tmp_path / "t.sqlite"))
    s.create_club(10, 1, "Book Club", "UTC")
    return s


def test_command_tree_builds(tmp_path):
    store = make_store(tmp_path)
    client = B.ClubBot(store)
    for g in (B.ClubGroup(store), B.MeetingGroup(store), B.BookGroup(store)):
        client.tree.add_command(g)
    names = {c.qualified_name for c in client.tree.walk_commands()}
    assert {"club setup", "club list", "meeting add", "meeting weekly", "meeting cancel",
            "book start", "book now", "book schedule"} <= names
    assert not {"meeting next", "meeting attendees", "book auto"} & names
    add = next(c for c in client.tree.walk_commands() if c.qualified_name == "meeting add")
    assert [p.name for p in add.parameters] == ["title", "when", "note", "repeat", "every"]
    for cmd in client.tree.get_commands():
        cmd.to_dict(client.tree)  # raises if any option is invalid for Discord


def test_sync_weekly_creates_and_reschedules(tmp_path):
    s = make_store(tmp_path)
    s.set_weekly(10, core.WeeklySchedule(3, time(19), "UTC"), None)  # Thursdays
    B.sync_weekly(s, 10, NOW)
    rows = s.upcoming(10, 0)
    assert len(rows) == 4 and rows[0]["title"] == "Book Club"
    # Re-running is a no-op
    B.sync_weekly(s, 10, NOW)
    assert len(s.upcoming(10, 0)) == 4
    # One card was posted; move the meeting to Fridays
    s.set_card(rows[0]["id"], 999)
    s.set_weekly(10, core.WeeklySchedule(4, time(19), "UTC"), None)
    cancelled = B.sync_weekly(s, 10, NOW)
    assert cancelled == [rows[0]["id"]]  # posted card gets marked cancelled
    assert all(utc_day(m) == 4 for m in s.upcoming(10, 0))  # Fridays now


def utc_day(m):
    return B.utc(m["at_ts"]).astimezone(B.ET).weekday()


def test_skipped_weekly_stays_skipped(tmp_path):
    s = make_store(tmp_path)
    s.set_weekly(10, core.WeeklySchedule(3, time(19), "UTC"), None)
    B.sync_weekly(s, 10, NOW)
    first = s.upcoming(10, 0)[0]
    s.cancel_meeting(first["id"])
    B.sync_weekly(s, 10, NOW)
    assert s.upcoming(10, 0)[0]["at_ts"] == first["at_ts"] + 7 * 86400


def test_card_embed_lists_attendees_and_checkpoint(tmp_path):
    s = make_store(tmp_path)
    mid = s.add_meeting(10, int(datetime(2026, 12, 3, 19, tzinfo=UTC).timestamp()), "Book night", "one_off")
    s.start_book(10, "Dune", date(2026, 12, 3), ["Ch 1-4", "Ch 5-9"], 1)
    s.set_rsvp(mid, 111, "yes")
    s.set_rsvp(mid, 222, "no")
    e = B.card_embed(s, s.meeting(mid))
    assert "Ch 1-4" in e.description
    assert e.fields[0].name == "✅ Going (1)" and "<@111>" in e.fields[0].value
    assert e.fields[2].name == "❌ Can't make it (1)" and "<@222>" in e.fields[2].value


def make_client(s):
    client = B.ClubBot(s)
    posts, replies = [], []

    async def fake_post(m_id):
        posts.append(m_id)
        s.set_card(m_id, 555)

    async def fake_reply(m, mention, body):
        replies.append((mention[0], body))

    client.post_card, client.reply_to_card = fake_post, fake_reply
    return client, posts, replies


def test_one_reminder_two_days_before(tmp_path):
    s = make_store(tmp_path)
    created = NOW
    at = created + timedelta(days=5)
    mid = s.add_meeting(10, int(at.timestamp()), "Raid", "one_off", 1,
                        note="Bring snacks", created_ts=int(created.timestamp()))
    s.set_rsvp(mid, 111, "yes")
    s.set_rsvp(mid, 222, "no")
    client, posts, replies = make_client(s)
    run = lambda t: asyncio.run(client.tick_club(10, t))

    run(at - timedelta(days=3))
    assert posts == [mid] and replies == []          # weekly-style card window (3 days)
    run(at - timedelta(days=2, minutes=1))
    assert replies == []
    run(at - timedelta(days=2))
    run(at - timedelta(days=1))
    assert len(replies) == 1 and replies[0][0] == "<@111>"   # only Going/Maybe pinged
    assert "Reminder" in replies[0][1] and "ET" in replies[0][1]
    run(at - timedelta(minutes=30))
    run(at + timedelta(minutes=1))
    assert len(replies) == 1                          # no 60-min or "starting now" pings


def test_no_reminder_when_set_less_than_24h_ahead(tmp_path):
    s = make_store(tmp_path)
    at = NOW + timedelta(hours=3)
    s.add_meeting(10, int(at.timestamp()), "Quick game", "one_off", 1,
                  created_ts=int(NOW.timestamp()))
    client, posts, replies = make_client(s)
    for minutes in range(0, 200, 10):
        asyncio.run(client.tick_club(10, NOW + timedelta(minutes=minutes)))
    assert len(posts) == 1 and replies == []


def test_card_shows_eastern_time_and_note(tmp_path):
    s = make_store(tmp_path)
    at = datetime(2026, 12, 5, 23, 30, tzinfo=UTC)  # 6:30 PM EST
    mid = s.add_meeting(10, int(at.timestamp()), "Raid", "one_off", note="Bring snacks")
    e = B.card_embed(s, s.meeting(mid))
    assert "Sat Dec 5, 6:30 PM ET" in e.description and "Bring snacks" in e.description


def test_old_database_is_upgraded(tmp_path):
    import sqlite3
    path = str(tmp_path / "old.sqlite")
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE meetings (id INTEGER PRIMARY KEY AUTOINCREMENT, channel_id INTEGER, "
               "at_ts INTEGER, title TEXT, kind TEXT, created_by INTEGER, "
               "cancelled INTEGER NOT NULL DEFAULT 0, card_message_id INTEGER)")
    db.execute("INSERT INTO meetings (channel_id, at_ts, title, kind) VALUES (10, 1900000000, 'Old', 'one_off')")
    db.commit()
    db.close()
    s = Store(path)
    m = s.meeting(1)
    assert m["note"] is None and m["created_ts"] is None


def test_pick_meeting_refuses_other_channels(tmp_path):
    s = make_store(tmp_path)
    s.create_club(20, 1, "Secret", "UTC")
    other = s.add_meeting(20, 1_900_000_000, "Secret raid", "one_off")

    class FakeInter:
        channel_id = 10
    assert B.pick_meeting(s, FakeInter(), str(other)) is None


def test_series_posts_cards_as_sessions_approach(tmp_path):
    s = make_store(tmp_path)
    first = NOW + timedelta(hours=2)
    dates = core.series_dates(first, 3, "weekly")
    ids = s.add_series(10, [int(d.timestamp()) for d in dates], "Dune", 1, "Discuss part 1",
                       int(NOW.timestamp()))
    assert [s.meeting(i)["series_index"] for i in ids] == [1, 2, 3]
    assert B.display_title(s.meeting(ids[1])) == "Dune · Session 2 of 3"
    client, posts, replies = make_client(s)
    asyncio.run(client.post_card(ids[0]))               # what /meeting add does
    asyncio.run(client.tick_club(10, NOW))
    assert posts == [ids[0]]                           # later sessions wait
    asyncio.run(client.tick_club(10, dates[1] - timedelta(days=3)))
    assert posts == [ids[0], ids[1]]
    asyncio.run(client.tick_club(10, dates[1] - timedelta(days=2)))
    assert len(replies) == 1 and "Session 2 of 3" in replies[0][1]


def test_cancel_remaining_sessions(tmp_path):
    s = make_store(tmp_path)
    dates = core.series_dates(NOW + timedelta(days=1), 3, "weekly")
    ids = s.add_series(10, [int(d.timestamp()) for d in dates], "Dune", 1, None, int(NOW.timestamp()))
    rest = s.remaining_series(s.meeting(ids[1]))
    assert [r["id"] for r in rest] == ids[1:]
    single = s.add_meeting(10, 1_900_000_000, "Solo", "one_off")
    assert [r["id"] for r in s.remaining_series(s.meeting(single))] == [single]


def test_meeting_add_has_repeat_options(tmp_path):
    store = make_store(tmp_path)
    group = B.MeetingGroup(store)
    add = next(c for c in group.walk_commands() if c.name == "add")
    assert [p.name for p in add.parameters] == ["title", "when", "note", "repeat", "every"]
