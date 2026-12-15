# Deploying to the home server (Docker + PostgreSQL + Cloudflare Tunnel + Access)

The stack is two containers: `fasting` (the app) and `fasting-db` (PostgreSQL 17).
Photos for The Why live in `./data/uploads`, the database in `./data/postgres`.

## 1. Get the code onto the server

```bash
git clone https://github.com/kyoungbauer/health-and-fasting.git ~/docker/fasting
cd ~/docker/fasting
cp .env.example .env
mkdir -p data/uploads && id                  # note uid/gid for PUID/PGID
openssl rand -hex 24                         # paste into POSTGRES_PASSWORD in .env
```

Use a hex password (as above): it goes into a connection URL, where characters like `@` or `/` break it.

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

## 3. Email for reports (optional)

Fill in the `SMTP_*` settings and `REPORT_TO` in `.env`. For Gmail:

1. Google Account → Security → 2-Step Verification → **App passwords** → create one.
2. `.env`:
   ```
   SMTP_HOST=smtp.gmail.com
   SMTP_PORT=587
   SMTP_SECURITY=starttls
   SMTP_USERNAME=you@gmail.com
   SMTP_PASSWORD=<the 16-character app password>
   REPORT_TO=you@gmail.com
   ```

`REPORT_TO` is an allow-list (comma-separated): the app refuses to email anyone else.
Without SMTP settings the Report dialog still offers **Download**.

## 4. Start it

```bash
docker compose pull && docker compose up -d      # or: docker compose up -d --build (build from source)
docker compose ps                  # both "healthy" after ~20s
curl -s localhost:8085/healthz     # -> ok
curl -s -o /dev/null -w '%{http_code}\n' localhost:8085/   # -> 403: the Access check is working
```

The app creates its tables on first start.

## 5. Tunnel route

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
- **cloudflared running as a container:** remove `ports` from the `fasting` service, put it on
  the same Docker network as cloudflared, and use `http://fasting:5000` as the service.

Open `https://fasting.<yourdomain>` and log in through Access. On iPhone, use Share →
**Add to Home Screen**.

## 6. Backups

```bash
# nightly cron on the server, before your normal backup job runs
docker exec fasting-db pg_dump -U fasting -Fc fasting > ~/docker/fasting/data/fasting-$(date +%F).dump
```

Back up those dumps and `data/uploads/`. To restore into a fresh stack:

```bash
docker exec -i fasting-db pg_restore -U fasting -d fasting --clean --if-exists < fasting-YYYY-MM-DD.dump
```

## Importing data from the old SQLite version

```bash
docker compose cp old/fasting.db fasting:/tmp/fasting.db
docker compose exec fasting python scripts/import_sqlite.py /tmp/fasting.db
cp -r old/uploads/* data/uploads/          # photos, if any
```

It refuses to import into tables that already have rows (pass `--append` to override).

## Updating

```bash
git pull && docker compose pull && docker compose up -d
```

`git pull` is only needed when `docker-compose.yml` or `.env.example` change. The image
holds the app itself. Schema changes are additive (`CREATE ... IF NOT EXISTS`).

## Later: Apple Shortcuts → app

Shortcuts can't do the Access email login. Create an Access **service token** (Zero Trust →
Access → Service Auth), add a **Service Auth** policy for it on this app, and have the Shortcut
send the `CF-Access-Client-Id` and `CF-Access-Client-Secret` headers. Access then issues the
token the app checks, so nothing in the app changes.
