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
        for mod in ("app", "report"):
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
