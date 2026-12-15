FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    FASTING_DB=/data/fasting.db \
    UPLOAD_DIR=/data/uploads

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py .
COPY templates/ templates/
COPY static/ static/

# /data owned by the app user, so a fresh named volume inherits writable ownership.
RUN mkdir -p /data/uploads && chown -R 1000:1000 /data

# Runs as a non-root user; compose sets the UID/GID to match the owner of ./data.
USER 1000:1000
EXPOSE 5000

HEALTHCHECK --interval=60s --timeout=5s --start-period=10s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:5000/healthz', timeout=4)"

# One worker keeps SQLite writes and the calendar-feed cache in a single process;
# threads handle concurrent requests from phone + laptop.
# The control socket (gunicorn 25+) would need a writable /app; it isn't used here.
CMD ["gunicorn", "--bind", "0.0.0.0:5000", "--workers", "1", "--threads", "8", \
     "--no-control-socket", "--access-logfile", "-", "app:app"]
