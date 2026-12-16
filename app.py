"""Health & fasting tracker — Flask + PostgreSQL.

Timestamps are timestamptz (the session runs in UTC) and go to the browser as
ISO-8601 strings; the browser renders local time. Photos live on disk in
UPLOAD_DIR, the database holds only their filenames.
"""
import atexit
import os
import threading
import time
import urllib.request
import uuid
from datetime import date, datetime, timedelta, timezone

import psycopg
from dotenv import load_dotenv
from flask import Flask, Response, abort, jsonify, render_template, request, send_from_directory
from flask.json.provider import DefaultJSONProvider
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

import overview
import report

load_dotenv()

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://fasting:fasting@localhost:5432/fasting")
DEFAULT_GOAL_HOURS = 16.0
# A fast is "extended" when its goal or its actual length reaches this many hours.
EXTENDED_HOURS = float(os.environ.get("EXTENDED_HOURS", 24))
WEIGHT_UNIT = os.environ.get("WEIGHT_UNIT", "lb")
DISTANCE_UNIT = os.environ.get("DISTANCE_UNIT", "mi")
# One or more private iCal addresses (Google Calendar → Settings → "Secret address in iCal format"),
# comma-separated. A local file path also works (handy for testing).
ICS_SOURCES = [s.strip() for s in os.environ.get("GCAL_ICS_URL", "").split(",") if s.strip()]
ICS_CACHE_SECONDS = 600
UPLOAD_DIR = os.environ.get("UPLOAD_DIR", os.path.join(os.path.dirname(__file__), "uploads"))


class JSONProvider(DefaultJSONProvider):
    """datetimes as ISO-8601 UTC (Flask's default is an HTTP date), dates as YYYY-MM-DD."""

    @staticmethod
    def default(o):
        if isinstance(o, datetime):
            return o.astimezone(timezone.utc).isoformat(timespec="seconds")
        if isinstance(o, date):
            return o.isoformat()
        return DefaultJSONProvider.default(o)


app = Flask(__name__)
app.json = JSONProvider(app)
app.config["MAX_CONTENT_LENGTH"] = 15 * 1024 * 1024   # photos are downscaled in the browser first

# ------------------------------------------------------------ Cloudflare Access
# Defence in depth behind Cloudflare Access: when both values are set, every request
# must carry a valid Access token (Cloudflare adds it after login), so the app refuses
# traffic that reaches it without going through Access, e.g. directly on the LAN.
CF_TEAM_DOMAIN = os.environ.get("CF_ACCESS_TEAM_DOMAIN", "").strip().removeprefix("https://").rstrip("/")
CF_AUD = os.environ.get("CF_ACCESS_AUD", "").strip()
if bool(CF_TEAM_DOMAIN) != bool(CF_AUD):
    raise RuntimeError("Set both CF_ACCESS_TEAM_DOMAIN and CF_ACCESS_AUD, or neither.")

if CF_AUD:
    import jwt  # PyJWT

    _cf_keys = jwt.PyJWKClient(f"https://{CF_TEAM_DOMAIN}/cdn-cgi/access/certs", cache_keys=True)

    @app.before_request
    def require_cloudflare_access():
        if request.path == "/healthz":          # container health check, no data
            return None
        token = request.headers.get("Cf-Access-Jwt-Assertion") or request.cookies.get("CF_Authorization")
        if not token:
            abort(403)
        try:
            key = _cf_keys.get_signing_key_from_jwt(token).key
            jwt.decode(token, key, algorithms=["RS256"], audience=CF_AUD, issuer=f"https://{CF_TEAM_DOMAIN}")
        except Exception:
            abort(403)
        return None


# --------------------------------------------------------------------------- db
SCHEMA = """
CREATE TABLE IF NOT EXISTS fasts (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    start_utc     timestamptz NOT NULL,
    end_utc       timestamptz,                 -- NULL while the fast is active
    goal_hours    double precision NOT NULL CHECK (goal_hours > 0),
    planned_meal  timestamptz,                 -- planned first-feeding time, optional
    note          text,
    CHECK (end_utc IS NULL OR end_utc > start_utc)
);
-- At most one active fast.
CREATE UNIQUE INDEX IF NOT EXISTS one_active_fast ON fasts ((end_utc IS NULL)) WHERE end_utc IS NULL;
CREATE INDEX IF NOT EXISTS fasts_end_idx ON fasts (end_utc DESC);

CREATE TABLE IF NOT EXISTS weights (
    id      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    ts      timestamptz NOT NULL,
    weight  double precision NOT NULL CHECK (weight > 0),
    note    text
);
CREATE INDEX IF NOT EXISTS weights_ts_idx ON weights (ts DESC);

CREATE TABLE IF NOT EXISTS exercises (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    ts            timestamptz NOT NULL,
    kind          text NOT NULL,               -- walk, run, bike, strength, other
    duration_min  double precision,
    distance      double precision,
    note          text,
    source        text                         -- 'manual', 'shortcut', ...
);
CREATE INDEX IF NOT EXISTS exercises_ts_idx ON exercises (ts DESC);

CREATE TABLE IF NOT EXISTS why_items (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind         text NOT NULL CHECK (kind IN ('statement', 'photo', 'goal')),
    title        text,                         -- statement text / photo caption / goal
    body         text,
    image        text UNIQUE,                  -- stored filename (photos)
    target_date  date,
    done         boolean NOT NULL DEFAULT false,
    created_ts   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS events (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    title       text NOT NULL,
    all_day     boolean NOT NULL DEFAULT false,
    start_ts    timestamptz,                   -- timed events
    start_date  date,                          -- all-day events
    CHECK ((all_day AND start_date IS NOT NULL) OR (NOT all_day AND start_ts IS NOT NULL))
);

-- Manual order within each kind of Why item (added after the first release).
ALTER TABLE why_items ADD COLUMN IF NOT EXISTS position integer;
-- Items without a position go after the ordered ones, newest first (the old display order).
UPDATE why_items w SET position = n.pos
FROM (SELECT id,
             COALESCE((SELECT max(position) FROM why_items m WHERE m.kind = x.kind), 0)
             + row_number() OVER (PARTITION BY kind ORDER BY created_ts DESC, id DESC) AS pos
      FROM why_items x WHERE position IS NULL) n
WHERE w.id = n.id;
"""

pool = ConnectionPool(
    DATABASE_URL,
    min_size=1,
    max_size=10,
    kwargs={"row_factory": dict_row, "autocommit": True, "options": "-c TimeZone=UTC"},
    open=False,
)


def q(sql, params=(), one=False):
    """Run one statement; return rows as dicts (or the first row / None with one=True)."""
    with pool.connection() as conn:
        cur = conn.execute(sql, params)
        rows = cur.fetchall() if cur.description else []
    return (rows[0] if rows else None) if one else rows


def init_db(timeout=60):
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    pool.open(wait=True, timeout=timeout)   # waits for the database container to accept connections
    atexit.register(pool.close)
    with pool.connection() as conn:
        conn.execute("SELECT pg_advisory_lock(7461)")     # one process creates the schema at a time
        try:
            conn.execute(SCHEMA)
        finally:
            conn.execute("SELECT pg_advisory_unlock(7461)")


# ---------------------------------------------------------------------- helpers
def now_utc():
    return datetime.now(timezone.utc).replace(microsecond=0)


def parse_ts(value):
    """Accept an ISO string from the client (with offset or 'Z'); return an aware UTC datetime or None."""
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("timestamp must include a timezone offset")
    return dt.astimezone(timezone.utc).replace(microsecond=0)


def parse_date(value):
    return date.fromisoformat(str(value))


def opt_float(value):
    return None if value in (None, "") else float(value)


def opt_str(value):
    value = (value or "").strip() if isinstance(value, str) else value
    return value or None


def get_row(table, row_id):
    return q(f"SELECT * FROM {table} WHERE id = %s", (row_id,), one=True)


def active_fast():
    return q("SELECT * FROM fasts WHERE end_utc IS NULL", one=True)


def bad(msg, code=400):
    return jsonify(error=msg), code


def insert(table, fields):
    cols = ", ".join(fields)
    marks = ", ".join(["%s"] * len(fields))
    return q(f"INSERT INTO {table} ({cols}) VALUES ({marks}) RETURNING *", tuple(fields.values()), one=True)


def update(table, row_id, fields):
    if fields:
        sets = ", ".join(f"{k} = %s" for k in fields)
        q(f"UPDATE {table} SET {sets} WHERE id = %s", (*fields.values(), row_id))
    return get_row(table, row_id)


# ------------------------------------------------------------------------ pages
@app.get("/")
def index():
    return render_template("index.html")


@app.get("/healthz")
def healthz():
    q("SELECT 1")
    return "ok"


@app.get("/api/config")
def config():
    return jsonify(
        weight_unit=WEIGHT_UNIT,
        distance_unit=DISTANCE_UNIT,
        default_goal_hours=DEFAULT_GOAL_HOURS,
        extended_hours=EXTENDED_HOURS,
        calendar_feed=bool(ICS_SOURCES),
        email_enabled=report.email_configured(),
        report_recipients=report.RECIPIENTS,
    )


# ------------------------------------------------------------------------ fasts
@app.get("/api/state")
def state():
    """Active fast + completed fasts (newest first)."""
    limit = min(int(request.args.get("limit", 400)), 2000)
    history = q("SELECT * FROM fasts WHERE end_utc IS NOT NULL ORDER BY end_utc DESC LIMIT %s", (limit,))
    return jsonify(
        server_now=now_utc(),
        active=active_fast(),
        history=history,
        default_goal_hours=DEFAULT_GOAL_HOURS,
    )


@app.post("/api/fasts")
def start_fast():
    data = request.get_json(silent=True) or {}
    try:
        start = parse_ts(data.get("start")) or now_utc()
        planned = parse_ts(data.get("planned_meal"))
        goal = float(data.get("goal_hours") or DEFAULT_GOAL_HOURS)
    except ValueError as e:
        return bad(str(e))
    if start > now_utc():
        return bad("Start time can't be in the future.")
    try:
        row = insert("fasts", {"start_utc": start, "goal_hours": goal, "planned_meal": planned,
                               "note": opt_str(data.get("note"))})
    except psycopg.errors.UniqueViolation:
        return bad("A fast is already in progress.", 409)
    return jsonify(row), 201


@app.patch("/api/fasts/<int:fast_id>")
def update_fast(fast_id):
    """Edit any field. Sending {"end": "now"} ends an active fast."""
    row = get_row("fasts", fast_id)
    if not row:
        return bad("Not found", 404)
    data = request.get_json(silent=True) or {}
    fields = {}
    try:
        if "start" in data:
            fields["start_utc"] = parse_ts(data["start"])
        if "end" in data:
            fields["end_utc"] = now_utc() if data["end"] == "now" else parse_ts(data["end"])
        if "planned_meal" in data:
            fields["planned_meal"] = parse_ts(data["planned_meal"])
        if "goal_hours" in data:
            fields["goal_hours"] = float(data["goal_hours"])
        if "note" in data:
            fields["note"] = opt_str(data["note"])
    except ValueError as e:
        return bad(str(e))

    merged = {**row, **fields}
    if not merged["start_utc"]:
        return bad("Start time is required.")
    if merged["end_utc"] and merged["end_utc"] <= merged["start_utc"]:
        return bad("End must be after start.")
    try:
        return jsonify(update("fasts", fast_id, fields))
    except psycopg.errors.UniqueViolation:
        return bad("Another fast is already in progress.", 409)


@app.delete("/api/fasts/<int:fast_id>")
def delete_fast(fast_id):
    q("DELETE FROM fasts WHERE id = %s", (fast_id,))
    return "", 204


# ------------------------------------------------ simple CRUD: weights, exercises
# table -> ({api field: (column, converter)}, required api fields, sort column)
RESOURCES = {
    "weights": (
        {"ts": ("ts", parse_ts), "weight": ("weight", float), "note": ("note", opt_str)},
        ["ts", "weight"],
        "ts",
    ),
    "exercises": (
        {
            "ts": ("ts", parse_ts),
            "kind": ("kind", opt_str),
            "duration_min": ("duration_min", opt_float),
            "distance": ("distance", opt_float),
            "note": ("note", opt_str),
            "source": ("source", opt_str),
        },
        ["ts", "kind"],
        "ts",
    ),
}


def _convert(table, data, partial):
    spec, required, _ = RESOURCES[table]
    data = dict(data)
    if not partial:
        data.setdefault("ts", now_utc())
    fields = {}
    for key, (col, conv) in spec.items():
        if key in data:
            fields[col] = conv(data[key])
    for key in required:
        col = spec[key][0]
        if (not partial or key in data) and fields.get(col) in (None, ""):
            raise ValueError(f"{key} is required")
    return fields


def _register_crud(table):
    sort = RESOURCES[table][2]

    def list_rows():
        limit = min(int(request.args.get("limit", 500)), 5000)
        return jsonify(q(f"SELECT * FROM {table} ORDER BY {sort} DESC LIMIT %s", (limit,)))

    def create_row():
        try:
            fields = _convert(table, request.get_json(silent=True) or {}, partial=False)
            return jsonify(insert(table, fields)), 201
        except (ValueError, TypeError) as e:
            return bad(str(e))
        except psycopg.errors.CheckViolation:
            return bad("Value out of range.")

    def update_row(row_id):
        if not get_row(table, row_id):
            return bad("Not found", 404)
        try:
            return jsonify(update(table, row_id, _convert(table, request.get_json(silent=True) or {}, partial=True)))
        except (ValueError, TypeError) as e:
            return bad(str(e))
        except psycopg.errors.CheckViolation:
            return bad("Value out of range.")

    def delete_row(row_id):
        q(f"DELETE FROM {table} WHERE id = %s", (row_id,))
        return "", 204

    app.add_url_rule(f"/api/{table}", f"{table}_list", list_rows, methods=["GET"])
    app.add_url_rule(f"/api/{table}", f"{table}_create", create_row, methods=["POST"])
    app.add_url_rule(f"/api/{table}/<int:row_id>", f"{table}_update", update_row, methods=["PATCH"])
    app.add_url_rule(f"/api/{table}/<int:row_id>", f"{table}_delete", delete_row, methods=["DELETE"])


for _t in RESOURCES:
    _register_crud(_t)


# ----------------------------------------------------------------------- events
_ics_cache = {"at": 0.0, "cals": [], "error": None}
_ics_lock = threading.Lock()


def _load_calendars():
    """Fetch and parse the iCal feeds, cached for ICS_CACHE_SECONDS."""
    import icalendar

    with _ics_lock:
        if time.time() - _ics_cache["at"] < ICS_CACHE_SECONDS:
            return _ics_cache["cals"], _ics_cache["error"]
        cals, errors = [], []
        for src in ICS_SOURCES:
            try:
                if src.startswith(("http://", "https://", "webcal://")):
                    req = urllib.request.Request(src.replace("webcal://", "https://"),
                                                 headers={"User-Agent": "fasting-app"})
                    with urllib.request.urlopen(req, timeout=10) as resp:
                        raw = resp.read()
                else:
                    with open(src, "rb") as f:
                        raw = f.read()
                cals.append(icalendar.Calendar.from_ical(raw))
            except Exception as e:  # keep the app usable if a feed is down
                errors.append(f"{type(e).__name__}: {e}")
        _ics_cache.update(at=time.time(), cals=cals, error="; ".join(errors) or None)
        return cals, _ics_cache["error"]


def _feed_events(start, end):
    import recurring_ical_events

    cals, error = _load_calendars()
    out = []
    for cal in cals:
        for ev in recurring_ical_events.of(cal).between(start, end):
            dt = ev.get("DTSTART").dt
            all_day = not isinstance(dt, datetime)
            if not all_day and dt.tzinfo is None:   # floating time: treat as server-local
                dt = dt.astimezone()
            out.append({
                "id": None,
                "title": str(ev.get("SUMMARY", "(no title)")),
                "start": dt if all_day else dt.astimezone(timezone.utc),
                "all_day": all_day,
                "source": "google",
            })
    return out, error


def _event_sort_key(e):
    """All-day dates sort as 'YYYY-MM-DD', ahead of that day's timed events."""
    s = e["start"]
    return s.astimezone(timezone.utc).isoformat() if isinstance(s, datetime) else s.isoformat()


@app.get("/api/events")
def list_events():
    """Events between ?start=YYYY-MM-DD and ?end=YYYY-MM-DD (padded a day each side for timezones)."""
    try:
        start = date.fromisoformat(request.args["start"]) - timedelta(days=1)
        end = date.fromisoformat(request.args["end"]) + timedelta(days=1)
    except (KeyError, ValueError):
        return bad("start and end (YYYY-MM-DD) are required")

    rows = q(
        """SELECT * FROM events
           WHERE (NOT all_day AND start_ts >= %s AND start_ts < %s)
              OR (all_day AND start_date >= %s AND start_date < %s)""",
        (start, end, start, end),
    )
    events = [
        {"id": r["id"], "title": r["title"], "all_day": r["all_day"], "source": "local",
         "start": r["start_date"] if r["all_day"] else r["start_ts"]}
        for r in rows
    ]
    feed_error = None
    if ICS_SOURCES:
        feed, feed_error = _feed_events(start, end)
        events += feed
    events.sort(key=_event_sort_key)
    return jsonify(events=events, feed_error=feed_error)


@app.post("/api/events")
def create_event():
    data = request.get_json(silent=True) or {}
    title = opt_str(data.get("title"))
    if not title:
        return bad("title is required")
    all_day = bool(data.get("all_day"))
    try:
        start = parse_date(data["start"]) if all_day else parse_ts(data.get("start"))
    except (ValueError, KeyError, TypeError) as e:
        return bad(f"bad start: {e}")
    if not start:
        return bad("start is required")
    row = insert("events", {"title": title, "all_day": all_day,
                            "start_date" if all_day else "start_ts": start})
    return jsonify(row), 201


@app.delete("/api/events/<int:event_id>")
def delete_event(event_id):
    q("DELETE FROM events WHERE id = %s", (event_id,))
    return "", 204


# -------------------------------------------------------------------- the why
WHY_KINDS = {"statement", "photo", "goal"}
# Sniff the actual bytes rather than trusting the filename or content type.
IMAGE_MAGIC = {b"\xff\xd8\xff": ".jpg", b"\x89PNG\r\n\x1a\n": ".png"}


def _image_ext(head):
    for magic, ext in IMAGE_MAGIC.items():
        if head.startswith(magic):
            return ext
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ".webp"
    return None


def _why_fields(data):
    fields = {}
    if "title" in data:
        fields["title"] = opt_str(data["title"])
    if "body" in data:
        fields["body"] = opt_str(data["body"])
    if "target_date" in data:
        fields["target_date"] = parse_date(data["target_date"]) if data["target_date"] else None
    if "done" in data:
        fields["done"] = data["done"] in (True, 1, "1", "true", "on")
    return fields


@app.get("/api/why")
def why_list():
    return jsonify(q("SELECT * FROM why_items ORDER BY position, id"))


@app.put("/api/why/order")
def why_order():
    """Set the order of one section: {"ids": [...]} with the first item first."""
    ids = (request.get_json(silent=True) or {}).get("ids")
    if (not isinstance(ids, list) or not ids or len(set(ids)) != len(ids)
            or not all(type(i) is int for i in ids)):
        return bad("ids must be a list of distinct item ids")
    with pool.connection() as conn, conn.transaction():
        kinds = conn.execute("SELECT DISTINCT kind FROM why_items WHERE id = ANY(%s)", (ids,)).fetchall()
        if len(kinds) != 1:
            return bad("ids must be items of one kind")
        for pos, item_id in enumerate(ids, 1):
            conn.execute("UPDATE why_items SET position = %s WHERE id = %s", (pos, item_id))
    return why_list()


@app.post("/api/why")
def why_create():
    """JSON for statements and goals; multipart (field 'image') for photos."""
    if request.files:
        data, kind = request.form, "photo"
        f = request.files.get("image")
        head = f.stream.read(16) if f else b""
        ext = _image_ext(head)
        if not ext:
            return bad("Upload a JPEG, PNG or WebP image.")
        f.stream.seek(0)
        image = uuid.uuid4().hex + ext
        f.save(os.path.join(UPLOAD_DIR, image))
    else:
        data = request.get_json(silent=True) or {}
        kind, image = data.get("kind"), None
        if kind not in WHY_KINDS - {"photo"}:
            return bad("kind must be 'statement' or 'goal'")
    try:
        fields = _why_fields(data)
    except ValueError as e:
        return bad(str(e))
    if kind != "photo" and not fields.get("title"):
        return bad("Text is required.")
    fields.update(kind=kind, image=image)
    # New items go to the end of their section.
    fields["position"] = q("SELECT COALESCE(max(position), 0) + 1 AS p FROM why_items WHERE kind = %s",
                           (kind,), one=True)["p"]
    return jsonify(insert("why_items", fields)), 201


@app.patch("/api/why/<int:item_id>")
def why_update(item_id):
    if not get_row("why_items", item_id):
        return bad("Not found", 404)
    try:
        fields = _why_fields(request.get_json(silent=True) or {})
    except ValueError as e:
        return bad(str(e))
    return jsonify(update("why_items", item_id, fields))


@app.delete("/api/why/<int:item_id>")
def why_delete(item_id):
    row = q("DELETE FROM why_items WHERE id = %s RETURNING image", (item_id,), one=True)
    if row and row["image"]:
        try:
            os.remove(os.path.join(UPLOAD_DIR, row["image"]))
        except FileNotFoundError:
            pass
    return "", 204


@app.get("/uploads/<path:name>")
def uploads(name):
    # Only files the app stored; send_from_directory also refuses paths escaping UPLOAD_DIR.
    if not q("SELECT 1 FROM why_items WHERE image = %s", (name,), one=True):
        abort(404)
    return send_from_directory(UPLOAD_DIR, name, max_age=86400 * 30)


# --------------------------------------------------------------------- overview
@app.get("/api/overview")
def overview_get():
    """Points and stats for this week/month/year vs the same point in the previous one.
    Reads every row: fine at one person's scale (a few thousand rows a decade)."""
    period = request.args.get("period", "week")
    if period not in overview.PERIODS:
        return bad("period must be week, month or year")
    tz = report.zone(request.args.get("tz"))
    return jsonify(overview.build(
        period,
        q("SELECT start_utc, end_utc, goal_hours FROM fasts"),
        q("SELECT ts, weight FROM weights"),
        q("SELECT ts, duration_min, distance FROM exercises"),
        now_utc(), tz,
    ) | {"weight_unit": WEIGHT_UNIT, "distance_unit": DISTANCE_UNIT})


# ----------------------------------------------------------------------- report
def _report_args(data):
    """Period (inclusive local dates) and timezone for a report request."""
    tz = report.zone(data.get("tz"))
    try:
        start = date.fromisoformat(data["start"])
        end = date.fromisoformat(data["end"])
    except (KeyError, ValueError, TypeError):
        raise ValueError("start and end (YYYY-MM-DD) are required")
    if end < start:
        raise ValueError("End date is before start date.")
    if (end - start).days > 400:
        raise ValueError("Choose a period of 400 days or less.")
    return start, end, tz


def _build_report(start, end, tz):
    lo = datetime.combine(start, datetime.min.time(), tz)
    hi = datetime.combine(end + timedelta(days=1), datetime.min.time(), tz)
    data = {
        "fasts": q("""SELECT * FROM fasts WHERE start_utc < %s AND (end_utc IS NULL OR end_utc >= %s)
                      ORDER BY start_utc""", (hi, lo)),
        "weights": q("SELECT * FROM weights WHERE ts >= %s AND ts < %s ORDER BY ts", (lo, hi)),
        "weight_before": q("SELECT * FROM weights WHERE ts < %s ORDER BY ts DESC LIMIT 1", (lo,), one=True),
        "exercises": q("SELECT * FROM exercises WHERE ts >= %s AND ts < %s ORDER BY ts", (lo, hi)),
        "goals": q("SELECT * FROM why_items WHERE kind = 'goal' ORDER BY done, position, id"),
        # The statement you put first.
        "statement": q("SELECT title, body FROM why_items WHERE kind = 'statement' ORDER BY position, id LIMIT 1",
                       one=True),
    }
    return report.build_pdf(data, start, end, tz, now=now_utc(), weight_unit=WEIGHT_UNIT,
                            distance_unit=DISTANCE_UNIT, extended_hours=EXTENDED_HOURS)


@app.get("/api/report.pdf")
def report_pdf():
    try:
        start, end, tz = _report_args(request.args)
    except ValueError as e:
        return bad(str(e))
    pdf = _build_report(start, end, tz)
    return Response(pdf, mimetype="application/pdf", headers={
        "Content-Disposition": f'inline; filename="{report.filename(start, end)}"',
        "Cache-Control": "no-store",
    })


@app.post("/api/report/email")
def report_email():
    if not report.email_configured():
        return bad("Email isn't set up on the server (SMTP_* settings in .env).", 503)
    data = request.get_json(silent=True) or {}
    try:
        start, end, tz = _report_args(data)
    except ValueError as e:
        return bad(str(e))
    to = data.get("to") or report.RECIPIENTS[0]
    if to not in report.RECIPIENTS:      # never an open relay: only addresses from .env
        return bad("That recipient isn't in REPORT_TO.")
    pdf = _build_report(start, end, tz)
    try:
        report.send(pdf, report.filename(start, end), to, start, end)
    except Exception as e:
        app.logger.exception("report email failed")
        return bad(f"Sending failed: {type(e).__name__}: {e}", 502)
    return jsonify(sent_to=to)


init_db()

if __name__ == "__main__":
    # 0.0.0.0 so phones/tablets on the same network can reach it.
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=True)
