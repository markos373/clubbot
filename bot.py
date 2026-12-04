"""Club meetings Discord bot.

Each club is one channel. Make the channel private and only its members will see
its meetings, RSVP cards and pings, because everything the bot posts or shows is
scoped to the channel a command is run in.

All times are US Eastern (EST/EDT).

Slash commands:
  /club     setup | settings | status | list | ping | remove
  /meeting  add | weekly | clear-weekly | cancel
  /book     start | now | schedule | checkpoint | end
"""
from __future__ import annotations

import logging
import os
import re
from datetime import date, datetime, timedelta, timezone

import discord
from discord import app_commands
from discord.ext import tasks
from dotenv import load_dotenv

import core
from storage import Store

load_dotenv()
log = logging.getLogger("clubbot")

START_GRACE = timedelta(minutes=10)  # RSVPs stay open this long after the start
WEEKLY_HORIZON = timedelta(days=28)  # how far ahead weekly meetings are created
ET = core.ET_ZONE
RSVP_STYLE = {
    "yes": ("Going", "✅", discord.ButtonStyle.success),
    "maybe": ("Maybe", "🤔", discord.ButtonStyle.secondary),
    "no": ("Can't make it", "❌", discord.ButtonStyle.danger),
}


def utc(at_ts: int) -> datetime:
    return datetime.fromtimestamp(at_ts, timezone.utc)


# ------------------------------------------------------------ RSVP card

def checkpoint_for(store: Store, channel_id: int, on: date) -> tuple[int, str, date] | None:
    """(index, label, due date) of the checkpoint due on or after `on`."""
    book, labels = store.book(channel_id), store.checkpoints(channel_id)
    if not book or not labels:
        return None
    start = date.fromisoformat(book["start_date"])
    i = core.current_checkpoint_index(start, len(labels), on)
    if i is None:
        return None
    return i, labels[i], core.checkpoint_due_dates(start, len(labels))[i]


def reading_line(store: Store, meeting) -> str | None:
    book = store.book(meeting["channel_id"])
    if not book:
        return None
    day = utc(meeting["at_ts"]).astimezone(ET).date()
    cp = checkpoint_for(store, meeting["channel_id"], day)
    if not cp:
        return f"📖 *{book['title']}*"
    i, label, _ = cp
    return f"📖 *{book['title']}*: read through **{label}** (week {i + 1})"


def people(ids: list[int]) -> str:
    if not ids:
        return "—"
    text = ""
    for n, uid in enumerate(ids):
        piece = f"<@{uid}>\n"
        if len(text) + len(piece) > 1000:
            return text + f"…and {len(ids) - n} more"
        text += piece
    return text


def display_title(m) -> str:
    """'Dune · Session 2 of 3' for repeating meetings, else just the title."""
    if m["series_total"] and m["series_total"] > 1:
        return f"{m['title']} · Session {m['series_index']} of {m['series_total']}"
    return m["title"]


def card_embed(store: Store, meeting) -> discord.Embed:
    at = utc(meeting["at_ts"])
    lines = [f"**{core.et_str(at)}** · {core.ts(at, 'R')}"]
    if meeting["cancelled"]:
        lines = [f"~~{core.et_str(at)}~~", "🚫 **Cancelled**"]
    else:
        if meeting["note"]:
            lines.append(f"📝 {meeting['note']}")
        if (r := reading_line(store, meeting)):
            lines.append(r)
    embed = discord.Embed(
        title=f"📅 {display_title(meeting)}", description="\n".join(lines),
        color=discord.Color.dark_grey() if meeting["cancelled"] else discord.Color.blurple())
    r = store.rsvps(meeting["id"])
    for status, (label, emoji, _) in RSVP_STYLE.items():
        embed.add_field(name=f"{emoji} {label} ({len(r[status])})", value=people(r[status]))
    if not meeting["cancelled"]:
        embed.set_footer(text="Tap a button to RSVP. You can change it any time before it starts.")
    return embed


class RsvpButton(discord.ui.DynamicItem[discord.ui.Button],
                 template=r"rsvp:(?P<mid>\d+):(?P<status>yes|maybe|no)"):
    """Persistent button: keeps working after the bot restarts."""

    def __init__(self, meeting_id: int, status: str):
        label, emoji, style = RSVP_STYLE[status]
        super().__init__(discord.ui.Button(label=label, emoji=emoji, style=style,
                                           custom_id=f"rsvp:{meeting_id}:{status}"))
        self.meeting_id, self.status = meeting_id, status

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match[str]):
        return cls(int(match["mid"]), match["status"])

    async def callback(self, inter: discord.Interaction) -> None:
        store: Store = inter.client.store
        m = store.meeting(self.meeting_id)
        if not m or m["cancelled"]:
            await inter.response.send_message("This meeting was cancelled.", ephemeral=True)
            return
        if utc(m["at_ts"]) + START_GRACE < datetime.now(timezone.utc):
            await inter.response.send_message("This meeting already happened.", ephemeral=True)
            return
        store.set_rsvp(m["id"], inter.user.id, self.status)
        await inter.response.edit_message(embed=card_embed(store, m), view=rsvp_view(m["id"]))


def rsvp_view(meeting_id: int) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    for status in RSVP_STYLE:
        view.add_item(RsvpButton(meeting_id, status))
    return view


# ------------------------------------------------------------ scheduling

def sync_weekly(store: Store, channel_id: int, now: datetime) -> list[int]:
    """Create upcoming weekly meetings; drop ones the schedule no longer has.

    Returns ids of meetings that already had a posted card and are now cancelled,
    so the caller can update those cards.
    """
    club, sched = store.club(channel_id), store.weekly(channel_id)
    wanted = set()
    if sched:
        wanted = {int(dt.timestamp()) for dt in core.occurrences_until(sched, now, now + WEEKLY_HORIZON)}
    cancelled = []
    for row in store.future_weekly(channel_id, int(now.timestamp())):
        if row["at_ts"] in wanted:
            continue
        if row["card_message_id"] is None:
            store.delete_meeting(row["id"])
        elif not row["cancelled"]:
            store.cancel_meeting(row["id"])
            cancelled.append(row["id"])
    for at_ts in sorted(wanted):
        store.add_meeting(channel_id, at_ts, club["weekly_title"] or club["name"], "weekly")
    return cancelled


def club_mention(club) -> tuple[str, discord.AllowedMentions]:
    if club["ping_role_id"]:
        role = club["ping_role_id"]
        return f"<@&{role}>", discord.AllowedMentions(roles=[discord.Object(role)])
    # @everyone posted in a channel only notifies people who can see that channel.
    return "@everyone", discord.AllowedMentions(everyone=True)


def attendee_mention(store: Store, meeting) -> tuple[str, discord.AllowedMentions]:
    """Ping people who said Going/Maybe; if nobody answered, ping the whole club."""
    r = store.rsvps(meeting["id"])
    ids = r["yes"] + r["maybe"]
    if not ids:
        return club_mention(store.club(meeting["channel_id"]))
    return (" ".join(f"<@{i}>" for i in ids),
            discord.AllowedMentions(users=[discord.Object(i) for i in ids]))


class ClubBot(discord.Client):
    def __init__(self, store: Store):
        # No privileged intents needed. Nothing pings unless a message opts in.
        super().__init__(intents=discord.Intents.default(),
                         allowed_mentions=discord.AllowedMentions.none())
        self.tree = app_commands.CommandTree(self)
        self.store = store

    async def setup_hook(self) -> None:
        self.add_dynamic_items(RsvpButton)
        for group in (ClubGroup, MeetingGroup, BookGroup):
            self.tree.add_command(group(self.store))
        # Server-specific commands update instantly; global ones can lag in Discord's cache.
        ids = os.getenv("GUILD_IDS") or os.getenv("DEV_GUILD_ID") or ""
        guild_ids = [int(x) for x in ids.split(",") if x.strip()]
        if guild_ids:
            for gid in guild_ids:
                guild = discord.Object(gid)
                self.tree.copy_global_to(guild=guild)
                await self.tree.sync(guild=guild)
            self.tree.clear_commands(guild=None)
            await self.tree.sync()  # drop the global copies so commands don't show twice
        else:
            await self.tree.sync()
        self.reminder_loop.start()

    async def on_ready(self) -> None:
        log.info("Logged in as %s in %d server(s)", self.user, len(self.guilds))

    @tasks.loop(minutes=1)
    async def reminder_loop(self) -> None:
        now = datetime.now(timezone.utc)
        for club in self.store.clubs():
            try:
                await self.tick_club(club["channel_id"], now)
            except Exception:
                log.exception("Tick failed for channel %s", club["channel_id"])

    @reminder_loop.before_loop
    async def _wait_ready(self) -> None:
        await self.wait_until_ready()

    async def tick_club(self, channel_id: int, now: datetime) -> None:
        for mid in sync_weekly(self.store, channel_id, now):
            await self.refresh_card(mid)
        club = self.store.club(channel_id)
        rsvp_window = timedelta(days=club["rsvp_days"])
        for m in self.store.upcoming(channel_id, int(now.timestamp())):
            at = utc(m["at_ts"])
            if m["card_message_id"] is None and now >= at - rsvp_window:
                await self.post_card(m["id"])
                m = self.store.meeting(m["id"])
            remind_at = core.reminder_time(at, utc(m["created_ts"] or 0))
            if remind_at and remind_at <= now < at and self.store.mark_sent(m["id"], "reminder"):
                r = self.store.rsvps(m["id"])
                await self.reply_to_card(m, attendee_mention(self.store, m),
                                         f"⏰ Reminder: **{display_title(m)}** is {core.ts(at, 'R')}, "
                                         f"{core.et_str(at)}. {len(r['yes'])} going, "
                                         f"{len(r['maybe'])} maybe.")

    async def post_card(self, meeting_id: int) -> discord.Message | None:
        m = self.store.meeting(meeting_id)
        channel = self.get_channel(m["channel_id"])
        if channel is None:
            log.warning("Channel %s not found", m["channel_id"])
            return None
        mention, allowed = club_mention(self.store.club(m["channel_id"]))
        msg = await channel.send(f"{mention} New meeting: are you in?",
                                 embed=card_embed(self.store, m), view=rsvp_view(m["id"]),
                                 allowed_mentions=allowed)
        self.store.set_card(m["id"], msg.id)
        return msg

    async def refresh_card(self, meeting_id: int) -> None:
        m = self.store.meeting(meeting_id)
        channel = self.get_channel(m["channel_id"]) if m else None
        if not channel or not m["card_message_id"]:
            return
        try:
            await channel.get_partial_message(m["card_message_id"]).edit(
                embed=card_embed(self.store, m), view=None if m["cancelled"] else rsvp_view(m["id"]))
        except discord.HTTPException:
            log.warning("Couldn't update card for meeting %s", meeting_id)

    async def reply_to_card(self, m, mention: tuple[str, discord.AllowedMentions], body: str) -> None:
        channel = self.get_channel(m["channel_id"])
        if channel is None:
            return
        text, allowed = mention
        ref = (discord.MessageReference(message_id=m["card_message_id"], channel_id=channel.id,
                                        fail_if_not_exists=False)
               if m["card_message_id"] else None)
        await channel.send(f"{text}\n{body}", reference=ref, allowed_mentions=allowed)


# ------------------------------------------------------------- helpers

def is_organizer():
    """Organizers = Manage Server, or Manage Channels for the channel they're in."""
    def predicate(inter: discord.Interaction) -> bool:
        if inter.permissions.manage_guild or inter.permissions.manage_channels:
            return True
        raise app_commands.CheckFailure("Only organizers (Manage Server/Channels) can do that.")
    return app_commands.check(predicate)


def organizer(inter: discord.Interaction) -> bool:
    return inter.permissions.manage_guild or inter.permissions.manage_channels


async def meeting_autocomplete(inter: discord.Interaction, current: str):
    store: Store = inter.client.store
    if not store.club(inter.channel_id):
        return []
    out = []
    for m in store.upcoming(inter.channel_id, int(datetime.now(timezone.utc).timestamp())):
        name = f"{display_title(m)} — {core.et_str(utc(m['at_ts']))}"[:100]
        if current.lower() in name.lower():
            out.append(app_commands.Choice(name=name, value=str(m["id"])))
    return out[:25]


DAY_CHOICES = [app_commands.Choice(name=d.capitalize(), value=i) for i, d in enumerate(core.WEEKDAYS)]


async def need_club(store: Store, inter: discord.Interaction):
    club = store.club(inter.channel_id)
    if not club:
        await inter.response.send_message(
            "This channel isn't a club yet. An organizer can run `/club setup` here.", ephemeral=True)
    return club


def pick_meeting(store: Store, inter: discord.Interaction, value: str | None):
    """A meeting in *this* channel only, so no one can peek at another club's meetings."""
    if value:
        m = store.meeting(int(value)) if value.isdigit() else None
        return m if m and m["channel_id"] == inter.channel_id and not m["cancelled"] else None
    up = store.upcoming(inter.channel_id, int(datetime.now(timezone.utc).timestamp()), 1)
    return up[0] if up else None


def now_in(club=None) -> datetime:
    return datetime.now(ET)


# ---------------------------------------------------------------- /club

class ClubGroup(app_commands.Group):
    def __init__(self, store: Store):
        super().__init__(name="club", description="Set up a club in a channel", guild_only=True)
        self.store = store

    @app_commands.command(description="Turn this channel into a club (book club, game night…)")
    @app_commands.describe(name="Club name, e.g. Book Club or Honor and Swag",
                           channel="Defaults to this channel")
    @is_organizer()
    async def setup(self, inter: discord.Interaction, name: app_commands.Range[str, 1, 80],
                    channel: discord.TextChannel | None = None):
        channel = channel or inter.channel
        if not isinstance(channel, discord.TextChannel):
            await inter.response.send_message("Run this in a regular text channel.", ephemeral=True)
            return
        me = channel.permissions_for(inter.guild.me)
        if not (me.view_channel and me.send_messages and me.embed_links):
            await inter.response.send_message(
                f"I can't post in {channel.mention}. Give me View Channel, Send Messages and "
                "Embed Links there (for a private channel, add me to it).", ephemeral=True)
            return
        self.store.create_club(channel.id, inter.guild_id, name.strip(), core.ET)
        notes = []
        if channel.permissions_for(inter.guild.default_role).view_channel:
            notes.append("🔓 Everyone in the server can see this channel, so they'll see its "
                         "meetings too. To limit it to members, make the channel private "
                         "(Edit Channel → Permissions → Private Channel) and add the members or a role.")
        else:
            notes.append("🔒 This channel is private: only people who can see it will see its meetings.")
        if not me.mention_everyone:
            notes.append("⚠️ I don't have **Mention @everyone** here, so pings won't notify "
                         "anyone. Grant it, or use `/club settings ping_role:`.")
        await inter.response.send_message(
            f"✅ {channel.mention} is now **{name}**.\n" + "\n".join(notes) +
            "\nNext: `/meeting add` for a one-off, or `/meeting weekly` for a recurring meeting.",
            ephemeral=True)

    @app_commands.command(description="Change this club's settings")
    @app_commands.describe(
        rsvp_days="How many days ahead weekly RSVP cards are posted",
        ping_role="Ping this role instead of @everyone for new meetings",
        ping_everyone="Go back to pinging @everyone in the channel")
    @is_organizer()
    async def settings(self, inter: discord.Interaction,
                       rsvp_days: app_commands.Range[int, 0, 27] | None = None,
                       ping_role: discord.Role | None = None, ping_everyone: bool = False):
        if not await need_club(self.store, inter):
            return
        fields = {}
        if rsvp_days is not None:
            fields["rsvp_days"] = rsvp_days
        if ping_role:
            fields["ping_role_id"] = ping_role.id
        elif ping_everyone:
            fields["ping_role_id"] = None
        self.store.update_club(inter.channel_id, **fields)
        await self._status(inter, prefix="✅ Saved.\n")

    @app_commands.command(description="Show this club's setup")
    async def status(self, inter: discord.Interaction):
        if await need_club(self.store, inter):
            await self._status(inter)

    async def _status(self, inter: discord.Interaction, prefix: str = ""):
        c = self.store.club(inter.channel_id)
        sched = self.store.weekly(inter.channel_id)
        weekly = (f"{core.WEEKDAYS[sched.weekday].capitalize()}s at {sched.at:%I:%M %p} ET"
                  if sched else "none")
        up = pick_meeting(self.store, inter, None)
        book = self.store.book(inter.channel_id)
        lines = [
            f"**{c['name']}** in <#{c['channel_id']}> · Eastern time",
            f"**New-meeting ping:** {'<@&%d>' % c['ping_role_id'] if c['ping_role_id'] else '@everyone'}",
            "**Reminder:** 2 days before, for meetings set more than 24h ahead",
            f"**Weekly cards:** posted {c['rsvp_days']} days ahead",
            f"**Weekly meeting:** {weekly}",
            f"**Next meeting:** {core.et_str(utc(up['at_ts'])) + ' — ' + up['title'] if up else 'none'}",
            f"**Book:** {book['title'] if book else 'none'}",
        ]
        await inter.response.send_message(prefix + "\n".join(lines), ephemeral=True)

    @app_commands.command(name="list", description="Clubs in this server that you can see")
    async def list_(self, inter: discord.Interaction):
        now_ts = int(datetime.now(timezone.utc).timestamp())
        lines = []
        for c in self.store.clubs():
            ch = inter.guild.get_channel(c["channel_id"]) if c["guild_id"] == inter.guild_id else None
            if not ch or not ch.permissions_for(inter.user).view_channel:
                continue  # private club you're not in: stays invisible
            up = self.store.upcoming(c["channel_id"], now_ts, 1)
            nxt = f"next: {up[0]['title']} {core.ts(utc(up[0]['at_ts']), 'R')}" if up else "no meetings"
            lines.append(f"• **{c['name']}** {ch.mention} — {nxt}")
        await inter.response.send_message("\n".join(lines) or "No clubs you can see.", ephemeral=True)

    @app_commands.command(description="Ping everyone in this club with a message")
    @is_organizer()
    async def ping(self, inter: discord.Interaction, message: app_commands.Range[str, 1, 1800]):
        club = await need_club(self.store, inter)
        if not club:
            return
        mention, allowed = club_mention(club)
        await inter.response.send_message(f"{mention}\n📣 {message}", allowed_mentions=allowed)

    @app_commands.command(description="Stop using this channel as a club (deletes its meetings and book)")
    @app_commands.describe(confirm="Set to True to confirm")
    @is_organizer()
    async def remove(self, inter: discord.Interaction, confirm: bool):
        if not await need_club(self.store, inter):
            return
        if not confirm:
            await inter.response.send_message("Nothing removed.", ephemeral=True)
            return
        self.store.delete_club(inter.channel_id)
        await inter.response.send_message("Club removed from this channel.", ephemeral=True)


timezone_utc = timezone.utc  # `timezone` is shadowed by command parameters above


# ------------------------------------------------------------- /meeting

class MeetingGroup(app_commands.Group):
    def __init__(self, store: Store):
        super().__init__(name="meeting", description="Create meetings and RSVP", guild_only=True)
        self.store = store

    @app_commands.command(description="Create a meeting and post an RSVP card (Eastern time)")
    @app_commands.describe(
        title="e.g. Honor and Swag raid",
        when="Minutes from now (90) or a time: 6:30pm, tomorrow 7pm, fri 7pm, 12/5 6:30pm",
        note="Optional note shown on the card",
        repeat="Number of sessions, e.g. 3 to meet three times (default 1)",
        every="How often it repeats (default weekly)")
    @app_commands.choices(every=[app_commands.Choice(name=v, value=k) for k, v in core.CADENCES.items()])
    async def add(self, inter: discord.Interaction, title: app_commands.Range[str, 1, 100],
                  when: str, note: app_commands.Range[str, 1, 500] | None = None,
                  repeat: app_commands.Range[int, 1, 26] = 1,
                  every: app_commands.Choice[str] | None = None):
        club = await need_club(self.store, inter)
        if not club:
            return
        now = datetime.now(timezone.utc)
        try:
            at = core.parse_when(when, now)
        except ValueError as e:
            await inter.response.send_message(str(e), ephemeral=True)
            return
        title = title.strip()
        if repeat == 1:
            ids = [self.store.add_meeting(inter.channel_id, int(at.timestamp()), title, "one_off",
                                          inter.user.id, note=note, created_ts=int(now.timestamp()))]
            remind = core.reminder_time(at, now)
            extra = (f" Reminder goes out {core.et_str(remind)}." if remind
                     else " No reminder (it's less than 24h away).")
            msg = f"✅ Created **{title}** for {core.et_str(at)}.{extra}"
        else:
            cadence = every.value if every else "weekly"
            dates = core.series_dates(at, repeat, cadence)
            ids = self.store.add_series(inter.channel_id, [int(d.timestamp()) for d in dates],
                                        title, inter.user.id, note, int(now.timestamp()))
            lines = "\n".join(f"{i}. {core.et_str(d)}" for i, d in enumerate(dates, 1))
            msg = (f"✅ Created **{title}**: {repeat} sessions, {core.CADENCES[cadence].lower()}.\n"
                   f"{lines}\nThe first card is posted now; each later card posts "
                   f"{club['rsvp_days']} days before its session. Reminders go out 2 days before "
                   "sessions that are more than 24h away.")
        await inter.response.send_message(msg, ephemeral=True)
        await inter.client.post_card(ids[0])

    @app_commands.command(description="Set a recurring weekly meeting (RSVP cards post automatically)")
    @app_commands.describe(day="Day of the week", time="e.g. 19:00 or 7pm",
                           title="Defaults to the club name")
    @app_commands.choices(day=DAY_CHOICES)
    @is_organizer()
    async def weekly(self, inter: discord.Interaction, day: app_commands.Choice[int], time: str,
                     title: app_commands.Range[str, 1, 100] | None = None):
        club = await need_club(self.store, inter)
        if not club:
            return
        try:
            sched = core.WeeklySchedule(day.value, core.parse_time(time), core.ET)
        except ValueError as e:
            await inter.response.send_message(str(e), ephemeral=True)
            return
        self.store.set_weekly(inter.channel_id, sched, title)
        now = datetime.now(timezone_utc)
        nxt = core.weekly_occurrences(sched, now, 1)[0]
        await inter.response.send_message(
            f"✅ **{title or club['name']}** every **{day.name}** at **{sched.at:%I:%M %p} ET**. "
            f"Next: {core.et_str(nxt)}.\n"
            f"RSVP cards post {club['rsvp_days']} days before each one.")
        await inter.client.tick_club(inter.channel_id, now)

    @app_commands.command(name="clear-weekly", description="Stop the recurring weekly meeting")
    @is_organizer()
    async def clear_weekly(self, inter: discord.Interaction):
        if not await need_club(self.store, inter):
            return
        self.store.set_weekly(inter.channel_id, None, None)
        await inter.response.send_message("✅ Weekly meeting removed. One-off meetings are kept.")
        await inter.client.tick_club(inter.channel_id, datetime.now(timezone_utc))

    @app_commands.command(description="Cancel a meeting (organizers, or whoever created it)")
    @app_commands.describe(meeting="Defaults to the next meeting",
                           all_remaining="For repeating meetings: also cancel every later session")
    @app_commands.autocomplete(meeting=meeting_autocomplete)
    async def cancel(self, inter: discord.Interaction, meeting: str | None = None,
                     all_remaining: bool = False):
        if not await need_club(self.store, inter):
            return
        m = pick_meeting(self.store, inter, meeting)
        if not m:
            await inter.response.send_message("No such upcoming meeting.", ephemeral=True)
            return
        if not (organizer(inter) or m["created_by"] == inter.user.id):
            await inter.response.send_message("Only organizers or the meeting's creator can cancel it.",
                                              ephemeral=True)
            return
        targets = self.store.remaining_series(m) if all_remaining else [m]
        for t in targets:
            self.store.cancel_meeting(t["id"])
        if len(targets) > 1:
            what = f"**{m['title']}**: {len(targets)} remaining sessions"
        else:
            what = f"**{display_title(m)}** on {core.et_str(utc(m['at_ts']))}"
        # Reply first (Discord wants an answer within 3s), then update the cards.
        await inter.response.send_message(f"🚫 {what} cancelled by {inter.user.mention}.")
        for t in targets:
            await inter.client.refresh_card(t["id"])


# ----------------------------------------------------------------- /book

class BookGroup(app_commands.Group):
    def __init__(self, store: Store):
        super().__init__(name="book", description="This club's book and reading checkpoints",
                         guild_only=True)
        self.store = store

    def _default_start(self, club) -> date:
        up = pick_meeting_raw(self.store, club["channel_id"])
        return utc(up["at_ts"]).astimezone(ET).date() if up else now_in().date() + timedelta(days=7)

    async def _start(self, inter: discord.Interaction, title: str, labels: list[str],
                     start_date: str | None):
        club = await need_club(self.store, inter)
        if not club:
            return
        if (book := self.store.book(inter.channel_id)):
            await inter.response.send_message(
                f"*{book['title']}* is already in progress. Checkpoints are set once per book — "
                "run `/book end` first to replace it.", ephemeral=True)
            return
        try:
            start = core.parse_date(start_date) if start_date else self._default_start(club)
        except ValueError as e:
            await inter.response.send_message(str(e), ephemeral=True)
            return
        self.store.start_book(inter.channel_id, title.strip(), start, labels, inter.user.id)
        await inter.response.send_message(f"📚 New book: **{title}**",
                                          embed=schedule_embed(self.store, club))

    @app_commands.command(description="Start a book and set its weekly checkpoints (set once)")
    @app_commands.describe(
        title="Book title",
        checkpoints="One per week, separated by semicolons: Ch 1-4; Ch 5-9; Ch 10-14",
        start_date="When week 1's checkpoint is due, YYYY-MM-DD (default: next meeting)")
    @is_organizer()
    async def start(self, inter: discord.Interaction, title: app_commands.Range[str, 1, 200],
                    checkpoints: str, start_date: str | None = None):
        try:
            labels = core.parse_checkpoints(checkpoints)
        except ValueError as e:
            await inter.response.send_message(str(e), ephemeral=True)
            return
        await self._start(inter, title, labels, start_date)

    @app_commands.command(description="What to read for the next meeting")
    async def now(self, inter: discord.Interaction):
        club = await need_club(self.store, inter)
        if not club:
            return
        book = self.store.book(inter.channel_id)
        if not book:
            await inter.response.send_message("No book in progress.", ephemeral=True)
            return
        cp = checkpoint_for(self.store, inter.channel_id, now_in(club).date())
        if not cp:
            await inter.response.send_message(f"🎉 *{book['title']}* is finished — all checkpoints passed!")
            return
        i, label, due = cp
        total = len(self.store.checkpoints(inter.channel_id))
        await inter.response.send_message(
            f"📖 *{book['title']}* — week {i + 1} of {total}\n"
            f"Read through **{label}** by **{due:%A, %b %d}**.")

    @app_commands.command(description="Show the full reading schedule")
    async def schedule(self, inter: discord.Interaction):
        club = await need_club(self.store, inter)
        if not club:
            return
        if not self.store.book(inter.channel_id):
            await inter.response.send_message("No book in progress.", ephemeral=True)
            return
        await inter.response.send_message(embed=schedule_embed(self.store, club))

    @app_commands.command(description="Look up a specific week's checkpoint")
    async def checkpoint(self, inter: discord.Interaction, week: app_commands.Range[int, 1, 52]):
        if not await need_club(self.store, inter):
            return
        book, labels = self.store.book(inter.channel_id), self.store.checkpoints(inter.channel_id)
        if not book:
            await inter.response.send_message("No book in progress.", ephemeral=True)
            return
        if week > len(labels):
            await inter.response.send_message(f"This book only has {len(labels)} weeks.", ephemeral=True)
            return
        due = core.checkpoint_due_dates(date.fromisoformat(book["start_date"]), len(labels))[week - 1]
        await inter.response.send_message(
            f"📖 *{book['title']}* — week {week}: **{labels[week - 1]}** (due {due:%a %b %d})")

    @app_commands.command(description="Finish or abandon the current book (clears its checkpoints)")
    @is_organizer()
    async def end(self, inter: discord.Interaction):
        if not await need_club(self.store, inter):
            return
        book = self.store.book(inter.channel_id)
        if not book:
            await inter.response.send_message("No book in progress.", ephemeral=True)
            return
        self.store.end_book(inter.channel_id)
        await inter.response.send_message(f"📕 Closed *{book['title']}*. Start the next with `/book start`.")


def pick_meeting_raw(store: Store, channel_id: int):
    up = store.upcoming(channel_id, int(datetime.now(timezone.utc).timestamp()), 1)
    return up[0] if up else None


def schedule_embed(store: Store, club) -> discord.Embed:
    cid = club["channel_id"]
    book, labels = store.book(cid), store.checkpoints(cid)
    start = date.fromisoformat(book["start_date"])
    cur = core.current_checkpoint_index(start, len(labels), now_in(club).date())
    rows = []
    for i, (label, due) in enumerate(zip(labels, core.checkpoint_due_dates(start, len(labels)))):
        mark = "➡️" if i == cur else ("✅" if cur is None or i < cur else "▫️")
        rows.append(f"{mark} **Week {i + 1}** · {due:%a %b %d} — {label}")
    embed = discord.Embed(title=f"📖 {book['title']}", description="\n".join(rows),
                          color=discord.Color.teal())
    embed.set_footer(text="Set once at the start of the book. Organizers can /book end to reset.")
    return embed


# ------------------------------------------------------------------ main

def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    token = os.getenv("DISCORD_TOKEN")
    if not token:
        raise SystemExit("Set DISCORD_TOKEN in a .env file (see .env.example).")
    bot = ClubBot(Store(os.getenv("CLUBBOT_DB", "clubs.sqlite")))

    @bot.tree.error
    async def on_error(inter: discord.Interaction, error: app_commands.AppCommandError):
        msg = str(error) if isinstance(error, app_commands.CheckFailure) else "Something went wrong."
        if not isinstance(error, app_commands.CheckFailure):
            log.exception("Command error", exc_info=error)
        send = inter.followup.send if inter.response.is_done() else inter.response.send_message
        await send(msg, ephemeral=True)

    bot.run(token, log_handler=None)


if __name__ == "__main__":
    main()
