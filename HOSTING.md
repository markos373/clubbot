# Hosting the Club Meetings Bot

A small Python Discord bot for club meetings, RSVPs and reminders. It has no web ports
and accepts no inbound traffic, and it uses about 50 MB of RAM. It only needs outbound
internet access and to stay running. See README.md for what it does and its commands.

## 1. Create your Discord bot (one time, ~5 minutes)

1. Go to https://discord.com/developers/applications and click **New Application**, then name it.
2. On the **Bot** tab, click **Reset Token** and copy the token. It's the bot's password, so keep it private.
3. Go to **OAuth2 → URL Generator**:
   - Tick the scopes `bot` and `applications.commands`.
   - Tick the bot permissions **View Channels**, **Send Messages**, **Embed Links**,
     **Read Message History** and **Mention Everyone**.
   - Open the generated URL and add the bot to your server.
4. Get your server ID. In Discord, turn on Settings → Advanced → Developer Mode, then
   right-click the server and choose **Copy Server ID**.

No privileged intents are needed.

## 2. Configure

```bash
unzip clubbot.zip -d clubbot && cd clubbot
cp .env.example .env
nano .env
```

In `.env`:
- Paste the token after `DISCORD_TOKEN=`.
- Uncomment `GUILD_IDS=` and put your server ID after it. This makes slash commands
  appear right away. Separate several servers with commas.

## 3a. Run with Docker (recommended)

```bash
docker compose up -d --build
docker compose logs -f        # should say "Logged in as <your bot> in N server(s)"
```

`restart: unless-stopped` brings the bot back after crashes and reboots.

- Data (clubs, meetings, RSVPs, books) lives in `./data/clubs.sqlite`. Back up that folder.
- To stop: `docker compose down`. To restart: `docker compose restart`.
- To update to a new zip, replace the `.py` files, then run `docker compose up -d --build`.
  Keep `.env` and `data/`.

On Unraid, TrueNAS or Portainer you can paste `docker-compose.yml` in as a stack instead,
with the build pointed at this folder.

## 3b. Or run on plain Linux with systemd (no Docker)

This needs Python 3.10–3.12. Run these commands from the unzipped folder.

```bash
sudo useradd --system --create-home clubbot
sudo mkdir -p /opt/clubbot && sudo cp -r . /opt/clubbot && cd /opt/clubbot
sudo python3 -m venv .venv
sudo .venv/bin/pip install -r requirements.txt
echo "CLUBBOT_DB=/opt/clubbot/data/clubs.sqlite" | sudo tee -a .env
sudo mkdir -p data && sudo chown -R clubbot:clubbot /opt/clubbot
sudo chmod 600 .env
sudo cp deploy/clubbot.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now clubbot
journalctl -u clubbot -f
```

## 4. Make a club

1. Make a **private** channel and add the members.
2. Add the bot to that channel: Edit Channel → Permissions → add the bot.
3. In the channel, run `/club setup name:Book Club`. This needs Manage Server or Manage Channels.
4. Try it out with `/meeting add title:Test when:30`.

If new commands or options don't show up, press Ctrl+R in Discord to reload.

## Notes

- **Only run one copy per token.** Two copies send double reminders.
- If the token ever leaks, go to the Developer Portal, click Bot → Reset Token, and put the
  new token in `.env`.
- Optional self-test (in the 3b venv): `.venv/bin/pip install pytest && .venv/bin/pytest -q`
