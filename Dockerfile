FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UPLOAD_DIR=/data/uploads

# DejaVu gives the PDF report real ✓, – and → glyphs (core PDF fonts are Latin-1 only).
RUN apt-get update && apt-get install -y --no-install-recommends fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py overview.py report.py ./
COPY scripts/ scripts/
COPY templates/ templates/
COPY static/ static/

# /data owned by the app user, so a fresh named volume inherits writable ownership.
RUN mkdir -p /data/uploads && chown -R 1000:1000 /data

# Runs as a non-root user; compose sets the UID/GID to match the owner of ./data.
USER 1000:1000
EXPOSE 5000

HEALTHCHECK --interval=60s --timeout=5s --start-period=10s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:5000/healthz', timeout=4)"

# One worker keeps the calendar-feed cache in a single process; threads handle
# concurrent requests from phone + laptop, with a small Postgres connection pool.
# The control socket (gunicorn 25+) would need a writable /app; it isn't used here.
CMD ["gunicorn", "--bind", "0.0.0.0:5000", "--workers", "1", "--threads", "8", \
     "--no-control-socket", "--access-logfile", "-", "app:app"]
