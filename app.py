"""Health & fasting tracker — Flask + SQLite.

All timestamps are stored as UTC ISO-8601 strings; the browser renders local
time. All-day events are stored as plain YYYY-MM-DD dates.
"""
import os
import sqlite3
import threading
import time
import urllib.request
import uuid
from datetime import date, datetime, timedelta, timezone

from dotenv import load_dotenv
from flask import Flask, abort, g, jsonify, render_template, request, send_from_directory

load_dotenv()

DB_PATH = os.environ.get("FASTING_DB", os.path.join(os.path.dirname(__file__), "fasting.db"))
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

app = Flask(__name__)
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

SCHEMA = """
CREATE TABLE IF NOT EXISTS fasts (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    start_utc     TEXT NOT NULL,
    end_utc       TEXT,               -- NULL while the fast is active
    goal_hours    REAL NOT NULL,
    planned_meal  TEXT,               -- planned first-feeding time (UTC), optional
    note          TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS one_active_fast ON fasts((end_utc IS NULL)) WHERE end_utc IS NULL;

CREATE TABLE IF NOT EXISTS weights (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      TEXT NOT NULL,
    weight  REAL NOT NULL,
    note    TEXT
);

CREATE TABLE IF NOT EXISTS exercises (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    ts            TEXT NOT NULL,
    kind          TEXT NOT NULL,      -- walk, run, bike, strength, other
    duration_min  REAL,
    distance      REAL,
    note          TEXT,
    source        TEXT                -- 'manual', 'shortcut', ...
);

CREATE TABLE IF NOT EXISTS why_items (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    kind         TEXT NOT NULL,       -- 'statement', 'photo', 'goal'
    title        TEXT,                -- statement text / photo caption / goal
    body         TEXT,                -- optional detail
    image        TEXT,                -- stored filename (photos)
    target_date  TEXT,                -- YYYY-MM-DD (goals, optional)
    done         INTEGER NOT NULL DEFAULT 0,
    created_ts   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    title     TEXT NOT NULL,
    start_ts  TEXT NOT NULL,          -- UTC ISO, or YYYY-MM-DD when all_day
    all_day   INTEGER NOT NULL DEFAULT 0
);
"""


# --------------------------------------------------------------------------- db
def db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def init_db():
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("PRAGMA journal_mode=WAL")   # readers don't block the writer
        conn.executescript(SCHEMA)


# ---------------------------------------------------------------------- helpers
def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def parse_ts(value):
    """Accept an ISO string from the client (with offset or 'Z'); return UTC ISO or None."""
    if not value:
        return None
    dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("timestamp must include a timezone offset")
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def parse_date(value):
    return date.fromisoformat(value).isoformat()


def opt_float(value):
    return None if value in (None, "") else float(value)


def opt_str(value):
    value = (value or "").strip() if isinstance(value, str) else value
    return value or None


def get_row(table, row_id):
    r = db().execute(f"SELECT * FROM {table} WHERE id=?", (row_id,)).fetchone()
    return dict(r) if r else None


def active_fast():
    r = db().execute("SELECT * FROM fasts WHERE end_utc IS NULL").fetchone()
    return dict(r) if r else None


def bad(msg, code=400):
    return jsonify(error=msg), code


# ------------------------------------------------------------------------ pages
@app.get("/")
def index():
    return render_template("index.html")


@app.get("/healthz")
def healthz():
    db().execute("SELECT 1")
    return "ok"


@app.get("/api/config")
def config():
    return jsonify(
        weight_unit=WEIGHT_UNIT,
        distance_unit=DISTANCE_UNIT,
        default_goal_hours=DEFAULT_GOAL_HOURS,
        extended_hours=EXTENDED_HOURS,
        calendar_feed=bool(ICS_SOURCES),
    )


# ------------------------------------------------------------------------ fasts
@app.get("/api/state")
def state():
    """Active fast + completed fasts (newest first)."""
    limit = min(int(request.args.get("limit", 400)), 2000)
    history = db().execute(
        "SELECT * FROM fasts WHERE end_utc IS NOT NULL ORDER BY end_utc DESC LIMIT ?", (limit,)
    ).fetchall()
    return jsonify(
        server_now=now_iso(),
        active=active_fast(),
        history=[dict(r) for r in history],
        default_goal_hours=DEFAULT_GOAL_HOURS,
    )


@app.post("/api/fasts")
def start_fast():
    if active_fast():
        return bad("A fast is already in progress.", 409)
    data = request.get_json(silent=True) or {}
    try:
        start = parse_ts(data.get("start")) or now_iso()
        planned = parse_ts(data.get("planned_meal"))
        goal = float(data.get("goal_hours") or DEFAULT_GOAL_HOURS)
    except ValueError as e:
        return bad(str(e))
    if start > now_iso():
        return bad("Start time can't be in the future.")
    cur = db().execute(
        "INSERT INTO fasts (start_utc, goal_hours, planned_meal, note) VALUES (?, ?, ?, ?)",
        (start, goal, planned, opt_str(data.get("note"))),
    )
    db().commit()
    return jsonify(get_row("fasts", cur.lastrowid)), 201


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
            fields["end_utc"] = now_iso() if data["end"] == "now" else parse_ts(data["end"])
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
    if merged["end_utc"] is None and row["end_utc"] is not None and active_fast():
        return bad("Another fast is already in progress.", 409)

    if fields:
        sets = ", ".join(f"{k}=?" for k in fields)
        db().execute(f"UPDATE fasts SET {sets} WHERE id=?", (*fields.values(), fast_id))
        db().commit()
    return jsonify(get_row("fasts", fast_id))


@app.delete("/api/fasts/<int:fast_id>")
def delete_fast(fast_id):
    db().execute("DELETE FROM fasts WHERE id=?", (fast_id,))
    db().commit()
    return "", 204


# ------------------------------------------- simple CRUD: weights, exercises, events
def _event_start(data):
    return parse_date(data["start"]) if data.get("all_day") else parse_ts(data.get("start"))


# table -> {api field: (column, converter)}, required api fields, sort column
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
        data.setdefault("ts", now_iso())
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
        rows = db().execute(f"SELECT * FROM {table} ORDER BY {sort} DESC LIMIT ?", (limit,)).fetchall()
        return jsonify([dict(r) for r in rows])

    def create_row():
        try:
            fields = _convert(table, request.get_json(silent=True) or {}, partial=False)
        except (ValueError, TypeError) as e:
            return bad(str(e))
        cols = ", ".join(fields)
        cur = db().execute(
            f"INSERT INTO {table} ({cols}) VALUES ({', '.join('?' * len(fields))})", tuple(fields.values())
        )
        db().commit()
        return jsonify(get_row(table, cur.lastrowid)), 201

    def update_row(row_id):
        if not get_row(table, row_id):
            return bad("Not found", 404)
        try:
            fields = _convert(table, request.get_json(silent=True) or {}, partial=True)
        except (ValueError, TypeError) as e:
            return bad(str(e))
        if fields:
            sets = ", ".join(f"{k}=?" for k in fields)
            db().execute(f"UPDATE {table} SET {sets} WHERE id=?", (*fields.values(), row_id))
            db().commit()
        return jsonify(get_row(table, row_id))

    def delete_row(row_id):
        db().execute(f"DELETE FROM {table} WHERE id=?", (row_id,))
        db().commit()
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
            if all_day:
                start_val = dt.isoformat()
            else:
                if dt.tzinfo is None:          # floating time: treat as server-local
                    dt = dt.astimezone()
                start_val = dt.astimezone(timezone.utc).isoformat(timespec="seconds")
            out.append({
                "id": None,
                "title": str(ev.get("SUMMARY", "(no title)")),
                "start": start_val,
                "all_day": all_day,
                "source": "google",
            })
    return out, error


@app.get("/api/events")
def list_events():
    """Events between ?start=YYYY-MM-DD and ?end=YYYY-MM-DD (padded a day each side for timezones)."""
    try:
        start = date.fromisoformat(request.args["start"]) - timedelta(days=1)
        end = date.fromisoformat(request.args["end"]) + timedelta(days=1)
    except (KeyError, ValueError):
        return bad("start and end (YYYY-MM-DD) are required")

    rows = db().execute(
        "SELECT * FROM events WHERE start_ts >= ? AND start_ts < ? ORDER BY start_ts",
        (start.isoformat(), end.isoformat()),
    ).fetchall()
    events = [
        {"id": r["id"], "title": r["title"], "start": r["start_ts"], "all_day": bool(r["all_day"]), "source": "local"}
        for r in rows
    ]
    feed_error = None
    if ICS_SOURCES:
        feed, feed_error = _feed_events(start, end)
        events += feed
    events.sort(key=lambda e: e["start"])
    return jsonify(events=events, feed_error=feed_error)


@app.post("/api/events")
def create_event():
    data = request.get_json(silent=True) or {}
    title = opt_str(data.get("title"))
    if not title:
        return bad("title is required")
    try:
        start = _event_start(data)
    except (ValueError, KeyError, TypeError) as e:
        return bad(f"bad start: {e}")
    if not start:
        return bad("start is required")
    cur = db().execute(
        "INSERT INTO events (title, start_ts, all_day) VALUES (?, ?, ?)",
        (title, start, 1 if data.get("all_day") else 0),
    )
    db().commit()
    return jsonify(get_row("events", cur.lastrowid)), 201


@app.delete("/api/events/<int:event_id>")
def delete_event(event_id):
    db().execute("DELETE FROM events WHERE id=?", (event_id,))
    db().commit()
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


def _why_fields(data, partial):
    fields = {}
    if "title" in data:
        fields["title"] = opt_str(data["title"])
    if "body" in data:
        fields["body"] = opt_str(data["body"])
    if "target_date" in data:
        fields["target_date"] = parse_date(data["target_date"]) if data["target_date"] else None
    if "done" in data:
        fields["done"] = 1 if data["done"] in (True, 1, "1", "true", "on") else 0
    return fields


@app.get("/api/why")
def why_list():
    rows = db().execute("SELECT * FROM why_items ORDER BY created_ts DESC").fetchall()
    return jsonify([dict(r) for r in rows])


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
        fields = _why_fields(data, partial=False)
    except ValueError as e:
        return bad(str(e))
    if kind != "photo" and not fields.get("title"):
        return bad("Text is required.")
    fields.update(kind=kind, image=image, created_ts=now_iso())
    cur = db().execute(
        f"INSERT INTO why_items ({', '.join(fields)}) VALUES ({', '.join('?' * len(fields))})",
        tuple(fields.values()),
    )
    db().commit()
    return jsonify(get_row("why_items", cur.lastrowid)), 201


@app.patch("/api/why/<int:item_id>")
def why_update(item_id):
    if not get_row("why_items", item_id):
        return bad("Not found", 404)
    try:
        fields = _why_fields(request.get_json(silent=True) or {}, partial=True)
    except ValueError as e:
        return bad(str(e))
    if fields:
        db().execute(f"UPDATE why_items SET {', '.join(f'{k}=?' for k in fields)} WHERE id=?",
                     (*fields.values(), item_id))
        db().commit()
    return jsonify(get_row("why_items", item_id))


@app.delete("/api/why/<int:item_id>")
def why_delete(item_id):
    row = get_row("why_items", item_id)
    if row:
        db().execute("DELETE FROM why_items WHERE id=?", (item_id,))
        db().commit()
        if row["image"]:
            try:
                os.remove(os.path.join(UPLOAD_DIR, row["image"]))
            except FileNotFoundError:
                pass
    return "", 204


@app.get("/uploads/<path:name>")
def uploads(name):
    # send_from_directory refuses paths that escape UPLOAD_DIR.
    if not get_row_by_image(name):
        abort(404)
    return send_from_directory(UPLOAD_DIR, name, max_age=86400 * 30)


def get_row_by_image(name):
    return db().execute("SELECT id FROM why_items WHERE image=?", (name,)).fetchone()


init_db()

if __name__ == "__main__":
    # 0.0.0.0 so phones/tablets on the same network can reach it.
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=True)
