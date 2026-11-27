"""Scheduled work. Run every 15 minutes from cron:

    python -m app.cron

Idempotent: every step is recorded in step_log and never posted twice for
the same (round, countdown cycle). Failed posts are retried next run.
"""
import fcntl
import json
import logging
import os
import sys
from contextlib import contextmanager
from datetime import datetime, timedelta

from . import counting, db, messages, schedule, voting, webhook
from .config import Config
from .messages import escape_md, mention

log = logging.getLogger('app.cron')

def _log_row(conn, cfg, round_id, cycle, step, t_date, status, *, message=None, mentions=None,
             note=None, error=None, now=None):
    conn.execute(
        """INSERT INTO step_log (club_id, round_id, cycle, step, t_date, status, sent_at, message,
           mentions_json, note, error) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (cfg.club_id, round_id, cycle, step, t_date.isoformat() if t_date else None, status,
         counting._now_iso(now) if (now and status == 'sent') else None, message,
         json.dumps(mentions) if mentions is not None else None, note, error))


def post(conn, cfg, now, rnd_id, cycle, step, t_date, content, mentions, *, note=None,
         covered=(), on_success=None):
    """Send a message; record it as sent (plus covered steps as skipped) or failed."""
    content = messages.truncate(content)
    try:
        webhook.send(cfg, content, mentions)
    except webhook.WebhookError as e:
        with db.transaction(conn):
            _log_row(conn, cfg, rnd_id, cycle, step, t_date, 'failed', message=content,
                     mentions=mentions, note=note, error=str(e))
        log.error('step %s failed: %s', step, e)
        return False
    with db.transaction(conn):
        _log_row(conn, cfg, rnd_id, cycle, step, t_date, 'sent', message=content,
                 mentions=mentions, note=note, now=now)
        for s in covered:
            _log_row(conn, cfg, rnd_id, cycle, s, t_date, 'skipped', note='catch-up')
        if on_success:
            on_success()
    log.info('posted %s', step)
    return True


def active_non_voters(conn, cfg, rnd):
    """Members with a Discord ID who voted in either of the previous two
    rounds but have no ballot in this one. Empty if there's no history."""
    prev = conn.execute('SELECT id FROM rounds WHERE club_id = ? AND number IN (?, ?)',
                        (cfg.club_id, rnd['number'] - 1, rnd['number'] - 2)).fetchall()
    if not prev:
        return []
    ids = [r['id'] for r in prev]
    q = f"""SELECT DISTINCT m.id, m.discord_id FROM members m JOIN ballots b ON b.member_id = m.id
            WHERE m.club_id = ? AND m.discord_id IS NOT NULL
              AND b.round_id IN ({','.join('?' * len(ids))})
              AND NOT EXISTS (SELECT 1 FROM ballots b2 WHERE b2.member_id = m.id
                              AND b2.round_id = ?)
            ORDER BY m.id"""
    return [r['discord_id'] for r in conn.execute(q, (cfg.club_id, *ids, rnd['id']))]


def step_message(conn, cfg, rnd, step, t, covered):
    """Returns (content, allowed_mentions, note)."""
    book, _ = counting.current_book(conn, cfg.club_id)
    f = dict(site=cfg.base_url, current_book=messages.current_book_phrase(book),
             t_date=schedule.fmt_due(t, cfg))
    catch_up = 'catch-up' if covered else None
    if step == 'countdown':
        return messages.COUNTDOWN.format(**f), webhook.allowed_mentions(everyone=True), catch_up
    if step == 'vote_reminder':
        n = conn.execute('SELECT COUNT(*) FROM ballots WHERE round_id = ?', (rnd['id'],)).fetchone()[0]
        users = active_non_voters(conn, cfg, rnd) if n < 4 else []
        f.update(n_ballots=messages.plural(n, 'ballot'),
                 mentions=' '.join(f'<@{u}>' for u in users))
        if 'countdown' in covered:
            text = messages.VOTE_REMINDER_CATCHUP.format(**f)
            return text.strip(), webhook.allowed_mentions(everyone=True, users=users), 'catch-up'
        return (messages.VOTE_REMINDER.format(**f).strip(),
                webhook.allowed_mentions(users=users), catch_up)
    raise ValueError(step)


def handle_cancellations(conn, cfg, now):
    """Undo of the countdown button after something was posted."""
    rnd = schedule.current_round(conn, cfg.club_id)
    if rnd is None:
        return
    active_cycle = rnd['cycle'] if rnd['countdown_at'] else None
    cycles = [r['cycle'] for r in conn.execute(
        "SELECT DISTINCT cycle FROM step_log WHERE round_id = ? AND status = 'sent' "
        "AND step != 'cancel'", (rnd['id'],))]
    for cycle in cycles:
        if cycle == active_cycle or schedule.step_done(conn, rnd['id'], cycle, 'cancel'):
            continue
        if active_cycle is not None:
            # Pressed again before we announced the cancellation: just move on.
            with db.transaction(conn):
                _log_row(conn, cfg, rnd['id'], cycle, 'cancel', None, 'skipped',
                         note='countdown pressed again')
            continue
        book, _ = counting.current_book(conn, cfg.club_id)
        post(conn, cfg, now, rnd['id'], cycle, 'cancel', None,
             messages.CANCEL.format(current_book=messages.current_book_phrase(book)),
             webhook.allowed_mentions())


def handle_steps(conn, cfg, now):
    rnd = schedule.current_round(conn, cfg.club_id)
    if rnd is None or not rnd['countdown_at']:
        return
    t = schedule.round_t(rnd)
    cycle = rnd['cycle']
    due = schedule.step_dues(schedule.countdown_time(rnd), t, cfg)
    overdue = [s for s in due if due[s] <= now and not schedule.step_done(conn, rnd['id'], cycle, s)]
    if not overdue:
        return
    latest, covered = overdue[-1], overdue[:-1]
    if latest == 'count':
        counting.perform_count(conn, cfg, now, t_date=t, covered=covered)
        counting.flush_pending(conn, cfg)
        return
    content, mentions, note = step_message(conn, cfg, rnd, latest, t, covered)
    post(conn, cfg, now, rnd['id'], cycle, latest, t, content, mentions, note=note, covered=covered)


def handle_nudge(conn, cfg, now):
    last = conn.execute("SELECT * FROM rounds WHERE club_id = ? AND status = 'counted' "
                        "ORDER BY number DESC LIMIT 1", (cfg.club_id,)).fetchone()
    if last is None or not last['nudge_due_at'] or not last['previous_book_id']:
        return
    if now < datetime.fromisoformat(last['nudge_due_at']):
        return
    cycle = last['count_cycle'] or 0
    if schedule.step_done(conn, last['id'], cycle, 'nudge'):
        return
    pb = conn.execute("""SELECT pb.*, m.discord_id FROM previous_books pb
                         LEFT JOIN members m ON m.id = pb.nominator_id WHERE pb.id = ?""",
                      (last['previous_book_id'],)).fetchone()
    if (pb['reading_assignment'] or '').strip():
        with db.transaction(conn):
            _log_row(conn, cfg, last['id'], cycle, 'nudge', None, 'skipped',
                     note='assignment already entered')
        return
    content = messages.NUDGE.format(nominator_mention=mention(pb['discord_id'], pb['nominator_name']),
                                    title=escape_md(pb['title']), site=cfg.base_url)
    users = [pb['discord_id']] if pb['discord_id'] else []
    post(conn, cfg, now, last['id'], cycle, 'nudge', None, content,
         webhook.allowed_mentions(users=users))


def handle_meeting_reminder(conn, cfg, now):
    """The day before each meeting, at POST_TIME: say in #planning what the
    meeting covers and tag its facilitator. Retried until the meeting day."""
    if not cfg.discord_planning_webhook_url:
        return
    today = schedule.local_today(now, cfg)
    skipped = schedule.skipped_dates(conn, cfg.club_id)
    meeting = schedule.first_open_after(today, cfg.meeting_anchor, skipped)
    if (meeting - today).days != 1 or now < schedule.at_post_time(today, cfg):
        return
    _, book = counting.current_book(conn, cfg.club_id)
    if book is None:
        return
    key = (cfg.club_id, meeting.isoformat())
    with db.transaction(conn):
        claimed = conn.execute(
            "INSERT OR IGNORE INTO meeting_reminders (club_id, meeting_date, status) "
            "VALUES (?, ?, 'sending')", key).rowcount or conn.execute(
            "UPDATE meeting_reminders SET status = 'sending' WHERE club_id = ? AND meeting_date = ? "
            "AND status = 'failed'", key).rowcount
    if not claimed:
        return

    # An assignment counts for this meeting if it was saved on or after the previous one.
    previous = meeting - timedelta(days=schedule.GRID_DAYS)
    while previous in skipped:
        previous -= timedelta(days=schedule.GRID_DAYS)
    set_at = book['reading_assignment_set_at']
    current = bool(book['reading_assignment'] and set_at and schedule.local_today(
        datetime.fromisoformat(set_at.replace('Z', '+00:00')), cfg) >= previous)
    discord_id, name = counting.facilitator(conn, book)
    who = mention(discord_id, name)
    if current:
        content = messages.MEETING_REMINDER.format(assignment=escape_md(book['reading_assignment']),
                                                   facilitator=who)
    else:
        content = messages.MEETING_REMINDER_NO_ASSIGNMENT.format(facilitator=who, site=cfg.base_url)
    content = messages.truncate(content)
    try:
        webhook.send(cfg, content, webhook.allowed_mentions(users=[discord_id] if discord_id else []),
                     url=cfg.discord_planning_webhook_url)
    except webhook.WebhookError as e:
        with db.transaction(conn):
            conn.execute("UPDATE meeting_reminders SET status = 'failed', message = ?, error = ? "
                         "WHERE club_id = ? AND meeting_date = ?", (content, str(e), *key))
        log.error('meeting reminder failed: %s', e)
        return
    with db.transaction(conn):
        conn.execute("UPDATE meeting_reminders SET status = 'sent', message = ?, error = NULL, "
                     "sent_at = ? WHERE club_id = ? AND meeting_date = ?",
                     (content, counting._now_iso(now), *key))
    log.info('posted meeting reminder for %s', meeting)


def run(conn, cfg, now=None):
    now = now or schedule.utcnow()
    counting.flush_pending(conn, cfg)
    handle_cancellations(conn, cfg, now)
    handle_steps(conn, cfg, now)
    handle_nudge(conn, cfg, now)
    handle_meeting_reminder(conn, cfg, now)


@contextmanager
def lock(cfg):
    """Yields True if this process holds the cron lock, False if another one does."""
    lock_path = cfg.database_path + '.cron.lock'
    os.makedirs(os.path.dirname(os.path.abspath(lock_path)), exist_ok=True)
    with open(lock_path, 'w') as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        yield True


def main():
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    cfg = Config.from_env()
    with lock(cfg) as held:
        if not held:
            log.warning('another cron run is in progress; exiting')
            return 0
        conn = db.connect(cfg.database_path)
        db.init_schema(conn)
        db.ensure_club(conn, cfg.club_id, cfg.club_name)
        run(conn, cfg)
        from .setup_check import record
        record(conn, 'last_cron_run')
    return 0


if __name__ == '__main__':
    sys.exit(main())
