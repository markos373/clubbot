# Club Meetings Bot

A Discord bot for running groups in a server (a book club, a game night, anything else):
meeting times, RSVP cards with Going / Maybe / Can't buttons, reminders, and weekly
reading checkpoints for book clubs.

## How privacy works: one channel = one club

Each club lives in its own channel. Make the channel **private** and add the members (or a
role). Everything the bot does for that club happens in that channel:

- RSVP cards, reminders and pings are posted there, so only people who can see the channel see them.
- Commands act on the channel you run them in. You can't look up another club's meetings
  from outside its channel.
- `/club list` shows only the clubs whose channels you can see.

So `#book-club` (private: the readers) and `#honor-and-swag` (private: the gamers) are two
separate clubs. Pat isn't in `#honor-and-swag`, so Pat never sees its meetings.

## 1. Create the bot (one time, ~5 minutes)

1. Go to https://discord.com/developers/applications → **New Application** → name it.
2. **Bot** tab → **Reset Token** → copy the token.
3. Copy `.env.example` to `.env` and paste the token after `DISCORD_TOKEN=`.
4. **OAuth2 → URL Generator**: tick scopes `bot` and `applications.commands`, then bot permissions
   **View Channels**, **Send Messages**, **Embed Links**, **Read Message History**, **Mention Everyone**.
   Open the generated URL and add the bot to your server.
5. For each **private** channel, add the bot to it (Edit Channel → Permissions → add the bot).

No privileged intents are needed.

## 2. Run it

```powershell
cd C:\bookclub-bot
.\.venv\Scripts\python bot.py
```

(First time on another machine: `python -m venv .venv` then
`.\.venv\Scripts\python -m pip install -r requirements.txt`.)

The bot has to keep running to post cards and reminders: leave it on an always-on PC or host
it somewhere that runs Python (a Raspberry Pi, a small VPS, Railway, fly.io…).

Slash commands can take a minute to appear the first time. For instant updates while testing,
set `GUILD_IDS` in `.env` to your server's ID (comma-separate several).

## 3. Use it

All times are **US Eastern** (EST/EDT).

**Set up a club** (organizers: Manage Server or Manage Channels), in the club's channel:

| Command | What it does |
|---|---|
| `/club setup name:Honor and Swag` | Make this channel a club. Warns you if the channel is public |
| `/club settings ...` | How early weekly cards post; ping a role instead of @everyone |
| `/club ping message:...` | Ping everyone in the club |
| `/club remove confirm:True` | Stop using the channel as a club |
| `/club status`, `/club list` | This club's setup; clubs you can see (anyone) |

**Meetings and RSVP:**

| Command | Who | What it does |
|---|---|---|
| `/meeting add title:Raid when:90 note:Bring snacks` | Any member | Meeting 90 minutes from now, posts an RSVP card |
| `/meeting add title:Raid when:fri 6:30pm` | Any member | `when` also takes `6:30pm`, `tomorrow 7pm`, `12/5 6:30pm`, `2h`, `3d` |
| `/meeting add title:Dune when:thu 7pm repeat:3 every:Weekly` | Any member | 3 sessions, same time each week ("Dune · Session 1 of 3"…). Also daily, every 2 weeks, monthly |
| `/meeting weekly day:Thursday time:7pm` | Organizer | Recurring meeting. A card posts automatically 3 days before each one |
| `/meeting cancel` | Organizer or creator | Cancel the next meeting (or pick one). `all_remaining:True` cancels the rest of a series |
| `/meeting clear-weekly` | Organizer | Stop the recurring meeting |

For repeating meetings, the first card posts right away and each later card posts 3 days
before its session (change with `/club settings rsvp_days`). For a book split into sections,
create the sessions weekly, then `/book start` with one checkpoint per section: each
session's card shows the section to read.

A plain number in `when` is minutes from now. A time on its own means today, or tomorrow
if it has already passed. The RSVP card shows the time in ET, the note, and everyone under
**Going / Maybe / Can't make it**, updating live as people tap.

**Pings:**
- New meeting card: everyone in the club channel (or the club's role).
- One reminder, **2 days before**, only for meetings set up more than 24 hours ahead. It
  pings the people who said Going or Maybe (everyone, if nobody has answered). A meeting set
  24–48 hours ahead gets its reminder 24 hours before instead. Nothing else pings.

**Book clubs** (any club can have one book at a time):

| Command | Who | What it does |
|---|---|---|
| `/book start title:Dune checkpoints:Ch 1-8; Ch 9-16; Ch 17-24` | Organizer | One checkpoint per week, set once |
| `/book end` | Organizer | Close the book (the only way to change checkpoints) |
| `/book now` | Anyone | What to read for the next meeting |
| `/book schedule` | Anyone | Full schedule with progress |
| `/book checkpoint week:3` | Anyone | One week's checkpoint |

Week 1 is due on `start_date` (default: the next meeting), each later week 7 days after the
last. RSVP cards in a book club show that week's checkpoint.

Data lives in `clubs.sqlite` next to the bot.

## Tests

```powershell
.\.venv\Scripts\python -m pytest -q
```
