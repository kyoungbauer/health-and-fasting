# Health & Fasting

A Flask + PostgreSQL app for timing fasts, logging weigh-ins and activity, and seeing it
all on a calendar alongside your upcoming events, with emailed PDF reports. Dark mode and
responsive: it works on phone, tablet and desktop.

Production runs in Docker behind Cloudflare Tunnel + Access: see **[DEPLOY.md](DEPLOY.md)**.

## Run locally

```bash
# PostgreSQL (Podman or Docker)
podman run -d --name fasting-pg -p 127.0.0.1:5432:5432 \
  -e POSTGRES_USER=fasting -e POSTGRES_PASSWORD=fasting -e POSTGRES_DB=fasting postgres:17-alpine

python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env     # optional: Google Calendar feed, SMTP, units
python app.py            # http://localhost:5000
```

`DATABASE_URL` defaults to `postgresql://fasting:fasting@localhost:5432/fasting`.
Photos go to `./uploads` (`UPLOAD_DIR`).

## Tests

```bash
podman exec fasting-pg psql -U fasting -c "CREATE DATABASE fasting_test"
pytest -q
```

Tests **empty** their database, so they only run against a database whose name ends in `_test`.

## Screens

- **Fast**: the running counter (h:m:s, with decimal days underneath) and a goal ring.
  Tap **Details** to see the goal, the time left to it, and the planned first meal.
- **Overview**: points and key numbers (hours fasted, weight change, activity time) for
  this week, month or year. Each is compared with the same point in the previous period:
  Tuesday evening against last Tuesday evening, not against all of last week. Also shows
  your level, all-time points and fasting streak. Tap **How points work** for the rules.
- **Calendar**: fasted days (green = goal met), event dots, activity dots. Tap a day
  to see everything logged on it. **Upcoming** lists the next events.
- **Weight**: latest weigh-in, 7- and 30-day change, trend chart, history.
- **Activity**: walks and workouts, with a rolling 7-day summary.
- **Report** (Calendar tab): a PDF for 7, 30 or 90 days, this month, last month, or a
  custom range. It covers fasting stats and a fast log, weight change with the trend chart,
  activity, and goals. Download it, or email it to an address in `REPORT_TO`.
- **The Why**: personal statements, photos and goals (with an optional target date and
  an achieved checkbox). Photos are downscaled to JPEG in the browser, then stored in
  `uploads/`, which git ignores. Override with `UPLOAD_DIR`. Tap **Arrange** to put each
  section in your own order; the first statement is the one the PDF report quotes.

The weight chart shows each weigh-in, plus a faint dashed least-squares **trend** line
over the selected range, with its rate in lb/wk.

## Concepts

- **Goal**: a duration (e.g. 16h). It drives the ring and the "to goal" countdown.
- **Planned first meal**: a clock time from your real schedule. The app tells you whether
  that meal lands before or after the goal. When you start a fast, upcoming calendar
  events within the next 48h are offered as quick picks.
- Timestamps are stored in UTC; the browser renders local time.
- **Daily vs. extended**: a fast is *extended* when its goal or its actual length reaches
  `EXTENDED_HOURS` (default 24).
  - Daily fasts fill the calendar day they **ended**.
  - Extended fasts draw a band across every day they cover. The fast in progress is
    solid up to today and dashed out to its goal.
  - During an extended fast, the counter shows "Day N of M" and a row of milestones.
    Days are 24-hour blocks from the start time, not calendar days: a 72-hour fast that
    starts at 8 PM is on Day 2 of 3 from 8 PM the next evening.
- **Points** (in `overview.py`):
  - 1 per hour of a completed fast, counted on the day it ends, +10 if it met its goal.
  - 5 per day with a weigh-in.
  - 1 per 5 minutes of activity (5 if no duration is logged).
  - Every 500 points is a level.
  - The **streak** counts consecutive days with a fast that ended that day, or a whole day
    inside a longer fast. It stays alive until the end of today.
  - The Fasts list (Calendar tab) shows each fast as a bar scaled to the longest one,
    with a tick at its goal. It can be filtered to daily or extended fasts.

## Google Calendar

The app reads calendars through Google's private iCal address. It's read-only and
needs no OAuth. Set `GCAL_ICS_URL` in `.env` (several URLs can be comma-separated).
Feeds are cached for 10 minutes. Recurring events are expanded. You can also add
local events from the Calendar tab.

## API

| Method | Path | Body |
|---|---|---|
| GET | `/api/state` | Active fast and history |
| POST | `/api/fasts` | `{start?, goal_hours, planned_meal?, note?}` |
| PATCH | `/api/fasts/<id>` | any of the above, plus `end` (ISO or `"now"`) |
| DELETE | `/api/fasts/<id>` | |
| GET/POST | `/api/weights` | `{weight, ts?, note?}` |
| PATCH/DELETE | `/api/weights/<id>` | |
| GET/POST | `/api/exercises` | `{kind, ts?, duration_min?, distance?, note?, source?}` |
| PATCH/DELETE | `/api/exercises/<id>` | |
| GET | `/api/events?start=YYYY-MM-DD&end=YYYY-MM-DD` | Local and Google events |
| GET | `/api/overview?period=week\|month\|year&tz=` | Points and stats vs the same point last period |
| PUT | `/api/why/order` | `{ids: [...]}`: one section's items, first first |
| GET | `/api/report.pdf?start=&end=&tz=` | PDF report (dates inclusive, IANA timezone) |
| POST | `/api/report/email` | `{start, end, tz, to}` (`to` must be in `REPORT_TO`) |
| POST | `/api/events` | `{title, start, all_day?}` (`start` is a date when `all_day`) |
| DELETE | `/api/events/<id>` | Local events only |

Timestamps are ISO-8601 with an offset (e.g. `2026-12-14T18:30:00-06:00`); `ts` defaults to now.
