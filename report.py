"""PDF report (fpdf2) and email delivery (SMTP).

The PDF is light-themed for printing. Times are rendered in the timezone the
browser sends. Email can only go to addresses listed in REPORT_TO, so the
endpoint can't be used to send mail anywhere else.
"""
import math
import os
import smtplib
import ssl
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fpdf import FPDF
from fpdf.fonts import FontFace

SMTP_HOST = os.environ.get("SMTP_HOST", "").strip()
SMTP_PORT = int(os.environ.get("SMTP_PORT", 587))
# starttls | ssl | none. Blank means the default, so an empty line in .env never turns TLS off.
SMTP_SECURITY = (os.environ.get("SMTP_SECURITY") or "starttls").strip().lower()
if SMTP_SECURITY not in ("starttls", "ssl", "none"):
    raise RuntimeError("SMTP_SECURITY must be starttls, ssl or none.")
SMTP_USERNAME = os.environ.get("SMTP_USERNAME", "").strip()
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
SMTP_FROM = os.environ.get("SMTP_FROM", "").strip() or SMTP_USERNAME
RECIPIENTS = [s.strip() for s in os.environ.get("REPORT_TO", "").split(",") if s.strip()]

FONT_DIR = os.environ.get("REPORT_FONT_DIR", "/usr/share/fonts/truetype/dejavu")

TEXT = (15, 23, 42)
MUTED = (100, 116, 139)
FAINT = (148, 163, 184)
LINE = (226, 232, 240)
TILE = (246, 248, 250)
ACCENT = (13, 148, 136)
DONE = (22, 163, 74)
WARN = (180, 83, 9)


def email_configured():
    return bool(SMTP_HOST and SMTP_FROM and RECIPIENTS)


def zone(name):
    try:
        return ZoneInfo(name) if name else timezone.utc
    except (ZoneInfoNotFoundError, ValueError):
        return timezone.utc


def period_label(start, end):
    if start == end:
        return start.strftime("%b %-d, %Y")
    if start.year == end.year:
        return f"{start.strftime('%b %-d')} – {end.strftime('%b %-d, %Y')}"
    return f"{start.strftime('%b %-d, %Y')} – {end.strftime('%b %-d, %Y')}"


def filename(start, end):
    return f"fasting-report-{start.isoformat()}-to-{end.isoformat()}.pdf"


def hm(seconds):
    m = int(max(0, seconds) // 60)
    return f"{m // 60}h {m % 60:02d}m" if m >= 60 else f"{m}m"


def num(v, digits=1):
    s = f"{v:.{digits}f}"
    return s.rstrip("0").rstrip(".") if "." in s else s


def signed(v, digits=1):
    return ("+" if v > 0 else "−" if v < 0 else "±") + num(abs(v), digits)


# ---------------------------------------------------------------------- the PDF
class _PDF(FPDF):
    def __init__(self, footer_text):
        super().__init__(orientation="P", unit="mm", format="Letter")
        self.footer_text = footer_text
        path = lambda f: os.path.join(FONT_DIR, f)
        # Debian's fonts-dejavu-core has regular + bold but no Sans Oblique.
        self.unicode = os.path.exists(path("DejaVuSans.ttf")) and os.path.exists(path("DejaVuSans-Bold.ttf"))
        if self.unicode:
            self.add_font("body", "", path("DejaVuSans.ttf"))
            self.add_font("body", "B", path("DejaVuSans-Bold.ttf"))
            oblique = path("DejaVuSans-Oblique.ttf")
            self.add_font("body", "I", oblique if os.path.exists(oblique) else path("DejaVuSans.ttf"))
            self.family = "body"
        else:                                   # core font: Latin-1 only
            self.family = "helvetica"
        self.set_margins(16, 16, 16)
        self.set_auto_page_break(True, margin=18)

    def t(self, s):
        """Text safe for the active font."""
        s = "" if s is None else str(s)
        if self.unicode:
            return s
        for a, b in (("–", "-"), ("—", "-"), ("−", "-"), ("→", "->"), ("✓", "yes"), ("·", "|"), ("±", "+/-")):
            s = s.replace(a, b)
        return s.encode("latin-1", "replace").decode("latin-1")

    def font(self, size, style="", color=TEXT):
        self.set_font(self.family, style, size)
        self.set_text_color(*color)

    def footer(self):
        self.set_y(-12)
        self.font(7.5, color=FAINT)
        self.cell(0, 5, self.t(self.footer_text), align="L")
        self.set_x(self.l_margin)
        self.cell(0, 5, f"{self.page_no()} / {{nb}}", align="R")

    @property
    def content_w(self):
        return self.w - self.l_margin - self.r_margin


def _section(pdf, title):
    if pdf.get_y() > pdf.h - 60:
        pdf.add_page()
    pdf.ln(5)
    pdf.font(12.5, "B")
    pdf.cell(0, 7, pdf.t(title), new_x="LMARGIN", new_y="NEXT")
    y = pdf.get_y()
    pdf.set_draw_color(*LINE)
    pdf.set_line_width(0.3)
    pdf.line(pdf.l_margin, y, pdf.l_margin + pdf.content_w, y)
    pdf.ln(3)


def _tiles(pdf, tiles):
    """A row of stat tiles: [(label, value, sub), ...]."""
    gap = 3
    w = (pdf.content_w - gap * (len(tiles) - 1)) / len(tiles)
    h = 20
    x0, y0 = pdf.l_margin, pdf.get_y()
    for i, (label, value, sub) in enumerate(tiles):
        x = x0 + i * (w + gap)
        pdf.set_fill_color(*TILE)
        pdf.rect(x, y0, w, h, style="F", round_corners=True, corner_radius=2)
        pdf.set_xy(x + 3, y0 + 2.5)
        pdf.font(6.8, "B", MUTED)
        pdf.cell(w - 6, 3.5, pdf.t(label.upper()))
        pdf.set_xy(x + 3, y0 + 6.5)
        pdf.font(13, "B")
        pdf.cell(w - 6, 7, pdf.t(value))
        pdf.set_xy(x + 3, y0 + 14)
        pdf.font(7, color=MUTED)
        pdf.cell(w - 6, 3.5, pdf.t(sub or ""))
    pdf.set_xy(x0, y0 + h + 3)


def _table(pdf, headings, rows, widths, align=None):
    if not rows:
        return
    align = align or ["LEFT"] * len(headings)
    pdf.font(8.2)
    pdf.set_draw_color(*LINE)
    pdf.set_fill_color(255, 255, 255)      # don't inherit a fill left over from tiles/chart
    with pdf.table(
        col_widths=widths,
        text_align=align,
        line_height=5.2,
        borders_layout="HORIZONTAL_LINES",
        headings_style=FontFace(emphasis="BOLD", color=MUTED, size_pt=7.2, fill_color=TILE),
        cell_fill_mode="NONE",
        padding=(1.2, 1.5),
    ) as table:
        r = table.row()
        for h in headings:
            r.cell(pdf.t(h))
        for row in rows:
            r = table.row()
            for c in row:
                r.cell(pdf.t(c))
    pdf.ln(2)


def _note(pdf, text):
    pdf.font(9, color=MUTED)
    pdf.multi_cell(0, 5, pdf.t(text), new_x="LMARGIN", new_y="NEXT")


def _nice_ticks(lo, hi, count=4):
    span = (hi - lo) or 1
    step0 = span / count
    mag = 10 ** math.floor(math.log10(step0))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= step0)
    t0 = math.floor(lo / step) * step
    ticks = []
    v = t0
    while v <= hi + step / 2:
        ticks.append(round(v, 6))
        v += step
    if ticks[-1] < hi:
        ticks.append(round(v, 6))
    return ticks


def linear_fit(points):
    """Least squares over (t_seconds, value). Returns (at(t), slope_per_week) or None."""
    if len(points) < 3:
        return None
    n = len(points)
    mt = sum(p[0] for p in points) / n
    mv = sum(p[1] for p in points) / n
    sxx = sum((p[0] - mt) ** 2 for p in points)
    if not sxx:
        return None
    b = sum((p[0] - mt) * (p[1] - mv) for p in points) / sxx
    return (lambda t: mv + b * (t - mt)), b * 7 * 86400


def _weight_chart(pdf, weights, tz, unit):
    pts = [(w["ts"].timestamp(), w["weight"]) for w in weights]
    fit = linear_fit(pts)
    x0, y0, W, H = pdf.l_margin + 10, pdf.get_y() + 2, pdf.content_w - 12, 52
    t0, t1 = pts[0][0], pts[-1][0]
    vals = [p[1] for p in pts] + ([fit[0](t0), fit[0](t1)] if fit else [])
    ticks = _nice_ticks(min(vals), max(vals))
    v0, v1 = ticks[0], ticks[-1]
    X = lambda t: x0 + (t - t0) / ((t1 - t0) or 1) * W
    Y = lambda v: y0 + H - (v - v0) / ((v1 - v0) or 1) * H

    pdf.set_line_width(0.2)
    pdf.set_draw_color(*LINE)
    pdf.font(6.8, color=MUTED)
    for v in ticks:
        pdf.line(x0, Y(v), x0 + W, Y(v))
        pdf.set_xy(pdf.l_margin - 2, Y(v) - 2)
        pdf.cell(11, 4, num(v), align="R")
    pdf.set_xy(x0, y0 + H + 1)
    pdf.cell(40, 4, datetime.fromtimestamp(t0, tz).strftime("%b %-d"))
    pdf.set_xy(x0 + W - 40, y0 + H + 1)
    pdf.cell(40, 4, datetime.fromtimestamp(t1, tz).strftime("%b %-d"), align="R")

    if fit:   # trend: thin, dashed, muted, behind the data
        pdf.set_draw_color(*FAINT)
        pdf.set_line_width(0.35)
        pdf.set_dash_pattern(dash=1.6, gap=1.2)
        pdf.line(X(t0), Y(fit[0](t0)), X(t1), Y(fit[0](t1)))
        pdf.set_dash_pattern()
    pdf.set_draw_color(*ACCENT)
    pdf.set_line_width(0.55)
    for (ta, va), (tb, vb) in zip(pts, pts[1:]):
        pdf.line(X(ta), Y(va), X(tb), Y(vb))
    if len(pts) <= 60:
        pdf.set_fill_color(*ACCENT)
        for t, v in pts:
            pdf.ellipse(X(t) - 0.75, Y(v) - 0.75, 1.5, 1.5, style="F")

    # key
    ky = y0 + H + 6.5
    pdf.set_draw_color(*ACCENT)
    pdf.set_line_width(0.55)
    pdf.line(x0, ky, x0 + 6, ky)
    pdf.set_xy(x0 + 7, ky - 2)
    pdf.font(7, color=MUTED)
    pdf.cell(22, 4, "Weigh-ins")
    if fit:
        kx = x0 + 30
        pdf.set_draw_color(*FAINT)
        pdf.set_line_width(0.35)
        pdf.set_dash_pattern(dash=1.6, gap=1.2)
        pdf.line(kx, ky, kx + 6, ky)
        pdf.set_dash_pattern()
        pdf.set_xy(kx + 7, ky - 2)
        pdf.cell(60, 4, pdf.t(f"Trend {signed(fit[1])} {unit}/wk"))
    pdf.set_xy(pdf.l_margin, ky + 4)


def build_pdf(data, start, end, tz, *, now, weight_unit="lb", distance_unit="mi", extended_hours=24.0):
    lo = datetime.combine(start, datetime.min.time(), tz)
    hi = datetime.combine(end + timedelta(days=1), datetime.min.time(), tz)
    local = lambda dt: dt.astimezone(tz)
    when = lambda dt: local(dt).strftime("%a %b %-d, %-I:%M %p")
    gen = local(now)

    pdf = _PDF(f"Health & Fasting · {period_label(start, end)}")
    pdf.alias_nb_pages()
    pdf.add_page()

    # ------------------------------------------------------------------ header
    pdf.font(20, "B")
    pdf.cell(0, 10, pdf.t("Health & Fasting Report"), new_x="LMARGIN", new_y="NEXT")
    pdf.font(10, color=MUTED)
    pdf.cell(0, 5.5, pdf.t(f"{period_label(start, end)}  ·  generated {gen.strftime('%b %-d, %Y %-I:%M %p %Z')}"),
             new_x="LMARGIN", new_y="NEXT")

    st = data.get("statement")
    if st and st.get("title"):
        pdf.ln(5)
        y = pdf.get_y()
        pdf.set_x(pdf.l_margin + 5)
        pdf.font(11, "I")
        pdf.multi_cell(pdf.content_w - 5, 6, pdf.t(f"“{st['title']}”" if pdf.unicode else f"\"{st['title']}\""),
                       new_x="LMARGIN", new_y="NEXT")
        if st.get("body"):
            pdf.set_x(pdf.l_margin + 5)
            pdf.font(8.5, color=MUTED)
            pdf.cell(0, 5, pdf.t(f"— {st['body']}"), new_x="LMARGIN", new_y="NEXT")
        pdf.set_fill_color(*ACCENT)
        pdf.rect(pdf.l_margin, y, 1.2, pdf.get_y() - y, style="F")

    # ---------------------------------------------------------------- fasting
    dur = lambda f: ((f["end_utc"] or now) - f["start_utc"]).total_seconds()
    is_ext = lambda f: f["goal_hours"] >= extended_hours or dur(f) >= extended_hours * 3600
    met = lambda f: dur(f) >= f["goal_hours"] * 3600
    done = [f for f in data["fasts"] if f["end_utc"] and lo <= f["end_utc"] < hi]
    active = next((f for f in data["fasts"] if not f["end_utc"]), None)

    _section(pdf, "Fasting")
    if done:
        ext = [f for f in done if is_ext(f)]
        hits = sum(1 for f in done if met(f))
        longest = max(done, key=dur)
        _tiles(pdf, [
            ("Fasts completed", str(len(done)), f"{len(done) - len(ext)} daily · {len(ext)} extended"),
            ("Hours fasted", num(sum(map(dur, done)) / 3600, 0), "total"),
            ("Average fast", hm(sum(map(dur, done)) / len(done)), f"longest {hm(dur(longest))}"),
            ("Goal met", f"{round(100 * hits / len(done))}%", f"{hits} of {len(done)} fasts"),
        ])
    if active:
        _note(pdf, f"In progress: {hm(dur(active))} of a {num(active['goal_hours'])}h goal, "
                   f"started {when(active['start_utc'])}.")
    if not done and not active:
        _note(pdf, "No fasts in this period.")
    if done:
        rows = []
        for f in reversed(done):
            s, e = local(f["start_utc"]), local(f["end_utc"])
            day = (f"{s.strftime('%b %-d')} – {e.strftime('%b %-d')}" if is_ext(f) and s.date() != e.date()
                   else e.strftime("%a %b %-d"))
            rows.append([day, "Extended" if is_ext(f) else "Daily",
                         f"{s.strftime('%-I:%M %p')} → {e.strftime('%-I:%M %p')}",
                         hm(dur(f)), f"{num(f['goal_hours'])}h", "✓" if met(f) else "",
                         f["note"] or ""])
        pdf.ln(1)
        _table(pdf, ["Date", "Type", "Start → End", "Length", "Goal", "Met", "Note"], rows,
               (26, 17, 33, 17, 11, 9, 40), ["LEFT", "LEFT", "LEFT", "RIGHT", "RIGHT", "CENTER", "LEFT"])

    # ----------------------------------------------------------------- weight
    weights = data["weights"]
    _section(pdf, "Weight")
    if weights:
        first, last = weights[0], weights[-1]
        base = data.get("weight_before") or first
        fit = linear_fit([(w["ts"].timestamp(), w["weight"]) for w in weights])
        _tiles(pdf, [
            ("Start", f"{num(base['weight'])} {weight_unit}", local(base["ts"]).strftime("%b %-d")),
            ("Latest", f"{num(last['weight'])} {weight_unit}", local(last["ts"]).strftime("%b %-d")),
            ("Change", f"{signed(last['weight'] - base['weight'])} {weight_unit}", "over the period"),
            ("Trend", f"{signed(fit[1])} {weight_unit}/wk" if fit else "—",
             "best-fit line" if fit else "needs 3+ weigh-ins"),
        ])
        if len(weights) >= 2:
            _weight_chart(pdf, weights, tz, weight_unit)
        rows, prev = [], data.get("weight_before")
        for w in weights:
            rows.append([local(w["ts"]).strftime("%a %b %-d, %-I:%M %p"), f"{num(w['weight'])} {weight_unit}",
                         signed(w["weight"] - prev["weight"]) if prev else "", w["note"] or ""])
            prev = w
        _table(pdf, ["Date", "Weight", "Change", "Note"], list(reversed(rows))[:60], (45, 25, 20, 63),
               ["LEFT", "RIGHT", "RIGHT", "LEFT"])
    else:
        _note(pdf, "No weigh-ins in this period.")

    # --------------------------------------------------------------- activity
    ex = data["exercises"]
    _section(pdf, "Activity")
    if ex:
        mins = sum(x["duration_min"] or 0 for x in ex)
        dist = sum(x["distance"] or 0 for x in ex)
        kinds = {}
        for x in ex:
            kinds[x["kind"]] = kinds.get(x["kind"], 0) + 1
        _tiles(pdf, [
            ("Sessions", str(len(ex)), ", ".join(f"{n} {k}" for k, n in sorted(kinds.items(), key=lambda i: -i[1]))),
            ("Time", hm(mins * 60), f"avg {hm(mins * 60 / len(ex))}"),
            ("Distance", f"{num(dist, 1)} {distance_unit}", "total"),
        ])
        rows = [[local(x["ts"]).strftime("%a %b %-d, %-I:%M %p"), x["kind"].capitalize(),
                 f"{num(x['duration_min'], 0)} min" if x["duration_min"] else "",
                 f"{num(x['distance'], 2)} {distance_unit}" if x["distance"] else "", x["note"] or ""]
                for x in reversed(ex)]
        _table(pdf, ["Date", "Type", "Duration", "Distance", "Note"], rows[:80], (45, 22, 20, 22, 44),
               ["LEFT", "LEFT", "RIGHT", "RIGHT", "LEFT"])
    else:
        _note(pdf, "No activity logged in this period.")

    # ------------------------------------------------------------------ goals
    goals = data.get("goals") or []
    if goals:
        _section(pdf, "Goals")
        today = gen.date()
        rows = []
        for g in goals:
            if g["done"]:
                status = "Achieved"
            elif g["target_date"]:
                left = (g["target_date"] - today).days
                status = (f"{left} days left" if left > 0 else "due today" if left == 0 else f"{-left} days past")
            else:
                status = ""
            rows.append(["✓" if g["done"] else "", g["title"] or "", g["body"] or "",
                         g["target_date"].strftime("%b %-d, %Y") if g["target_date"] else "", status])
        _table(pdf, ["", "Goal", "Detail", "Target", "Status"], rows, (7, 60, 42, 24, 20),
               ["CENTER", "LEFT", "LEFT", "LEFT", "LEFT"])

    return bytes(pdf.output())


# -------------------------------------------------------------------- email
def send(pdf_bytes, fname, to, start, end):
    msg = EmailMessage()
    msg["Subject"] = f"Health & Fasting report: {period_label(start, end)}"
    msg["From"] = SMTP_FROM
    msg["To"] = to
    msg.set_content(f"Your Health & Fasting report for {period_label(start, end)} is attached.\n")
    msg.add_attachment(pdf_bytes, maintype="application", subtype="pdf", filename=fname)

    ctx = ssl.create_default_context()
    if SMTP_SECURITY == "ssl":
        server = smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, context=ctx, timeout=30)
    else:
        server = smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=30)
    with server:
        if SMTP_SECURITY == "starttls":
            server.starttls(context=ctx)
        if SMTP_USERNAME:
            server.login(SMTP_USERNAME, SMTP_PASSWORD)
        server.send_message(msg)
