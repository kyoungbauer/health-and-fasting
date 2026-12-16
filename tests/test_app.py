"""API, report, and Cloudflare Access tests. Needs PostgreSQL:

    TEST_DATABASE_URL=postgresql://fasting:fasting@localhost:5432/fasting_test pytest -q

Every test starts by EMPTYING the tables, so never point this at a database with real data.
"""
import importlib
import io
import sys
import time
import types
from datetime import datetime, timedelta, timezone

import pytest

ROOT = __import__("pathlib").Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import os  # noqa: E402

DB_URL = os.environ.get("TEST_DATABASE_URL", "postgresql://fasting:fasting@localhost:5432/fasting_test")
if not DB_URL.rsplit("/", 1)[-1].split("?")[0].endswith("_test"):
    raise RuntimeError("TEST_DATABASE_URL must name a database ending in _test (tests empty its tables).")
ENV_KEYS = ("CF_ACCESS_TEAM_DOMAIN", "CF_ACCESS_AUD", "GCAL_ICS_URL",
            "SMTP_HOST", "SMTP_USERNAME", "SMTP_PASSWORD", "SMTP_FROM", "REPORT_TO", "SMTP_SECURITY")


@pytest.fixture
def make_app(tmp_path, monkeypatch, request):
    """Import app.py fresh with the given environment and empty tables."""
    def load(**env):
        monkeypatch.setenv("DATABASE_URL", DB_URL)
        monkeypatch.setenv("UPLOAD_DIR", str(tmp_path / "uploads"))
        # Set (possibly empty) so a local .env can't leak in: load_dotenv never overrides.
        for key in ENV_KEYS:
            monkeypatch.setenv(key, env.pop(key, ""))
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        for mod in ("app", "report", "overview"):
            sys.modules.pop(mod, None)
        app = importlib.import_module("app")
        request.addfinalizer(app.pool.close)
        app.q("TRUNCATE fasts, weights, exercises, why_items, events RESTART IDENTITY")
        return app
    return load


@pytest.fixture
def client(make_app):
    return make_app().app.test_client()


def iso(dt):
    return dt.isoformat()


def test_pages_and_health(client):
    assert client.get("/").status_code == 200
    assert client.get("/healthz").data == b"ok"
    cfg = client.get("/api/config").json
    assert cfg["extended_hours"] == 24 and cfg["email_enabled"] is False


def test_fast_lifecycle(client):
    now = datetime.now(timezone.utc)
    r = client.post("/api/fasts", json={"start": iso(now - timedelta(hours=20)), "goal_hours": 18})
    assert r.status_code == 201
    fid = r.json["id"]
    assert r.json["start_utc"].endswith("+00:00")                         # ISO, not an HTTP date
    assert client.post("/api/fasts", json={}).status_code == 409          # one active fast
    assert client.patch(f"/api/fasts/{fid}", json={"end": iso(now - timedelta(hours=30))}).status_code == 400
    assert client.patch(f"/api/fasts/{fid}", json={"end": "now"}).json["end_utc"]
    state = client.get("/api/state").json
    assert state["active"] is None and len(state["history"]) == 1
    assert client.post("/api/fasts", json={"start": "2026-01-01T00:00"}).status_code == 400  # naive time
    # Re-opening a finished fast while another is active is refused by the unique index.
    client.post("/api/fasts", json={})
    assert client.patch(f"/api/fasts/{fid}", json={"end": None}).status_code == 409


def test_weights_and_exercises(client):
    assert client.post("/api/weights", json={}).status_code == 400
    assert client.post("/api/weights", json={"weight": -5}).status_code == 400
    w = client.post("/api/weights", json={"weight": 255}).json
    assert client.patch(f"/api/weights/{w['id']}", json={"weight": 254.2}).json["weight"] == 254.2
    x = client.post("/api/exercises", json={"kind": "walk", "duration_min": "", "distance": "1.5"}).json
    assert x["duration_min"] is None and x["distance"] == 1.5
    assert client.delete(f"/api/exercises/{x['id']}").status_code == 204


def test_events(client):
    assert client.post("/api/events", json={"title": "Holiday", "all_day": True, "start": "2026-12-23"}).status_code == 201
    assert client.post("/api/events", json={"title": "Dinner", "start": "2026-12-20T23:30:00Z"}).status_code == 201
    ev = client.get("/api/events?start=2026-12-01&end=2026-12-31").json["events"]
    assert [(e["title"], e["start"]) for e in ev] == [
        ("Dinner", "2026-12-20T23:30:00+00:00"), ("Holiday", "2026-12-23")]


def test_why_uploads(client):
    fake = client.post("/api/why", data={"image": (io.BytesIO(b"<script>"), "x.jpg")})
    assert fake.status_code == 400
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
    r = client.post("/api/why", data={"image": (io.BytesIO(png), "p.png"), "title": "kids"})
    assert r.status_code == 201
    name = r.json["image"]
    assert client.get(f"/uploads/{name}").status_code == 200
    assert client.get("/uploads/../app.py").status_code == 404
    assert client.get("/uploads/unknown.png").status_code == 404
    assert client.post("/api/why", json={"kind": "goal"}).status_code == 400
    g = client.post("/api/why", json={"kind": "goal", "title": "Reach 175 lb", "target_date": "2027-04-01"}).json
    assert g["target_date"] == "2027-04-01"
    assert client.patch(f"/api/why/{g['id']}", json={"done": True}).json["done"] is True
    assert client.delete(f"/api/why/{r.json['id']}").status_code == 204
    assert client.get(f"/uploads/{name}").status_code == 404


def _seed(c):
    now = datetime.now(timezone.utc)
    c.post("/api/why", json={"kind": "statement", "title": "Keep up with the kids — for a long time.", "body": "Me"})
    c.post("/api/why", json={"kind": "goal", "title": "Reach 175 lb", "target_date": "2027-04-01"})
    for d, h, goal in ((9, 72.1, 72), (5, 17.5, 16), (3, 15.2, 18)):
        f = c.post("/api/fasts", json={"start": iso(now - timedelta(days=d)), "goal_hours": goal, "note": "test ✓"}).json
        c.patch(f"/api/fasts/{f['id']}", json={"end": iso(now - timedelta(days=d) + timedelta(hours=h))})
    c.post("/api/fasts", json={"start": iso(now - timedelta(hours=30)), "goal_hours": 48})
    for d, w in ((12, 258.0), (8, 256.4), (4, 255.1), (1, 253.9)):
        c.post("/api/weights", json={"ts": iso(now - timedelta(days=d)), "weight": w})
    c.post("/api/exercises", json={"ts": iso(now - timedelta(days=2)), "kind": "walk", "duration_min": 45, "distance": 2.6})


def _period():
    today = datetime.now(timezone.utc).date()
    return (today - timedelta(days=29)).isoformat(), today.isoformat()


def test_why_order(client):
    ids = [client.post("/api/why", json={"kind": "statement", "title": t}).json["id"] for t in "abc"]
    goal = client.post("/api/why", json={"kind": "goal", "title": "g"}).json["id"]
    titles = lambda: [i["title"] for i in client.get("/api/why").json if i["kind"] == "statement"]
    assert titles() == ["a", "b", "c"]                       # new items go to the end
    r = client.put("/api/why/order", json={"ids": [ids[2], ids[0], ids[1]]})
    assert r.status_code == 200 and [i["title"] for i in r.json if i["kind"] == "statement"] == ["c", "a", "b"]
    client.post("/api/why", json={"kind": "statement", "title": "d"})
    assert titles() == ["c", "a", "b", "d"]
    assert client.put("/api/why/order", json={"ids": [ids[0], goal]}).status_code == 400    # mixed kinds
    assert client.put("/api/why/order", json={"ids": [ids[0], ids[0]]}).status_code == 400  # duplicates
    assert client.put("/api/why/order", json={"ids": ["x"]}).status_code == 400
    assert client.put("/api/why/order", json={}).status_code == 400


def test_overview_api(client):
    now = datetime.now(timezone.utc)
    s = now - timedelta(hours=1, minutes=20)
    client.post("/api/fasts", json={"start": iso(s - timedelta(hours=17)), "goal_hours": 16})
    fid = client.get("/api/state").json["active"]["id"]
    client.patch(f"/api/fasts/{fid}", json={"end": iso(s)})              # 17h, goal met: 17 + 10
    client.post("/api/weights", json={"ts": iso(now - timedelta(minutes=5)), "weight": 250})
    client.post("/api/exercises", json={"ts": iso(now - timedelta(minutes=2)), "kind": "walk", "duration_min": 32})
    r = client.get("/api/overview?period=year&tz=UTC").json
    c = r["current"]
    # A fast that began last year still counts fully on the day it ended (Jan 1 edge aside).
    if s.year == (s - timedelta(hours=17)).year:
        assert c["fasted_hours"] == 17.0
    assert c["points_by"] == {"fasting": 27, "weight": 5, "activity": 6}
    assert c["points"] == 38 and c["fasts"] == 1 and c["goals_met"] == 1 and c["activity_minutes"] == 32
    assert r["lifetime"] == {"points": 38, "level": 1, "level_points": 38, "level_size": 500}
    assert r["streak"] == 1 and r["rules"] and r["weight_unit"] == "lb"
    assert client.get("/api/overview?period=decade").status_code == 400


def test_overview_logic():
    import overview as ov
    from zoneinfo import ZoneInfo
    tz = ZoneInfo("America/Denver")
    now = datetime(2026, 3, 31, 18, 0, tzinfo=tz)                       # Tuesday
    (lo, hi), (plo, phi) = ov.windows(now, tz, "week")
    assert lo == datetime(2026, 3, 29, tzinfo=tz) and hi == now         # back to Sunday
    assert plo == datetime(2026, 3, 22, tzinfo=tz) and phi == plo + (now - lo)
    (lo, _), (plo, phi) = ov.windows(now, tz, "month")
    assert plo == datetime(2026, 2, 1, tzinfo=tz) and phi == lo         # Feb is shorter: cut at March 1
    (lo, _), (plo, _) = ov.windows(now, tz, "year")
    assert lo.date().isoformat() == "2026-01-01" and plo.date().isoformat() == "2025-01-01"

    def fast(start, hours, goal=16):
        return {"start_utc": start, "end_utc": start + timedelta(hours=hours) if hours else None, "goal_hours": goal}
    d = lambda day, h=20: datetime(2026, 3, day, h, tzinfo=tz)
    fasts = [fast(d(26), 16), fast(d(27), 15), fast(d(28), 17), fast(d(29), 0)]   # ends 27, 28, 29; active
    assert ov.fast_points(fasts[0]) == 26 and ov.fast_points(fasts[1]) == 15
    assert ov.streak(fasts, now, tz) == 5                              # 27-29, plus 30 and today inside the active fast
    assert ov.streak(fasts[:3], now, tz) == 0                          # nothing on the 30th or today: broken
    assert ov.streak(fasts[:3], d(30, 9), tz) == 3                     # ...but alive until the 30th ends
    # Extended fast: every whole day inside it counts.
    assert ov.streak([fast(d(20), 96, 72)], datetime(2026, 3, 25, 9, tzinfo=tz), tz) == 4   # 21-24
    assert ov.activity_points({"duration_min": 29}) == 5 and ov.activity_points({"duration_min": None}) == 5

    w = lambda day, v: {"ts": d(day, 7), "weight": v}
    weights = [w(20, 252), w(29, 251), w(30, 250.4), w(30, 250.0)]
    c = ov.summarize([], weights, [], datetime(2026, 3, 29, tzinfo=tz), now, now, tz)
    assert c["weight_change"] == -2.0 and c["weight_latest"] == 250.0 and c["weigh_ins"] == 2
    c = ov.summarize([], [w(30, 250)], [], datetime(2026, 3, 29, tzinfo=tz), now, now, tz)
    assert c["weight_change"] is None                                  # one weigh-in, nothing before


def test_report_pdf(client):
    _seed(client)
    start, end = _period()
    r = client.get(f"/api/report.pdf?start={start}&end={end}&tz=America/Chicago")
    assert r.status_code == 200 and r.mimetype == "application/pdf"
    assert r.data.startswith(b"%PDF") and len(r.data) > 2000
    assert client.get(f"/api/report.pdf?start={end}&end={start}").status_code == 400
    assert client.get("/api/report.pdf?start=2020-01-01&end=2026-01-01").status_code == 400
    # An empty period still renders.
    assert client.get("/api/report.pdf?start=2001-01-01&end=2001-01-31&tz=Nope/Zone").status_code == 200


def test_report_email(make_app, monkeypatch):
    client = make_app().app.test_client()
    start, end = _period()
    assert client.post("/api/report/email", json={"start": start, "end": end}).status_code == 503

    app = make_app(SMTP_HOST="smtp.example.com", SMTP_FROM="app@example.com",
                   REPORT_TO="me@example.com, spouse@example.com")
    sent = []

    class FakeSMTP:
        def __init__(self, host, port, timeout=None):
            sent.append({"host": host, "port": port})
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def starttls(self, context=None): sent[-1]["tls"] = True
        def login(self, u, p): pass
        def send_message(self, msg): sent[-1]["msg"] = msg

    monkeypatch.setattr(app.report.smtplib, "SMTP", FakeSMTP)
    c = app.app.test_client()
    _seed(c)
    assert c.get("/api/config").json["report_recipients"] == ["me@example.com", "spouse@example.com"]
    assert c.post("/api/report/email", json={"start": start, "end": end, "to": "attacker@evil.test"}).status_code == 400
    r = c.post("/api/report/email", json={"start": start, "end": end, "to": "spouse@example.com", "tz": "America/Chicago"})
    assert r.status_code == 200 and r.json["sent_to"] == "spouse@example.com"
    msg = sent[-1]["msg"]
    assert sent[-1]["tls"] and msg["To"] == "spouse@example.com"
    att = next(msg.iter_attachments())
    assert att.get_content_type() == "application/pdf" and att.get_content().startswith(b"%PDF")


def test_access_requires_both_settings(make_app):
    with pytest.raises(RuntimeError):
        make_app(CF_ACCESS_AUD="only-aud")


def test_cloudflare_access_token(make_app, monkeypatch):
    jwt = pytest.importorskip("jwt")
    from cryptography.hazmat.primitives.asymmetric import rsa

    team, aud = "team.cloudflareaccess.com", "aud123"
    app = make_app(CF_ACCESS_TEAM_DOMAIN=team, CF_ACCESS_AUD=aud)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    # Stand in for Cloudflare's public-key endpoint.
    monkeypatch.setattr(app, "_cf_keys", types.SimpleNamespace(
        get_signing_key_from_jwt=lambda _t: types.SimpleNamespace(key=key.public_key())))
    c = app.app.test_client()

    def token(signer=key, **over):
        claims = {"aud": aud, "iss": f"https://{team}", "exp": int(time.time()) + 300, "email": "me@example.com"}
        claims.update(over)
        return jwt.encode(claims, signer, algorithm="RS256")

    assert c.get("/healthz").status_code == 200                       # exempt
    assert c.get("/api/state").status_code == 403                      # no token
    assert c.get("/api/state", headers={"Cf-Access-Jwt-Assertion": token()}).status_code == 200
    c.set_cookie("CF_Authorization", token())
    assert c.get("/api/state").status_code == 200                      # browser cookie
    c.delete_cookie("CF_Authorization")
    for bad in (token(aud="other"), token(iss="https://evil.example"),
                token(exp=int(time.time()) - 10), token(signer=other), "garbage"):
        assert c.get("/api/state", headers={"Cf-Access-Jwt-Assertion": bad}).status_code == 403
