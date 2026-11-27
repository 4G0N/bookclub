"""Admin page and actions."""
from datetime import date

from flask import Blueprint, flash, g, redirect, render_template, request, url_for

from . import counting, cron, db, messages, schedule, voting, webhook
from .auth import admin_required, cfg, get_db
from .views import club_state

bp = Blueprint('admin', __name__, url_prefix='/admin')


@bp.route('/')
@admin_required
def index():
    conn = get_db()
    c = cfg()
    state = club_state(conn)
    skipped = schedule.skipped_dates(conn, c.club_id)
    calendar = [{'date': d, 'skipped': d in skipped, 'is_t': d == state['T']}
                for d in schedule.upcoming_grid_dates(state['today'], c.meeting_anchor, 8)]
    steps = schedule.schedule_table(conn, c, state['now'])
    members = conn.execute('SELECT * FROM members WHERE club_id = ? ORDER BY name COLLATE NOCASE',
                           (c.club_id,)).fetchall()
    ballots = voting.round_ballots(conn, state['round']['id']) if state['round'] else []
    noms = voting.active_nominations(conn, c.club_id)
    last_counted = conn.execute("SELECT number FROM rounds WHERE club_id = ? AND status = 'counted' "
                                "ORDER BY number DESC LIMIT 1", (c.club_id,)).fetchone()
    return render_template('admin.html', s=state, calendar=calendar, steps=steps, members=members,
                           ballots=ballots, noms=noms, last_counted=last_counted,
                           webhook_configured=bool(c.discord_webhook_url),
                           webhook_redacted=webhook.redact(c.discord_webhook_url),
                           test_message=messages.TEST.format(site=c.base_url))


def back(msg, category='success'):
    flash(msg, category)
    return redirect(url_for('admin.index'))


@bp.route('/skip', methods=['POST'])
@admin_required
def skip():
    conn = get_db()
    c = cfg()
    try:
        d = date.fromisoformat(request.form.get('date', ''))
    except ValueError:
        return back('Invalid date.', 'error')
    today = schedule.local_today(schedule.utcnow(), c)
    if not schedule.is_grid_date(d, c.meeting_anchor) or d < today:
        return back('Only upcoming meeting dates can be skipped.', 'error')
    with db.transaction(conn):
        if request.form.get('action') == 'unskip':
            conn.execute('DELETE FROM skipped_dates WHERE club_id = ? AND date = ?',
                         (c.club_id, d.isoformat()))
            msg = f'{schedule.fmt_date(d)} is back on the calendar.'
        else:
            conn.execute('INSERT OR IGNORE INTO skipped_dates (club_id, date) VALUES (?, ?)',
                         (c.club_id, d.isoformat()))
            msg = f'{schedule.fmt_date(d)} is skipped.'
    return back(msg)


@bp.route('/countdown/undo', methods=['POST'])
@admin_required
def countdown_undo():
    conn = get_db()
    with db.transaction(conn):
        rnd = schedule.current_round(conn, cfg().club_id)
        if rnd is None or not rnd['countdown_at']:
            return back('No countdown is running.', 'error')
        conn.execute('UPDATE rounds SET countdown_at = NULL, countdown_by = NULL, count_on = NULL '
                     'WHERE id = ?', (rnd['id'],))
    return back('Countdown cancelled. Ballots are kept. If anything was already posted, a '
                '"never mind" message goes out on the next cron run.')


@bp.route('/count', methods=['POST'])
@admin_required
def count_now():
    if request.form.get('confirm') != 'yes':
        return back('Tick the confirmation box to count now.', 'error')
    conn = get_db()
    try:
        counting.perform_count(conn, cfg(), schedule.utcnow())
    except counting.CountError as e:
        return back(str(e), 'error')
    posted = counting.flush_pending(conn, cfg())
    return back('Counted.' + ('' if posted else ' The announcement failed to post; cron will retry.'),
                'success' if posted else 'error')


@bp.route('/undo-count', methods=['POST'])
@admin_required
def undo_count():
    if request.form.get('confirm') != 'yes':
        return back('Tick the confirmation box to undo the last count.', 'error')
    try:
        n = counting.undo_last_count(get_db(), cfg())
    except counting.UndoError as e:
        return back(str(e), 'error')
    return back(f'Round {n} is open again. Nothing was posted to Discord. '
                'Fix what went wrong, then use "Count now".')


@bp.route('/test-webhook', methods=['POST'])
@admin_required
def test_webhook():
    c = cfg()
    content = (request.form.get('content') or '').strip() or messages.TEST.format(site=c.base_url)
    everyone = request.form.get('everyone') == 'yes'
    if everyone and '@everyone' not in content:
        content = '@everyone ' + content
    try:
        webhook.send(c, messages.truncate(content), webhook.allowed_mentions(everyone=everyone))
    except webhook.WebhookError as e:
        return back(f'Webhook failed: {e}', 'error')
    if everyone:
        from .setup_check import record
        record(get_db(), 'last_everyone_test')
    return back('Message sent. Check #announcements.')


@bp.route('/run-cron', methods=['POST'])
@admin_required
def run_cron():
    cron.run(get_db(), cfg())
    return back('Scheduled tasks ran. See the step table for results.')


@bp.route('/ballots/<int:bid>/delete', methods=['POST'])
@admin_required
def ballot_delete(bid):
    conn = get_db()
    with db.transaction(conn):
        conn.execute("""DELETE FROM ballots WHERE id = ? AND round_id IN
                        (SELECT id FROM rounds WHERE club_id = ? AND status = 'open')""",
                     (bid, cfg().club_id))
    return back('Ballot deleted.')


@bp.route('/members/<int:mid>/unlink', methods=['POST'])
@admin_required
def member_unlink(mid):
    conn = get_db()
    with db.transaction(conn):
        conn.execute('UPDATE members SET discord_id = NULL, discord_username = NULL '
                     'WHERE id = ? AND club_id = ?', (mid, cfg().club_id))
    return back('Unlinked. That person will see "Which of these is you?" on their next visit.')


@bp.route('/members/<int:mid>/assign', methods=['POST'])
@admin_required
def member_assign(mid):
    conn = get_db()
    discord_id = (request.form.get('discord_id') or '').strip()
    if not discord_id.isdigit():
        return back('A Discord user ID is a long number.', 'error')
    with db.transaction(conn):
        other = conn.execute('SELECT name FROM members WHERE club_id = ? AND discord_id = ? '
                             'AND id != ?', (cfg().club_id, discord_id, mid)).fetchone()
        if other:
            return back(f"That Discord ID is linked to {other['name']}; unlink it first.", 'error')
        conn.execute('UPDATE members SET discord_id = ? WHERE id = ? AND club_id = ?',
                     (discord_id, mid, cfg().club_id))
    return back('Discord ID assigned.')


@bp.route('/members/<int:mid>/rename', methods=['POST'])
@admin_required
def member_rename(mid):
    name = (request.form.get('name') or '').strip()
    if not name or len(name) > 80:
        return back('Enter a name (up to 80 characters).', 'error')
    conn = get_db()
    with db.transaction(conn):
        conn.execute('UPDATE members SET name = ? WHERE id = ? AND club_id = ?',
                     (name, mid, cfg().club_id))
    return back('Renamed.')
