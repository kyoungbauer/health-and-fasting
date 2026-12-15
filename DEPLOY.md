# Deploying to the home server (Docker + Cloudflare Tunnel + Access)

## 1. Get the code onto the server

```bash
git clone https://github.com/kyoungbauer/health-and-fasting.git ~/docker/fasting
cd ~/docker/fasting
cp .env.example .env
mkdir -p data && id                          # note uid/gid for PUID/PGID
```

GitHub Actions (`.github/workflows/build.yml`) runs the tests and publishes a multi-arch
image (amd64 + arm64) to `ghcr.io/kyoungbauer/health-and-fasting` on every push to `main`.
If the package is private, log the server in once. The GitHub token needs only the
`read:packages` scope (GitHub → Settings → Developer settings → Personal access tokens → classic):

```bash
echo <token> | docker login ghcr.io -u kyoungbauer --password-stdin
```

## 2. Cloudflare Access application

Do this **before** adding the public hostname, so the app is never reachable without a login.

1. Zero Trust → Access → Applications → **Add** → Self-hosted.
2. Domain: e.g. `fasting.<yourdomain>`.
3. Policy: **Allow**, *Emails* = your allowed addresses (same as your other apps).
4. Save. Then copy from the app's Overview tab:
   - **Application Audience (AUD) Tag** → `CF_ACCESS_AUD` in `.env`
   - Team domain (Zero Trust → Settings) → `CF_ACCESS_TEAM_DOMAIN`, e.g. `yourteam.cloudflareaccess.com`

With both set, the app also checks the Access token itself and returns 403 to anything
that didn't come through Access, e.g. a request made directly on your LAN.

## 3. Start it

```bash
docker compose pull && docker compose up -d      # or: docker compose up -d --build (build from source)
docker compose ps                  # should show "healthy" after ~10s
curl -s localhost:8085/healthz     # -> ok
curl -s -o /dev/null -w '%{http_code}\n' localhost:8085/   # -> 403: the Access check is working
```

## 4. Tunnel route

Add a public hostname to your existing tunnel:

- **Dashboard-managed tunnel:** Zero Trust → Networks → Tunnels → (your tunnel) → Public Hostname →
  `fasting.<yourdomain>` → Service `http://localhost:8085`.
- **Config-file tunnel** (`config.yml`), above the catch-all rule:
  ```yaml
  ingress:
    - hostname: fasting.<yourdomain>
      service: http://localhost:8085
    # ...existing rules...
    - service: http_status:404
  ```
- **cloudflared running as a container:** in `docker-compose.yml`, remove `ports`, uncomment the
  `networks` block, and use `http://fasting:5000` as the service.

Open `https://fasting.<yourdomain>` and log in through Access. On iPhone, use Share →
**Add to Home Screen**.

## 5. Back up `./data`

`./data` holds everything: `fasting.db` and `uploads/` (photos). SQLite runs in WAL mode,
so make a consistent snapshot instead of copying the live file:

```bash
# nightly cron on the server, before your normal backup job runs
docker exec fasting python -c "import sqlite3; s=sqlite3.connect('/data/fasting.db'); d=sqlite3.connect('/data/backup.db'); s.backup(d); d.close()"
```

Back up `data/backup.db` and `data/uploads/`.

## Updating

```bash
git pull && docker compose pull && docker compose up -d
```

`git pull` is only needed when `docker-compose.yml` or `.env.example` change. The image
holds the app itself.

The database schema only adds tables (`CREATE TABLE IF NOT EXISTS`), so updates keep your data.

## Later: Apple Shortcuts → app

Shortcuts can't do the Access email login. Create an Access **service token** (Zero Trust →
Access → Service Auth), add a **Service Auth** policy for it on this app, and have the Shortcut
send the `CF-Access-Client-Id` and `CF-Access-Client-Secret` headers. Access then issues the
token the app checks, so nothing in the app changes.
