"""Smoke tests for the API and the Cloudflare Access check. Run with: pytest -q"""
import importlib
import io
import sys
import time
import types
from datetime import datetime, timedelta, timezone

import pytest

ROOT = __import__("pathlib").Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def load_app(tmp_path, monkeypatch, **env):
    """Import app.py fresh with an isolated database and the given environment."""
    monkeypatch.setenv("FASTING_DB", str(tmp_path / "f.db"))
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path / "uploads"))
    # Set (possibly empty) so a local .env can't leak in: load_dotenv never overrides.
    for key in ("CF_ACCESS_TEAM_DOMAIN", "CF_ACCESS_AUD", "GCAL_ICS_URL"):
        monkeypatch.setenv(key, env.pop(key, ""))
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    sys.modules.pop("app", None)
    return importlib.import_module("app")


@pytest.fixture
def client(tmp_path, monkeypatch):
    return load_app(tmp_path, monkeypatch).app.test_client()


def iso(dt):
    return dt.isoformat()


def test_pages_and_health(client):
    assert client.get("/").status_code == 200
    assert client.get("/healthz").data == b"ok"
    assert client.get("/api/config").json["extended_hours"] == 24


def test_fast_lifecycle(client):
    now = datetime.now(timezone.utc)
    r = client.post("/api/fasts", json={"start": iso(now - timedelta(hours=20)), "goal_hours": 18})
    assert r.status_code == 201
    fid = r.json["id"]
    assert client.post("/api/fasts", json={}).status_code == 409          # one active fast
    assert client.patch(f"/api/fasts/{fid}", json={"end": iso(now - timedelta(hours=30))}).status_code == 400
    assert client.patch(f"/api/fasts/{fid}", json={"end": "now"}).json["end_utc"]
    state = client.get("/api/state").json
    assert state["active"] is None and len(state["history"]) == 1
    assert client.post("/api/fasts", json={"start": "2026-01-01T00:00"}).status_code == 400  # naive time


def test_weights_and_exercises(client):
    assert client.post("/api/weights", json={}).status_code == 400
    w = client.post("/api/weights", json={"weight": 255}).json
    assert client.patch(f"/api/weights/{w['id']}", json={"weight": 254.2}).json["weight"] == 254.2
    x = client.post("/api/exercises", json={"kind": "walk", "duration_min": "", "distance": "1.5"}).json
    assert x["duration_min"] is None and x["distance"] == 1.5
    assert client.delete(f"/api/exercises/{x['id']}").status_code == 204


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
    assert client.patch(f"/api/why/{g['id']}", json={"done": True}).json["done"] == 1
    assert client.delete(f"/api/why/{r.json['id']}").status_code == 204
    assert client.get(f"/uploads/{name}").status_code == 404


def test_access_requires_both_settings(tmp_path, monkeypatch):
    with pytest.raises(RuntimeError):
        load_app(tmp_path, monkeypatch, CF_ACCESS_AUD="only-aud")


def test_cloudflare_access_token(tmp_path, monkeypatch):
    jwt = pytest.importorskip("jwt")
    from cryptography.hazmat.primitives.asymmetric import rsa

    team, aud = "team.cloudflareaccess.com", "aud123"
    app = load_app(tmp_path, monkeypatch, CF_ACCESS_TEAM_DOMAIN=team, CF_ACCESS_AUD=aud)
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
