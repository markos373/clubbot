"""Build dist/clubbot.zip to hand to whoever hosts the bot.

Never includes .env (the token), the virtualenv or the database: the host starts
fresh with their own bot. Add --with-data to include a snapshot of clubs.sqlite.
Text files get Unix line endings so they work on a Linux server.

    .venv\\Scripts\\python package.py
"""
import sqlite3
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).parent
FILES = [
    "bot.py", "core.py", "storage.py", "requirements.txt", ".env.example",
    "Dockerfile", "docker-compose.yml", ".dockerignore", "deploy/clubbot.service",
    "HOSTING.md", "README.md", "test_core.py", "test_bot.py",
]
BLOCKED = {".env"}


def main() -> None:
    out = ROOT / "dist" / "clubbot.zip"
    out.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name in FILES:
            assert Path(name).name not in BLOCKED
            data = (ROOT / name).read_bytes().replace(b"\r\n", b"\n")
            z.writestr(name, data)
        db = ROOT / "clubs.sqlite"
        if db.exists() and "--with-data" in sys.argv:
            snap = ROOT / "dist" / "clubs.snapshot.sqlite"
            snap.unlink(missing_ok=True)
            src, dst = sqlite3.connect(db), sqlite3.connect(snap)
            src.backup(dst)  # consistent copy even if the bot is running
            src.close(), dst.close()
            z.write(snap, "data/clubs.sqlite")
            snap.unlink()
    print(f"Wrote {out} ({out.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
