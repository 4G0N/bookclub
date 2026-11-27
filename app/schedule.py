"""Meeting grid and step schedule.

Meetings fall every 14 days on a grid anchored at MEETING_ANCHOR. Admins may
skip grid dates (the grid never shifts). Voting is always open. When a member
presses "Start the countdown" and picks a number of days N, the press time
(countdown_at) and T = press date + N (count_on) are stored.

The countdown announcement is due at countdown_at itself. The other steps
happen at POST_TIME in the club timezone, on a date relative to T.
"""
from datetime import date, datetime, timedelta, timezone

STEP_ORDER = ['countdown', 'vote_reminder', 'count']
VOTE_REMINDER_OFFSET_DAYS = -3
COUNTDOWN_DAYS = range(1, 15)
DEFAULT_COUNTDOWN_DAYS = 7
NUDGE_OFFSET_DAYS = 1
GRID_DAYS = 14


def utcnow():
    """The current time. Tests monkeypatch this."""
    return datetime.now(timezone.utc)


def is_grid_date(d, anchor):
    return (d - anchor).days % GRID_DAYS == 0


def grid_on_or_after(d, anchor):
    r = (d - anchor).days % GRID_DAYS
    return d if r == 0 else d + timedelta(days=GRID_DAYS - r)


def first_open_on_or_after(d, anchor, skipped):
    g = grid_on_or_after(d, anchor)
    while g in skipped:
        g += timedelta(days=GRID_DAYS)
    return g


def first_open_after(d, anchor, skipped):
    return first_open_on_or_after(d + timedelta(days=1), anchor, skipped)


def parse_utc(value):
    """Datetime for a stored '...Z' timestamp."""
    return datetime.fromisoformat(value.replace('Z', '+00:00'))


def iso_utc(dt):
    """The stored '...Z' form of an aware datetime (inverse of parse_utc)."""
    return dt.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def at_post_time(d, cfg):
    """Aware datetime for POST_TIME on local date d (DST-aware)."""
    return datetime.combine(d, cfg.post_time, tzinfo=cfg.timezone)


def step_dues(countdown_at, t, cfg):
    """{step: due datetime} for a countdown started at countdown_at and ending at T.
    The vote reminder is left out when it would fall on or before the press day."""
    due = {'countdown': countdown_at}
    reminder = t + timedelta(days=VOTE_REMINDER_OFFSET_DAYS)
    if reminder > local_today(countdown_at, cfg):
        due['vote_reminder'] = at_post_time(reminder, cfg)
    due['count'] = at_post_time(t, cfg)
    return due


def local_today(now, cfg):
    return now.astimezone(cfg.timezone).date()


def upcoming_grid_dates(today, anchor, n):
    g = grid_on_or_after(today, anchor)
    return [g + timedelta(days=GRID_DAYS * i) for i in range(n)]


def fmt_date(d):
    """'Friday, October 2'"""
    return f'{d:%A, %B} {d.day}'


def fmt_due(d, cfg):
    """'Friday, October 2 at 10:00 AM EDT'"""
    dt = at_post_time(d, cfg)
    hour = dt.hour % 12 or 12
    ampm = 'AM' if dt.hour < 12 else 'PM'
    return f'{fmt_date(d)} at {hour}:{dt.minute:02d} {ampm} {dt.tzname()}'


# ---------------------------------------------------------------- DB helpers

def skipped_dates(conn, club_id):
    rows = conn.execute('SELECT date FROM skipped_dates WHERE club_id = ?', (club_id,))
    return {date.fromisoformat(r['date']) for r in rows}


def current_round(conn, club_id):
    return conn.execute(
        "SELECT * FROM rounds WHERE club_id = ? AND status = 'open' ORDER BY number DESC LIMIT 1",
        (club_id,)).fetchone()


def last_counted_round(conn, club_id):
    return conn.execute(
        "SELECT * FROM rounds WHERE club_id = ? AND status = 'counted' ORDER BY number DESC LIMIT 1",
        (club_id,)).fetchone()


def next_meeting(conn, cfg, now):
    """The first meeting date after today that isn't skipped."""
    return first_open_after(local_today(now, cfg), cfg.meeting_anchor, skipped_dates(conn, cfg.club_id))


def countdown_time(rnd):
    """When "Start the countdown" was pressed for this round, or None."""
    return parse_utc(rnd['countdown_at']) if rnd and rnd['countdown_at'] else None


def round_t(rnd):
    """T, the count date, or None if no countdown is running."""
    return date.fromisoformat(rnd['count_on']) if rnd and rnd['countdown_at'] else None


DONE_STATUSES = ('sent', 'skipped', 'pending')


def step_rows(conn, round_id, cycle, step):
    return conn.execute(
        'SELECT * FROM step_log WHERE round_id = ? AND cycle = ? AND step = ? ORDER BY id',
        (round_id, cycle, step)).fetchall()


def step_done(conn, round_id, cycle, step):
    return any(r['status'] in DONE_STATUSES for r in step_rows(conn, round_id, cycle, step))


def step_status(conn, round_id, cycle, step):
    """Human-readable status for the admin table."""
    rows = step_rows(conn, round_id, cycle, step)
    for r in reversed(rows):
        if r['status'] == 'sent':
            return 'sent', r
        if r['status'] == 'skipped':
            return 'skipped' + (f" ({r['note']})" if r['note'] else ''), r
        if r['status'] == 'pending':
            return 'sending (retrying)' if r['error'] else 'sending', r
    if rows:
        return 'failed (will retry)', rows[-1]
    return 'pending', None


def schedule_table(conn, cfg, now):
    """Rows describing every step for the admin page."""
    rnd = current_round(conn, cfg.club_id)
    out = []
    if rnd is not None:
        t = round_t(rnd)
        if t is not None:
            for step, due in step_dues(countdown_time(rnd), t, cfg).items():
                status, row = step_status(conn, rnd['id'], rnd['cycle'], step)
                out.append({'step': step, 'due': due, 'status': status,
                            'row': row, 'round_number': rnd['number']})
    last = last_counted_round(conn, cfg.club_id)
    if cfg.discord_planning_webhook_url:
        meeting = next_meeting(conn, cfg, now)
        row = conn.execute('SELECT * FROM meeting_reminders WHERE club_id = ? AND meeting_date = ?',
                           (cfg.club_id, meeting.isoformat())).fetchone()
        status = {'sent': 'sent', 'failed': 'failed (will retry)', 'sending': 'sending'}.get(
            row['status'] if row else None, 'pending')
        out.append({'step': 'meeting_reminder', 'due': at_post_time(meeting - timedelta(days=1), cfg),
                    'status': status, 'row': row, 'round_number': rnd['number'] if rnd else ''})
    if last is not None and last['nudge_due_at']:
        status, row = step_status(conn, last['id'], last['count_cycle'] or 0, 'nudge')
        out.append({'step': 'nudge', 'due': datetime.fromisoformat(last['nudge_due_at']),
                    'status': status, 'row': row, 'round_number': last['number']})
    return out
