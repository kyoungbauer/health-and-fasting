"""Points and at-a-glance stats for the Overview tab.

Pure functions over rows from the database, so they're easy to test. Periods are
calendar weeks (starting Sunday, like the calendar), months and years in the
browser's timezone. The comparison is with the same point in the previous period:
Tuesday evening is compared with last Tuesday evening, not with all of last week.
"""
from datetime import datetime, time, timedelta

# How points are earned. RULES is shown in the app: keep the two in step.
POINTS = {
    "fast_hour": 1,        # per full hour of a completed fast
    "fast_goal": 10,       # bonus when a fast reaches its goal
    "weigh_in": 5,         # once per day
    "activity_5min": 1,    # per 5 minutes of activity
    "activity_flat": 5,    # an activity logged without a duration
}
RULES = [
    "1 point per hour of a completed fast, counted on the day it ends",
    "+10 bonus when a fast reaches its goal",
    "5 points for weighing in (once a day)",
    "1 point per 5 minutes of activity (5 if no duration is logged)",
]
LEVEL_POINTS = 500          # points per level
PERIODS = ("week", "month", "year")


# ---------------------------------------------------------------------- periods
def period_start(today, period):
    if period == "week":
        return today - timedelta(days=(today.weekday() + 1) % 7)    # back to Sunday
    if period == "month":
        return today.replace(day=1)
    return today.replace(month=1, day=1)


def previous_start(start, period):
    if period == "week":
        return start - timedelta(days=7)
    if period == "month":
        return (start - timedelta(days=1)).replace(day=1)
    return start.replace(year=start.year - 1)


def windows(now, tz, period):
    """(current, prior) windows as (lo, hi) aware datetimes; hi is exclusive.

    The prior window covers the same elapsed time from the start of the previous
    period, cut off where the current period begins (e.g. March 31 vs February).
    """
    start = period_start(now.astimezone(tz).date(), period)
    lo = datetime.combine(start, time.min, tz)
    plo = datetime.combine(previous_start(start, period), time.min, tz)
    phi = min(plo + (now - lo), lo)
    return (lo, now), (plo, phi)


# ----------------------------------------------------------------------- points
def fast_hours(f, now):
    return ((f["end_utc"] or now) - f["start_utc"]).total_seconds() / 3600


def fast_points(f):
    """Points for a completed fast."""
    hours = (f["end_utc"] - f["start_utc"]).total_seconds() / 3600
    return int(hours) * POINTS["fast_hour"] + (POINTS["fast_goal"] if hours >= f["goal_hours"] else 0)


def activity_points(e):
    minutes = e.get("duration_min")
    if minutes:
        return int(minutes // 5) * POINTS["activity_5min"]
    return POINTS["activity_flat"]


def _in(ts, lo, hi):
    return lo <= ts < hi


def summarize(fasts, weights, exercises, lo, hi, now, tz):
    """Stats and points for one window. Rows may span any range; they're filtered here."""
    # Fasting: hours fasted inside the window (the active fast counts up to now);
    # points and counts for fasts that ended inside it.
    fasted = 0.0
    for f in fasts:
        end = min(f["end_utc"] or now, hi)
        start = max(f["start_utc"], lo)
        if end > start:
            fasted += (end - start).total_seconds() / 3600
    done = [f for f in fasts if f["end_utc"] and _in(f["end_utc"], lo, hi)]
    met = [f for f in done if fast_hours(f, now) >= f["goal_hours"]]
    fast_pts = sum(fast_points(f) for f in done)

    # Weight: change from the last weigh-in before the window (or its first one)
    # to the last weigh-in inside it.
    inside = sorted((w for w in weights if _in(w["ts"], lo, hi)), key=lambda w: w["ts"])
    before = [w for w in weights if w["ts"] < lo]
    change = latest = None
    if inside:
        latest = inside[-1]["weight"]
        base = max(before, key=lambda w: w["ts"]) if before else inside[0]
        if base is not inside[-1]:
            change = round(latest - base["weight"], 1)
    weigh_days = {w["ts"].astimezone(tz).date() for w in inside}
    weight_pts = len(weigh_days) * POINTS["weigh_in"]

    # Activity
    acts = [e for e in exercises if _in(e["ts"], lo, hi)]
    act_pts = sum(activity_points(e) for e in acts)

    return {
        "points": fast_pts + weight_pts + act_pts,
        "points_by": {"fasting": fast_pts, "weight": weight_pts, "activity": act_pts},
        "fasted_hours": round(fasted, 1),
        "fasts": len(done),
        "goals_met": len(met),
        "weigh_ins": len(weigh_days),
        "weight_change": change,
        "weight_latest": latest,
        "activities": len(acts),
        "activity_minutes": round(sum(e.get("duration_min") or 0 for e in acts)),
        "distance": round(sum(e.get("distance") or 0 for e in acts), 1),
    }


def lifetime_points(fasts, weights, exercises, tz):
    weigh_days = {w["ts"].astimezone(tz).date() for w in weights}
    return (sum(fast_points(f) for f in fasts if f["end_utc"])
            + len(weigh_days) * POINTS["weigh_in"]
            + sum(activity_points(e) for e in exercises))


def fasted_days(fasts, now, tz):
    """Local days that count as fasted: the day a fast ended (today for the active
    one) and every whole day inside a fast that spans several days."""
    days = set()
    for f in fasts:
        first = f["start_utc"].astimezone(tz).date()
        last = (f["end_utc"] or now).astimezone(tz).date()
        days.add(last)
        d = first + timedelta(days=1)
        while d < last:
            days.add(d)
            d += timedelta(days=1)
    return days


def streak(fasts, now, tz):
    """Consecutive fasted days up to today. A streak is still alive until today ends,
    so if today has no fast yet it counts back from yesterday."""
    days = fasted_days(fasts, now, tz)
    d = now.astimezone(tz).date()
    if d not in days:
        d -= timedelta(days=1)
    n = 0
    while d in days:
        n += 1
        d -= timedelta(days=1)
    return n


def build(period, fasts, weights, exercises, now, tz):
    (lo, hi), (plo, phi) = windows(now, tz, period)
    total = lifetime_points(fasts, weights, exercises, tz)
    level = total // LEVEL_POINTS + 1
    return {
        "period": period,
        "current": summarize(fasts, weights, exercises, lo, hi, now, tz) | {"start": lo.date()},
        "prior": summarize(fasts, weights, exercises, plo, phi, now, tz) | {"start": plo.date()},
        "lifetime": {
            "points": total,
            "level": level,
            "level_points": total - (level - 1) * LEVEL_POINTS,
            "level_size": LEVEL_POINTS,
        },
        "streak": streak(fasts, now, tz),
        "rules": RULES,
    }
