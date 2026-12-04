FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    CLUBBOT_DB=/data/clubs.sqlite

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY core.py storage.py bot.py ./

# The database lives in /data, mounted from the host so it survives rebuilds.
# (Runs as root inside the container so a host-created ./data folder is always writable.)
RUN mkdir -p /data
VOLUME ["/data"]

CMD ["python", "bot.py"]
