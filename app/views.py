"""Public pages and member actions."""
import json
from datetime import datetime, timedelta

from flask import Blueprint, abort, flash, g, jsonify, redirect, render_template, request, url_for

from . import counting, cron, db, messages, nominations, openlibrary, schedule, voting, webhook
from .auth import cfg, get_db, member_required

bp = Blueprint('views', __name__)


def init_filters(app):
    @app.template_filter('localdt')
    def localdt(value):
        if not value:
            return ''
        dt = value if isinstance(value, datetime) else datetime.fromisoformat(
            str(value).replace('Z', '+00:00'))
        dt = dt.astimezone(cfg().timezone)
        hour = dt.hour % 12 or 12
        return f"{dt:%a %b} {dt.day}, {dt.year}, {hour}:{dt.minute:02d} {'AM' if dt.hour < 12 else 'PM'} {dt.tzname()}"

    @app.template_filter('longdate')
    def longdate(value):
        if not value:
            return ''
        from datetime import date
        d = value if not isinstance(value, str) else date.fromisoformat(value)
        return f'{schedule.fmt_date(d)}, {d.year}'

    @app.template_filter('due')
    def due(d):
        return schedule.fmt_due(d, cfg())


def club_state(conn):
    c = cfg()
    now = schedule.utcnow()
    today = schedule.local_today(now, c)
    rnd = schedule.current_round(conn, c.club_id)
    t = schedule.round_t(rnd)
    skipped = schedule.skipped_dates(conn, c.club_id)
    title, book = counting.current_book(conn, c.club_id)
    countdown_by = conn.execute('SELECT name FROM members WHERE id = ?', (rnd['countdown_by'],)
                                ).fetchone() if rnd and rnd['countdown_by'] else None
    return {
        'now': now, 'today': today, 'round': rnd, 'T': t,
        'countdown_at': schedule.countdown_time(rnd),
        'countdown_by': countdown_by['name'] if countdown_by else None,
        'next_meeting': schedule.first_open_on_or_after(today, c.meeting_anchor, skipped),
        'current_book_title': title, 'current_book': book,
    }


def can_edit_nomination(n):
    return g.is_admin or (g.member is not None and n['nominator_id'] == g.member['id'])


def can_edit_assignment(book):
    """Any logged-in member. Only admins can name someone else as the leader;
    everyone else who saves it leads that meeting themself."""
    return book is not None and g.member is not None


@bp.route('/')
def index():
    conn = get_db()
    state = club_state(conn)
    leader = None
    if state['round'] is not None:
        res = voting.current_standings(conn, cfg().club_id, state['round']['id'])
        if res and res['ballot_count']:
            titles = {n['id']: n['title'] for n in voting.active_nominations(conn, cfg().club_id)}
            leader = [titles[i] for i in res['winner_ids']]
    n_noms = len(voting.active_nominations(conn, cfg().club_id))
    book = state['current_book']
    can_edit = can_edit_assignment(book)
    if can_edit and g.is_admin:
        members = conn.execute('SELECT id, name FROM members WHERE club_id = ? ORDER BY name COLLATE NOCASE',
                               (cfg().club_id,)).fetchall()
    elif can_edit:
        members = [g.member]
    else:
        members = []
    countdown_options = [(n, state['today'] + timedelta(days=n)) for n in schedule.COUNTDOWN_DAYS]
    assignment_meeting = schedule.first_open_after(state['today'], cfg().meeting_anchor,
                                                   schedule.skipped_dates(conn, cfg().club_id))
    return render_template('index.html', s=state, leader=leader, n_noms=n_noms,
                           countdown_options=countdown_options, assignment_meeting=assignment_meeting,
                           default_days=schedule.DEFAULT_COUNTDOWN_DAYS,
                           can_edit_assignment=can_edit, members=members,
                           facilitator=counting.facilitator(conn, book)[1] if book else None,
                           facilitator_id=((book['facilitator_id'] or book['nominator_id']) if g.is_admin
                                           else g.member['id'] if g.member else None) if book else None)


@bp.route('/countdown', methods=['POST'])
@member_required
def countdown():
    """"Start the countdown": schedule the count for the chosen number of days
    from today and announce it now. Undo is on the admin page."""
    conn = get_db()
    c = cfg()
    now = schedule.utcnow()
    days = request.form.get('days', type=int)
    if days not in schedule.COUNTDOWN_DAYS:
        flash('Pick how many days the countdown should run (1 to 14).', 'error')
        return redirect(url_for('views.index'))
    if not start_countdown(conn, c, now, schedule.local_today(now, c) + timedelta(days=days)):
        return redirect(url_for('views.index'))
    return redirect(url_for('views.vote'))


def start_countdown(conn, c, now, count_on):
    """Start a countdown ending on count_on, post its announcement now, and
    flash the outcome. Returns False if there was nothing to start."""
    with db.transaction(conn):
        rnd = schedule.current_round(conn, c.club_id)
        if rnd is None:
            flash('There is no open round.', 'error')
            return False
        if rnd['countdown_at']:
            flash('A countdown is already running. ' + _count_note(conn, c), 'info')
            return False
        conn.execute('UPDATE rounds SET countdown_at = ?, countdown_by = ?, count_on = ?, '
                     'cycle = cycle + 1 WHERE id = ?',
                     (counting._now_iso(now), g.member['id'], count_on.isoformat(), rnd['id']))
    # Post the announcement now rather than at the next cron run. If cron is
    # running right now, it (or the run after it) posts it instead.
    with cron.lock(c) as held:
        if held:
            cron.handle_steps(conn, c, now)
    rnd = schedule.current_round(conn, c.club_id)
    if schedule.step_status(conn, rnd['id'], rnd['cycle'], 'countdown')[0] == 'sent':
        flash('The countdown has started and Discord has been told. ' + _count_note(conn, c), 'success')
    else:
        flash('The countdown has started. ' + _count_note(conn, c) + " The Discord announcement didn't go out yet; "
              'it is retried every 15 minutes.', 'info')
    return True


def _count_note(conn, c):
    t = schedule.round_t(schedule.current_round(conn, c.club_id))
    return f'We count the votes {schedule.fmt_due(t, c)}.'


@bp.route('/reading-assignment', methods=['POST'])
@member_required
def reading_assignment():
    """Save the assignment and post it to #planning. Saving text that was
    already posted doesn't post again; a failed post is retried on the next save.
    Ticking "last section" also starts a countdown that ends at that meeting."""
    conn = get_db()
    c = cfg()
    now = schedule.utcnow()
    meeting = schedule.first_open_after(schedule.local_today(now, c), c.meeting_anchor,
                                        schedule.skipped_dates(conn, c.club_id))
    _, book = counting.current_book(conn, c.club_id)
    if not can_edit_assignment(book):
        abort(403)
    text = (request.form.get('reading_assignment') or '').strip()[:1000]
    # Non-admins always lead the meeting they set the assignment for.
    facilitator_id = book['facilitator_id'] if g.is_admin else g.member['id']
    picked = request.form.get('facilitator_id', '')
    if g.is_admin and picked.isdigit() and conn.execute('SELECT 1 FROM members WHERE id = ? AND club_id = ?',
                                         (int(picked), c.club_id)).fetchone():
        facilitator_id = int(picked)
    leader = conn.execute('SELECT name FROM members WHERE id = ?', (facilitator_id,)).fetchone() \
        if facilitator_id else None
    leader_name = leader['name'] if leader else book['nominator_name']
    content = messages.truncate(messages.ASSIGNMENT.format(
        title=messages.escape_md(book['title']), meeting_date=schedule.fmt_date(meeting),
        facilitator=messages.escape_md(leader_name or 'TBD'), assignment=messages.escape_md(text)))
    previous = book['assignment_announced_text']
    announce = False
    with db.transaction(conn):
        conn.execute('UPDATE previous_books SET reading_assignment = ?, reading_assignment_set_at = ?, '
                     'facilitator_id = ? WHERE id = ?',
                     (text or None, schedule.utcnow().strftime('%Y-%m-%dT%H:%M:%SZ') if text else None,
                      facilitator_id, book['id']))
        if text and c.discord_planning_webhook_url:
            # Claim the post inside the transaction so a double click can't post twice.
            # The whole message is compared, so changing only the leader posts again.
            announce = bool(conn.execute(
                'UPDATE previous_books SET assignment_announced_text = ? '
                'WHERE id = ? AND assignment_announced_text IS NOT ?',
                (content, book['id'], content)).rowcount)
    if not text:
        flash('Reading assignment cleared.', 'success')
    elif not c.discord_planning_webhook_url:
        flash('Reading assignment saved, but not posted to Discord: '
              'DISCORD_PLANNING_WEBHOOK_URL is not set.', 'info')
    elif not announce:
        flash('Reading assignment saved. It was already posted in #planning.', 'success')
    else:
        try:
            webhook.send(c, content, webhook.allowed_mentions(),
                         url=c.discord_planning_webhook_url)
        except webhook.WebhookError as e:
            with db.transaction(conn):
                conn.execute('UPDATE previous_books SET assignment_announced_text = ? WHERE id = ?',
                             (previous, book['id']))
            flash(f'Reading assignment saved, but posting to #planning failed: {e}. '
                  'Press Save again to retry.', 'error')
        else:
            flash('Reading assignment saved and posted in #planning.', 'success')
    if text and request.form.get('last_section') == 'yes':
        start_countdown(conn, c, now, meeting)
    return redirect(url_for('views.index'))


# ------------------------------------------------------------------ nominations

@bp.route('/nominations')
def nominations_list():
    conn = get_db()
    noms = voting.active_nominations(conn, cfg().club_id)
    return render_template('nominations.html', noms=noms, can_edit=can_edit_nomination)


def _form_values(source):
    return {f: (source.get(f) or '') for f in nominations.FIELDS}


@bp.route('/nominate', methods=['GET'])
@member_required
def nominate():
    q = (request.args.get('q') or '').strip()
    show_form = bool(request.args.get('pick') or request.args.get('manual'))
    results = None
    if q and not show_form:
        results = openlibrary.search(q, cfg().user_agent)
    values = _form_values(request.args)
    if request.args.get('manual') and not values['title']:
        values['title'] = q
    return render_template('nominate.html', q=q, results=results, show_form=show_form,
                           values=values, errors={}, repeats=[], from_ol=bool(request.args.get('pick')),
                           action=url_for('views.nominate_post'), editing=None)


def _repeat_or_errors(conn, values, errors, exclude_id=None, template_kw=None,
                      check_repeats=True):
    """Returns a rendered response if the form must be shown again, else None."""
    if errors:
        return render_template('nominate.html', show_form=True, values=request.form, errors=errors,
                               repeats=[], **template_kw), 422
    if check_repeats and not request.form.get('confirm_repeat'):
        repeats = nominations.find_repeats(conn, cfg().club_id, values['title'], exclude_id)
        if repeats:
            return render_template('nominate.html', show_form=True, values=request.form,
                                   errors={}, repeats=repeats, **template_kw), 200
    return None


@bp.route('/nominate', methods=['POST'])
@member_required
def nominate_post():
    conn = get_db()
    values, errors = nominations.parse_form(request.form)
    kw = dict(q='', results=None, from_ol=False, action=url_for('views.nominate_post'), editing=None)
    resp = _repeat_or_errors(conn, values, errors, template_kw=kw)
    if resp is not None:
        return resp
    with db.transaction(conn):
        conn.execute(
            """INSERT INTO nominations (club_id, title, author, first_published_year, page_count,
               goodreads_url, goodreads_rating, goodreads_review_count, nominator_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (cfg().club_id, values['title'], values['author'], values['first_published_year'],
             values['page_count'], values['goodreads_url'], values['goodreads_rating'],
             values['goodreads_review_count'], g.member['id']))
    flash(f"Nominated “{values['title']}”. Consider pitching it in #nominations!", 'success')
    return redirect(url_for('views.nominations_list'))


def _get_nomination(conn, nid):
    n = conn.execute("SELECT * FROM nominations WHERE id = ? AND club_id = ? AND status = 'active'",
                     (nid, cfg().club_id)).fetchone()
    if n is None:
        abort(404)
    return n


@bp.route('/nominations/<int:nid>/edit', methods=['GET', 'POST'])
@member_required
def nomination_edit(nid):
    conn = get_db()
    n = _get_nomination(conn, nid)
    if not can_edit_nomination(n):
        abort(403)
    kw = dict(q='', results=None, from_ol=False, editing=n,
              action=url_for('views.nomination_edit', nid=nid))
    if request.method == 'GET':
        values = {f: ('' if n[f] is None else n[f]) for f in nominations.FIELDS}
        return render_template('nominate.html', show_form=True, values=values, errors={},
                               repeats=[], **kw)
    values, errors = nominations.parse_form(request.form)
    resp = _repeat_or_errors(conn, values, errors, exclude_id=nid, template_kw=kw,
                             check_repeats=values.get('title') != n['title'])
    if resp is not None:
        return resp
    with db.transaction(conn):
        conn.execute(
            """UPDATE nominations SET title = ?, author = ?, first_published_year = ?,
               page_count = ?, goodreads_url = ?, goodreads_rating = ?, goodreads_review_count = ?
               WHERE id = ? AND status = 'active'""",
            (values['title'], values['author'], values['first_published_year'],
             values['page_count'], values['goodreads_url'], values['goodreads_rating'],
             values['goodreads_review_count'], nid))
    flash('Nomination updated.', 'success')
    return redirect(url_for('views.nominations_list'))


@bp.route('/nominations/<int:nid>/withdraw', methods=['POST'])
@member_required
def nomination_withdraw(nid):
    conn = get_db()
    n = _get_nomination(conn, nid)
    if not can_edit_nomination(n):
        abort(403)
    status = 'withdrawn' if (g.member and n['nominator_id'] == g.member['id']) else 'removed'
    with db.transaction(conn):
        conn.execute("UPDATE nominations SET status = ?, removed_at = strftime('%Y-%m-%dT%H:%M:%SZ','now') "
                     "WHERE id = ? AND status = 'active'", (status, nid))
    flash(f"“{n['title']}” was {status}.", 'success')
    return redirect(url_for('views.nominations_list'))


@bp.route('/nominations/<int:nid>/goodreads', methods=['POST'])
@member_required
def nomination_goodreads(nid):
    """Set a nomination's Goodreads link. Used from the voting page with fetch()
    (JSON response); plain form posts get a redirect instead."""
    conn = get_db()
    n = _get_nomination(conn, nid)
    wants_json = request.headers.get('X-Requested-With') == 'fetch'
    if not can_edit_nomination(n):
        if wants_json:
            return jsonify(ok=False, error='Only the nominator or an admin can change this link.'), 403
        abort(403)
    url, err = nominations.check_url(request.form.get('goodreads_url'))
    if url is None and not err:
        err = 'Paste the Goodreads link first.'
    if err:
        if wants_json:
            return jsonify(ok=False, error=err), 422
        flash(err, 'error')
        return redirect(url_for('views.vote'))
    with db.transaction(conn):
        conn.execute("UPDATE nominations SET goodreads_url = ? WHERE id = ? AND status = 'active'",
                     (url, nid))
    if wants_json:
        return jsonify(ok=True, url=url)
    flash(f"Goodreads link saved for “{n['title']}”.", 'success')
    return redirect(url_for('views.vote'))


# ------------------------------------------------------------------ voting

def _flatten(groups):
    return [nid for g_ in groups for nid in g_]


def _vote_context(conn, target, override_order=None, error=None):
    c = cfg()
    state = club_state(conn)
    rnd = state['round']
    noms = voting.active_nominations(conn, c.club_id)
    nom_by_id = {n['id']: n for n in noms}
    active_ids = list(nom_by_id)
    ballots = voting.round_ballots(conn, rnd['id']) if rnd else []
    res = voting.standings(active_ids, [voting.load_ranking(b['ranking_json']) for b in ballots])

    my = None
    ranked, has_ties, copy_ids, new_ids = [], False, None, []
    if target is not None and rnd is not None:
        my = conn.execute('SELECT * FROM ballots WHERE round_id = ? AND member_id = ?',
                          (rnd['id'], target['id'])).fetchone()
        if my is not None:
            groups = voting.sanitize(voting.load_ranking(my['ranking_json']), active_ids)
            has_ties = any(len(g_) > 1 for g_ in groups)
            ranked = _flatten(groups)
        if override_order is not None:
            ranked = [i for i in override_order if i in nom_by_id]
        prev = conn.execute(
            """SELECT b.ranking_json FROM ballots b JOIN rounds r ON r.id = b.round_id
               WHERE r.club_id = ? AND r.number = ? AND b.member_id = ?""",
            (c.club_id, rnd['number'] - 1, target['id'])).fetchone()
        if prev is not None:
            copy_ids = _flatten(voting.sanitize(voting.load_ranking(prev['ranking_json']), active_ids))
        ever = set()
        for b in conn.execute('SELECT ranking_json FROM ballots WHERE member_id = ? AND round_id != ?',
                              (target['id'], rnd['id'])):
            ever.update(_flatten(voting.sanitize(voting.load_ranking(b['ranking_json']), active_ids)))
        if my is not None:
            ever.update(_flatten(voting.sanitize(voting.load_ranking(my['ranking_json']), active_ids)))
        new_ids = [i for i in active_ids if i not in ever]
    unranked = [i for i in active_ids if i not in ranked]

    public = []
    for b in ballots:
        groups = voting.sanitize(voting.load_ranking(b['ranking_json']), active_ids)
        public.append({'member_name': b['member_name'], 'updated_at': b['updated_at'],
                       'id': b['id'], 'member_id': b['member_id'],
                       'groups': [[nom_by_id[i] for i in g_] for g_ in groups]})
    noms_json = [{'id': n['id'], 'title': n['title'], 'author': n['author'] or '',
                  'nominator': n['nominator_name'] or '', 'goodreadsUrl': n['goodreads_url'],
                  'canEdit': can_edit_nomination(n)} for n in noms]
    return dict(s=state, noms=noms, noms_json=noms_json, nom_by_id=nom_by_id, res=res, my=my, target=target,
                ranked=ranked, unranked=unranked, has_ties=has_ties, copy_ids=copy_ids,
                new_ids=new_ids, public=public, error=error,
                editing_other=(target is not None and g.member is not None
                               and target['id'] != g.member['id']),
                can_vote=bool(rnd and target is not None))


def _vote_target(conn):
    member_id = request.values.get('member', type=int)
    if member_id and g.is_admin:
        t = conn.execute('SELECT * FROM members WHERE id = ? AND club_id = ?',
                         (member_id, cfg().club_id)).fetchone()
        if t is None:
            abort(404)
        return t
    return g.member


@bp.route('/vote')
def vote():
    conn = get_db()
    target = _vote_target(conn) if g.discord_id else None
    return render_template('vote.html', **_vote_context(conn, target))


@bp.route('/vote', methods=['POST'])
@member_required
def vote_post():
    conn = get_db()
    target = _vote_target(conn)
    raw = request.form.getlist('ranked')
    order = []
    for r in raw:
        try:
            order.append(int(r))
        except ValueError:
            pass
    try:
        with db.transaction(conn):
            rnd = schedule.current_round(conn, cfg().club_id)
            if rnd is None:
                raise voting.BallotError('There is no open round.')
            active = [n['id'] for n in voting.active_nominations(conn, cfg().club_id)]
            groups = voting.validate_ranking([[r] for r in raw], active)
            conn.execute(
                """INSERT INTO ballots (round_id, member_id, ranking_json) VALUES (?, ?, ?)
                   ON CONFLICT (round_id, member_id) DO UPDATE SET ranking_json = excluded.ranking_json,
                   updated_at = strftime('%Y-%m-%dT%H:%M:%SZ','now')""",
                (rnd['id'], target['id'], json.dumps(groups)))
    except voting.BallotError as e:
        ctx = _vote_context(conn, target, override_order=order, error=str(e))
        return render_template('vote.html', **ctx), 422
    flash('Your ballot is saved.' if target['id'] == g.member['id']
          else f"Saved {target['name']}'s ballot.", 'success')
    return redirect(url_for('views.vote', member=target['id'] if target['id'] != g.member['id'] else None))


@bp.route('/vote/delete', methods=['POST'])
@member_required
def vote_delete():
    conn = get_db()
    target = _vote_target(conn)
    with db.transaction(conn):
        rnd = schedule.current_round(conn, cfg().club_id)
        if rnd is None:
            flash('There is no open round.', 'error')
            return redirect(url_for('views.vote'))
        conn.execute('DELETE FROM ballots WHERE round_id = ? AND member_id = ?',
                     (rnd['id'], target['id']))
    flash('Ballot deleted.', 'success')
    return redirect(url_for('views.vote'))


# ------------------------------------------------------------------ history

@bp.route('/previous')
def previous_books():
    books = get_db().execute('SELECT * FROM previous_books WHERE club_id = ? ORDER BY number DESC',
                             (cfg().club_id,)).fetchall()
    return render_template('previous.html', books=books)


@bp.route('/rounds')
def rounds_list():
    rounds = get_db().execute(
        """SELECT r.*, n.title AS winner_title FROM rounds r
           LEFT JOIN nominations n ON n.id = r.winner_nomination_id
           WHERE r.club_id = ? AND r.status = 'counted' ORDER BY r.number DESC""",
        (cfg().club_id,)).fetchall()
    return render_template('rounds.html', rounds=rounds)


@bp.route('/rounds/<int:number>')
def round_detail(number):
    conn = get_db()
    rnd = conn.execute("SELECT * FROM rounds WHERE club_id = ? AND number = ? AND status = 'counted'",
                       (cfg().club_id, number)).fetchone()
    if rnd is None:
        abort(404)
    result = json.loads(rnd['result_json'] or '{}')
    titles = {n['id']: n['title'] for n in conn.execute(
        'SELECT id, title FROM nominations WHERE club_id = ?', (cfg().club_id,))}
    ballots = []
    for b in voting.round_ballots(conn, rnd['id']):
        groups = voting.load_ranking(b['ranking_json'])
        ballots.append({'member_name': b['member_name'],
                        'groups': [[titles.get(i, f'#{i}') for i in g_] for g_ in groups
                                   if isinstance(g_, list)]})
    return render_template('round.html', rnd=rnd, result=result, titles=titles, ballots=ballots)


# ------------------------------------------------------------------ members

@bp.route('/claim', methods=['GET', 'POST'])
def claim():
    if not g.discord_id:
        return redirect(url_for('auth.login'))
    if g.member is not None:
        return redirect(url_for('views.index'))
    from flask import session
    conn = get_db()
    if request.method == 'POST':
        choice = request.form.get('member')
        with db.transaction(conn):
            if choice == 'new':
                name = (request.form.get('name') or session.get('discord_name') or '').strip()[:80]
                if not name:
                    flash('Enter your name.', 'error')
                    return redirect(url_for('views.claim'))
                conn.execute('INSERT INTO members (club_id, name, discord_id, discord_username) '
                             'VALUES (?, ?, ?, ?)', (cfg().club_id, name, g.discord_id,
                                                     session.get('discord_username')))
            else:
                try:
                    mid = int(choice or '')
                except ValueError:
                    flash('Choose one of the options.', 'error')
                    return redirect(url_for('views.claim'))
                cur = conn.execute('UPDATE members SET discord_id = ?, discord_username = ? '
                                   'WHERE id = ? AND club_id = ? AND discord_id IS NULL',
                                   (g.discord_id, session.get('discord_username'), mid,
                                    cfg().club_id))
                if cur.rowcount != 1:
                    flash('That name was already claimed. Pick another, or ask an admin.', 'error')
                    return redirect(url_for('views.claim'))
        flash('Welcome! You are logged in.', 'success')
        return redirect(url_for('views.index'))
    placeholders = conn.execute('SELECT * FROM members WHERE club_id = ? AND discord_id IS NULL '
                                'ORDER BY name COLLATE NOCASE', (cfg().club_id,)).fetchall()
    return render_template('claim.html', placeholders=placeholders,
                           discord_name=session.get('discord_name', ''))


@bp.route('/profile', methods=['GET', 'POST'])
@member_required
def profile():
    conn = get_db()
    if request.method == 'POST':
        name = (request.form.get('name') or '').strip()
        if not name or len(name) > 80:
            return render_template('profile.html', error='Enter a name (up to 80 characters).',
                                   name=name), 422
        with db.transaction(conn):
            conn.execute('UPDATE members SET name = ? WHERE id = ?', (name, g.member['id']))
        flash('Name updated.', 'success')
        return redirect(url_for('views.profile'))
    return render_template('profile.html', error=None, name=g.member['name'])


@bp.route('/setup-check')
def setup_check():
    """Installation checks. Open to anyone until an admin has logged in and
    claimed a name (so it works before login is set up); admins only after."""
    from . import setup_check as sc
    c = cfg()
    conn = get_db()
    admin_claimed = any(r['discord_id'] in c.admin_discord_ids for r in conn.execute(
        'SELECT discord_id FROM members WHERE club_id = ? AND discord_id IS NOT NULL', (c.club_id,)))
    if admin_claimed and not g.is_admin:
        abort(404)
    checks = sc.run_checks(c, request_host=request.host)
    groups = []
    for ch in checks:
        if not groups or groups[-1][0] != ch.step:
            groups.append((ch.step, []))
        groups[-1][1].append(ch)
    n_fail = sum(ch.status == sc.FAIL for ch in checks)
    n_warn = sum(ch.status == sc.WARN for ch in checks)
    return render_template('setup_check.html', groups=groups, n_fail=n_fail, n_warn=n_warn,
                           admin_claimed=admin_claimed)


@bp.app_errorhandler(400)
@bp.app_errorhandler(403)
@bp.app_errorhandler(404)
@bp.app_errorhandler(502)
@bp.app_errorhandler(503)
def http_error(e):
    titles = {400: 'Bad request', 403: 'Not allowed', 404: 'Not found',
              502: 'Discord problem', 503: 'Not configured'}
    msg = e.description if e.code in (400, 502, 503) else {
        403: "You don't have permission to do that.",
        404: "That page doesn't exist (or that item was removed)."}[e.code]
    return render_template('error.html', title=titles[e.code], message=msg), e.code
