# Health & Fasting

A small Flask app for timing fasts, logging weigh-ins and activity, and seeing it
all on a calendar alongside your upcoming events. Dark mode and responsive: it works on
phone, tablet and desktop.

## Run

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env     # optional: Google Calendar feed, units
python app.py            # http://localhost:5000 (also reachable from your LAN on :5000)
```

Data lives in `fasting.db` (SQLite). Override with `FASTING_DB=/path/to/file.db`.

## Screens

- **Fast**: the running counter (h:m:s, with decimal days underneath) and a goal ring.
  Tap **Details** to see the goal, the time left to it, and the planned first meal.
- **Calendar**: fasted days (green = goal met), event dots, activity dots. Tap a day
  to see everything logged on it. **Upcoming** lists the next events.
- **Weight**: latest weigh-in, 7- and 30-day change, trend chart, history.
- **Activity**: walks and workouts, with a rolling 7-day summary.
- **The Why**: personal statements, photos and goals (with an optional target date and
  an achieved checkbox). Photos are downscaled to JPEG in the browser, then stored in
  `uploads/`, which git ignores. Override with `UPLOAD_DIR`.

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
  - During an extended fast, the counter shows "Day N" and a row of milestones.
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
| POST | `/api/events` | `{title, start, all_day?}` (`start` is a date when `all_day`) |
| DELETE | `/api/events/<id>` | Local events only |

Timestamps are ISO-8601 with an offset (e.g. `2026-12-14T18:30:00-06:00`); `ts` defaults to now.
