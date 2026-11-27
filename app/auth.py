"""Discord OAuth2 login, CSRF protection, and permission helpers."""
import functools
import hmac
import logging
import secrets
import urllib.parse

from flask import (Blueprint, abort, current_app, flash, g, redirect, render_template, request,
                   session, url_for)

from . import db, http

log = logging.getLogger(__name__)
bp = Blueprint('auth', __name__)

DISCORD_API = 'https://discord.com/api/v10'
AUTHORIZE_URL = 'https://discord.com/oauth2/authorize'
SCOPES = 'identify guilds.members.read'


def cfg():
    return current_app.extensions['bookclub']


def get_db():
    if 'db' not in g:
        g.db = db.connect(cfg().database_path)
    return g.db


def csrf_token():
    if '_csrf' not in session:
        session['_csrf'] = secrets.token_urlsafe(32)
    return session['_csrf']


def init_app(app):
    app.jinja_env.globals['csrf_token'] = csrf_token

    @app.before_request
    def check_csrf_and_load_user():
        if request.method == 'POST':
            sent = request.form.get('csrf_token', '')
            expected = session.get('_csrf', '')
            if not expected or not hmac.compare_digest(sent, expected):
                abort(400, description='Your session expired or the form was stale. '
                                       'Go back, reload the page and try again.')
        g.discord_id = session.get('discord_id')
        g.is_admin = bool(g.discord_id and g.discord_id in cfg().admin_discord_ids)
        g.member = None
        if g.discord_id:
            g.member = get_db().execute(
                'SELECT * FROM members WHERE club_id = ? AND discord_id = ?',
                (cfg().club_id, g.discord_id)).fetchone()
        # Logged in but not yet linked to a member: send them to "Which of these is you?"
        allowed = ('auth.', 'views.claim', 'static')
        if (g.discord_id and g.member is None and request.method == 'GET'
                and request.endpoint and not request.endpoint.startswith(allowed)):
            return redirect(url_for('views.claim'))

    @app.context_processor
    def inject():
        return {'current_member': g.get('member'), 'is_admin': g.get('is_admin', False),
                'logged_in': bool(g.get('discord_id')), 'club_name': cfg().club_name}


def member_required(view):
    @functools.wraps(view)
    def wrapped(*a, **kw):
        if not g.discord_id:
            flash('Log in with Discord first.', 'error')
            return redirect(url_for('auth.login', next=request.path))
        if g.member is None:
            return redirect(url_for('views.claim'))
        return view(*a, **kw)
    return wrapped


def admin_required(view):
    @functools.wraps(view)
    def wrapped(*a, **kw):
        if not g.discord_id:
            return redirect(url_for('auth.login', next=request.path))
        if not g.is_admin:
            abort(403)
        return view(*a, **kw)
    return wrapped


def _safe_next(target):
    if target and target.startswith('/') and not target.startswith('//'):
        return target
    return url_for('views.index')


@bp.route('/login')
def login():
    c = cfg()
    if not c.discord_client_id:
        abort(503, description='Discord login is not configured (DISCORD_CLIENT_ID).')
    state = secrets.token_urlsafe(24)
    session['oauth_state'] = state
    session['login_next'] = _safe_next(request.args.get('next'))
    params = {'response_type': 'code', 'client_id': c.discord_client_id, 'scope': SCOPES,
              'state': state, 'redirect_uri': c.base_url + '/auth/callback', 'prompt': 'none'}
    return redirect(AUTHORIZE_URL + '?' + urllib.parse.urlencode(params))


@bp.route('/auth/callback')
def callback():
    c = cfg()
    state = session.pop('oauth_state', None)
    if not state or not hmac.compare_digest(state, request.args.get('state', '')):
        abort(400, description='Login failed (state mismatch). Please try again.')
    if request.args.get('error') or not request.args.get('code'):
        flash('Discord login was cancelled.', 'error')
        return redirect(url_for('views.index'))
    try:
        _, token = http.request_json('POST', DISCORD_API + '/oauth2/token', form={
            'grant_type': 'authorization_code', 'code': request.args['code'],
            'redirect_uri': c.base_url + '/auth/callback',
            'client_id': c.discord_client_id, 'client_secret': c.discord_client_secret,
        }, headers={'User-Agent': c.user_agent})
        auth = {'Authorization': f"Bearer {token['access_token']}", 'User-Agent': c.user_agent}
        _, user = http.request_json('GET', DISCORD_API + '/users/@me', headers=auth)
        try:
            _, guild_member = http.request_json(
                'GET', f'{DISCORD_API}/users/@me/guilds/{c.discord_guild_id}/member', headers=auth)
        except http.HTTPError as e:
            if e.status in (403, 404):
                return render_template('error.html', title='Not a member', message=(
                    'Only members of our Discord server can log in. You can still browse '
                    'the site without logging in.')), 403
            raise
    except (http.HTTPError, OSError, KeyError, TypeError) as e:
        log.warning('Discord OAuth failed: %s', e)
        abort(502, description='Could not talk to Discord. Please try again in a minute.')
    next_url = _safe_next(session.get('login_next'))
    session.clear()
    session.permanent = True
    session['discord_id'] = str(user['id'])
    session['discord_name'] = ((guild_member or {}).get('nick') or user.get('global_name')
                               or user.get('username') or 'New member')
    conn = get_db()
    with db.transaction(conn):
        conn.execute('UPDATE members SET discord_username = ? WHERE club_id = ? AND discord_id = ?',
                     (user.get('username'), c.club_id, session['discord_id']))
    session['discord_username'] = user.get('username')
    return redirect(next_url)


@bp.route('/logout', methods=['POST'])
def logout():
    session.clear()
    flash('You are logged out.', 'info')
    return redirect(url_for('views.index'))
