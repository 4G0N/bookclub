"""Setup checks: is the installation configured correctly?

Shown at /setup-check, and runnable as:  python -m app.setup_check

Each check reports ok / fail / warn / todo (a later README step that isn't
done yet) / info, plus a message saying how to fix it. Checks never reveal
secret values and never post anything to Discord.
"""
import base64
import os
import re
import stat
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

from . import db, http, schedule, voting
from .config import PROJECT_ROOT, dotenv_path

OK, FAIL, WARN, TODO, INFO = 'ok', 'fail', 'warn', 'todo', 'info'
LABELS = {OK: 'OK', FAIL: 'Problem', WARN: 'Warning', TODO: 'Not done yet', INFO: 'Info'}
DISCORD_API = 'https://discord.com/api/v10'
SNOWFLAKE = re.compile(r'^\d{17,20}$')
WEBHOOK_RE = re.compile(r'^https://(?:ptb\.|canary\.)?discord(?:app)?\.com/api/(?:v\d+/)?webhooks/(\d+)/[\w-]+$')
CRON_STALE_AFTER = timedelta(minutes=35)


@dataclass
class Check:
    step: str
    name: str
    status: str
    message: str

    @property
    def label(self):
        return LABELS[self.status]


def _in_public_html(path):
    return '/public_html/' in os.path.abspath(path) + '/'


def run_checks(cfg, request_host=None, live=True, now=None):
    now = now or schedule.utcnow()
    out = []

    def add(step, name, status, message):
        out.append(Check(step, name, status, message))

    # ---------------------------------------------------------- the app itself
    s = 'Step 5: app setup'
    v = sys.version_info
    add(s, 'Python version', OK if v >= (3, 9) else FAIL,
        f'Python {v.major}.{v.minor}.{v.micro}.' + ('' if v >= (3, 9) else
        ' The app needs 3.9 or newer: choose a newer version in Setup Python App.'))
    if _in_public_html(PROJECT_ROOT):
        add(s, 'App folder location', FAIL,
            f'The app is in {PROJECT_ROOT}, inside public_html, where anyone could download '
            'its files (including .env). Move it to a folder in your home directory such as '
            '~/bookclub and point Setup Python App at the new folder.')
    else:
        add(s, 'App folder location', OK, f'{PROJECT_ROOT} (not web-accessible).')
    try:
        import tzdata  # noqa: F401
        add(s, 'Packages installed', OK, 'Flask and tzdata are installed.')
    except ImportError:
        add(s, 'Packages installed', WARN, 'tzdata is not installed. In Setup Python App, run '
            'Pip Install for requirements.txt (the app may still work using the system timezone data).')

    # ---------------------------------------------------------- .env
    s = 'Step 6: .env settings'
    env_file = dotenv_path()
    if os.path.exists(env_file):
        mode = stat.S_IMODE(os.stat(env_file).st_mode)
        if mode & 0o077:
            add(s, '.env file', WARN, f'{env_file} exists but other accounts could read it '
                f'(permissions {mode:o}). In File Manager, set its permissions to 600.')
        else:
            add(s, '.env file', OK, f'{env_file} exists with permissions {mode:o}.')
    else:
        add(s, '.env file', FAIL if not os.environ.get('SECRET_KEY') else INFO,
            f'No .env file at {env_file}. Create it there (next to passenger_wsgi.py), '
            'then click Restart in Setup Python App.')

    base = urlparse(cfg.base_url)
    if base.scheme != 'https':
        add(s, 'BASE_URL', FAIL, f'BASE_URL is {cfg.base_url!r}; it must start with https:// '
            '(e.g. https://bookclub.example.com). Logins need HTTPS.')
    elif base.path not in ('', '/'):
        add(s, 'BASE_URL', FAIL, f'BASE_URL is {cfg.base_url!r}; it should be just the address, '
            'with nothing after the domain.')
    elif request_host and base.netloc.lower() != request_host.lower():
        add(s, 'BASE_URL', FAIL, f'BASE_URL is {cfg.base_url!r}, but this page was opened at '
            f'{request_host}. They must match, or Discord logins will fail.')
    else:
        add(s, 'BASE_URL', OK, cfg.base_url)

    if cfg.secret_key in ('', 'dev-insecure-secret') or cfg.secret_key.startswith('replace-with'):
        add(s, 'SECRET_KEY', FAIL, 'SECRET_KEY is missing or still the example value. Put the '
            '64-character random string in .env.')
    elif len(cfg.secret_key) < 32:
        add(s, 'SECRET_KEY', FAIL, f'SECRET_KEY is only {len(cfg.secret_key)} characters; use '
            'at least 32 random characters.')
    else:
        add(s, 'SECRET_KEY', OK, f'Set ({len(cfg.secret_key)} characters).')

    def snowflake(name, value, where):
        if not value:
            add(s, name, FAIL, f'{name} is empty. {where}')
            return False
        if not SNOWFLAKE.match(value):
            add(s, name, FAIL, f'{name} should be a 17–20 digit number, but it has '
                f'{len(value)} characters{" including non-digits" if not value.isdigit() else ""}. '
                f'{where}')
            return False
        add(s, name, OK, 'Looks like a valid Discord ID.')
        return True

    client_ok = snowflake('DISCORD_CLIENT_ID', cfg.discord_client_id,
                          'Copy it from Discord Developer Portal → your app → OAuth2 (README step 1).')
    if not cfg.discord_client_secret:
        add(s, 'DISCORD_CLIENT_SECRET', FAIL, 'DISCORD_CLIENT_SECRET is empty (README step 1).')
    elif cfg.discord_client_secret == cfg.discord_client_id:
        add(s, 'DISCORD_CLIENT_SECRET', FAIL, 'DISCORD_CLIENT_SECRET is the same as the client ID. '
            'Use Reset Secret on the OAuth2 page and paste the secret.')
    else:
        add(s, 'DISCORD_CLIENT_SECRET', OK, f'Set ({len(cfg.discord_client_secret)} characters).')
    guild_ok = snowflake('DISCORD_GUILD_ID', cfg.discord_guild_id,
                         'Right-click the server icon → Copy Server ID (README step 3).')

    if not cfg.admin_discord_ids:
        add(s, 'ADMIN_DISCORD_IDS', FAIL, 'ADMIN_DISCORD_IDS is empty, so nobody can use the admin '
            'page. Add your Discord user ID (README step 3).')
    else:
        bad = [x for x in cfg.admin_discord_ids if not SNOWFLAKE.match(x)]
        mixed_up = [x for x in cfg.admin_discord_ids
                    if x in (cfg.discord_guild_id, cfg.discord_client_id)]
        if bad:
            add(s, 'ADMIN_DISCORD_IDS', FAIL, f'{len(bad)} of the IDs is not a 17–20 digit number. '
                'Separate IDs with commas only.')
        elif mixed_up:
            add(s, 'ADMIN_DISCORD_IDS', FAIL, 'One of the admin IDs is actually the server ID or the '
                'client ID. Use Copy User ID on the person instead.')
        else:
            n = len(cfg.admin_discord_ids)
            add(s, 'ADMIN_DISCORD_IDS', OK, f'{n} admin ID{"s" if n != 1 else ""}.')

    m = WEBHOOK_RE.match(cfg.discord_webhook_url or '')
    if not cfg.discord_webhook_url:
        add(s, 'DISCORD_WEBHOOK_URL', FAIL, 'DISCORD_WEBHOOK_URL is empty (README step 2).')
        webhook_ok = False
    elif not m:
        add(s, 'DISCORD_WEBHOOK_URL', FAIL, 'DISCORD_WEBHOOK_URL doesn\'t look like a webhook URL. '
            'It should start with https://discord.com/api/webhooks/ followed by a number, a slash '
            'and a long token. Use Copy Webhook URL again (README step 2).')
        webhook_ok = False
    else:
        add(s, 'DISCORD_WEBHOOK_URL', OK, 'Looks like a webhook URL.')
        webhook_ok = True

    if not cfg.discord_planning_webhook_url:
        add(s, 'DISCORD_PLANNING_WEBHOOK_URL', WARN, 'DISCORD_PLANNING_WEBHOOK_URL is empty, so reading '
            'assignments are saved but not posted in #planning (README step 2).')
    elif not WEBHOOK_RE.match(cfg.discord_planning_webhook_url):
        add(s, 'DISCORD_PLANNING_WEBHOOK_URL', FAIL, 'DISCORD_PLANNING_WEBHOOK_URL doesn\'t look like a '
            'webhook URL. Use Copy Webhook URL again (README step 2).')
    elif cfg.discord_planning_webhook_url == cfg.discord_webhook_url:
        add(s, 'DISCORD_PLANNING_WEBHOOK_URL', WARN, 'DISCORD_PLANNING_WEBHOOK_URL is the same as '
            'DISCORD_WEBHOOK_URL, so reading assignments will be posted in #announcements.')
    else:
        add(s, 'DISCORD_PLANNING_WEBHOOK_URL', OK, 'Looks like a webhook URL.')

    add(s, 'Schedule settings', OK if cfg.meeting_anchor.weekday() == 4 else WARN,
        f'Meetings every other {cfg.meeting_anchor:%A} from {cfg.meeting_anchor.isoformat()}, posts at '
        f'{cfg.post_time:%H:%M} {cfg.timezone.key}.'
        + ('' if cfg.meeting_anchor.weekday() == 4 else ' MEETING_ANCHOR is not a Friday; is that right?'))

    if not os.environ.get('DATABASE_PATH'):
        add(s, 'DATABASE_PATH', WARN, f'Not set, so the default {cfg.database_path} is used. Set it '
            'in .env to be sure the site and the cron job use the same file.')
    elif _in_public_html(cfg.database_path):
        add(s, 'DATABASE_PATH', FAIL, f'{cfg.database_path} is inside public_html, where anyone could '
            'download it. Use /home/<you>/bookclub-data/bookclub.db instead.')
    else:
        add(s, 'DATABASE_PATH', OK, cfg.database_path)

    # ---------------------------------------------------------- Discord (live)
    s = 'Steps 1–3: Discord'
    if not live:
        add(s, 'Discord connection', INFO, 'Skipped (offline mode).')
    else:
        if client_ok and cfg.discord_client_secret:
            basic = base64.b64encode(f'{cfg.discord_client_id}:{cfg.discord_client_secret}'.encode()).decode()
            try:
                http.request_json('POST', DISCORD_API + '/oauth2/token',
                                  form={'grant_type': 'client_credentials', 'scope': 'identify'},
                                  headers={'Authorization': f'Basic {basic}', 'User-Agent': cfg.user_agent})
                add(s, 'Client ID and secret', OK, 'Discord accepted the client ID and secret.')
            except http.HTTPError as e:
                if e.status in (400, 401):
                    add(s, 'Client ID and secret', FAIL, 'Discord rejected the client ID/secret pair '
                        f'(HTTP {e.status}). Check the client ID, click Reset Secret on the OAuth2 page, '
                        'paste the new secret into .env, and Restart.')
                else:
                    add(s, 'Client ID and secret', WARN, f'Discord returned HTTP {e.status}; try again '
                        'in a minute.')
            except OSError as e:
                add(s, 'Client ID and secret', WARN, f'Could not reach Discord ({type(e).__name__}).')
        add(s, 'OAuth redirect', INFO, f'Discord can\'t be asked about this, so check by hand: in the '
            f'Developer Portal → OAuth2 → Redirects, the list must contain exactly '
            f'{cfg.base_url}/auth/callback')
        if webhook_ok:
            try:
                _, hook = http.request_json('GET', cfg.discord_webhook_url,
                                            headers={'User-Agent': cfg.user_agent})
                hook = hook or {}
                if guild_ok and str(hook.get('guild_id')) != cfg.discord_guild_id:
                    add(s, 'Webhook', FAIL, f'The webhook "{hook.get("name")}" works but belongs to a '
                        'different server than DISCORD_GUILD_ID. Check both values.')
                else:
                    add(s, 'Webhook', OK, f'The webhook "{hook.get("name")}" exists and belongs to your '
                        'server. Make sure it posts in #announcements (Discord → Edit Channel → '
                        'Integrations → Webhooks lists it there).')
            except http.HTTPError as e:
                if e.status in (401, 404):
                    add(s, 'Webhook', FAIL, 'Discord says this webhook doesn\'t exist (it may have been '
                        'deleted, or the URL was copied incompletely). Copy the webhook URL again.')
                else:
                    add(s, 'Webhook', WARN, f'Discord returned HTTP {e.status}; try again in a minute.')
            except OSError as e:
                add(s, 'Webhook', WARN, f'Could not reach Discord ({type(e).__name__}).')

    # ---------------------------------------------------------- database / import
    s = 'Step 7: database and import'
    path = cfg.database_path
    if not os.path.exists(path):
        add(s, 'Database file', FAIL, f'No database at {path}. Upload bookclub.db there (or run the '
            'import), check DATABASE_PATH, then Restart.')
    else:
        folder = os.path.dirname(os.path.abspath(path))
        if not (os.access(path, os.W_OK) and os.access(folder, os.W_OK)):
            add(s, 'Database file', FAIL, f'{path} or its folder is not writable. In File Manager, give '
                'the file permissions 644 and the folder 755.')
        else:
            add(s, 'Database file', OK, f'{path} ({os.path.getsize(path) // 1024} KB).')
        try:
            conn = db.connect(path)
            try:
                _database_checks(conn, cfg, s, add, now)
            finally:
                conn.close()
        except Exception as e:  # a corrupt or wrong file
            add(s, 'Database contents', FAIL, f'Could not read the database ({type(e).__name__}: {e}). '
                'Re-upload bookclub.db.')

    return out


def _database_checks(conn, cfg, s, add, now):
    def meta(key):
        row = conn.execute('SELECT value FROM meta WHERE key = ?', (key,)).fetchone()
        return row[0] if row else None

    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if 'meta' not in tables or not meta('sheet_imported'):
        add(s, 'Import', FAIL, 'The database has no imported data. Upload the bookclub.db from the '
            'import (or run python -m app.import_sheet), then Restart.')
        return
    counts = {t: conn.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0]
              for t in ('previous_books', 'members', 'nominations', 'ballots')}
    add(s, 'Import', OK, f"Imported: {counts['previous_books']} previous books, {counts['members']} "
        f"members, {counts['nominations']} nominations, {counts['ballots']} ballots.")
    rnd = schedule.current_round(conn, cfg.club_id)
    if rnd is None:
        add(s, 'Current round', FAIL, 'There is no open round. See the README "Operations" section.')
        return
    t = schedule.round_t(rnd)
    res = voting.current_standings(conn, cfg.club_id, rnd['id'])
    leader = ''
    if res and res['ballot_count']:
        titles = {n['id']: n['title'] for n in voting.active_nominations(conn, cfg.club_id)}
        leader = ' Leading: ' + ', '.join(titles[i] for i in res['winner_ids']) + '.'
    add(s, 'Current round', OK, f"Round {rnd['number']}"
        + (f', count on {schedule.fmt_due(t, cfg)}.' if t else ', no count scheduled.') + leader)

    # ------------------------------------------------ later steps (from the DB)
    last = meta('last_cron_run')
    if not last:
        add('Step 8: cron job', 'Cron job', TODO, 'The cron job has never run. Add it in cPanel → Cron '
            'Jobs (README step 8), wait up to 15 minutes, and reload this page.')
    else:
        when = datetime.fromisoformat(last)
        age = now - when
        if age > CRON_STALE_AFTER:
            add('Step 8: cron job', 'Cron job', FAIL, f'The cron job last ran {_ago(age)} ago; it should '
                'run every 15 minutes. Check the command in cPanel → Cron Jobs and read cron.log.')
        else:
            add('Step 8: cron job', 'Cron job', OK, f'Last ran {_ago(age)} ago.')
    log_path = os.path.join(os.path.dirname(os.path.abspath(cfg.database_path)), 'cron.log')
    if os.path.exists(log_path):
        with open(log_path, encoding='utf-8', errors='replace') as f:
            tail = f.readlines()[-40:]
        bad = [ln.rstrip() for ln in tail if 'ERROR' in ln or 'Traceback' in ln or 'Error:' in ln]
        if bad:
            add('Step 8: cron job', 'cron.log', WARN, f'Recent errors in {log_path}: ' + ' | '.join(bad[-3:]))
        else:
            add('Step 8: cron job', 'cron.log', OK, f'No recent errors in {log_path}.')

    admins = [r['name'] for r in conn.execute('SELECT name, discord_id FROM members WHERE discord_id IS NOT NULL')
              if r['discord_id'] in cfg.admin_discord_ids]
    if admins:
        add('Step 9: login and ping test', 'Admin login', OK, f'Logged in and claimed: {", ".join(admins)}.')
    else:
        add('Step 9: login and ping test', 'Admin login', TODO, 'No admin has logged in yet. Click '
            '"Log in with Discord" and choose your name on "Which of these is you?".')
    if meta('last_everyone_test'):
        add('Step 9: login and ping test', '@everyone test', OK, 'An @everyone test message was sent on '
            f"{meta('last_everyone_test')[:16].replace('T', ' ')} UTC. Confirm in Discord that it "
            'actually pinged.')
    else:
        add('Step 9: login and ping test', '@everyone test', TODO, 'Not sent yet: Admin → Webhook, tick '
            '"Ping @everyone", send, and check that it pings.')


def _ago(delta):
    minutes = int(delta.total_seconds() // 60)
    if minutes < 60:
        return f'{minutes} minute{"s" if minutes != 1 else ""}'
    hours = minutes // 60
    if hours < 48:
        return f'{hours} hour{"s" if hours != 1 else ""}'
    return f'{hours // 24} days'


def record(conn, key, when=None):
    """Store a timestamp in meta (used for the cron heartbeat and the ping test)."""
    when = (when or datetime.now(timezone.utc)).isoformat()
    with db.transaction(conn):
        conn.execute('INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT (key) DO UPDATE '
                     'SET value = excluded.value', (key, when))


def main():
    from .config import Config
    cfg = Config.from_env()
    checks = run_checks(cfg)
    width = max(len(c.name) for c in checks)
    step = None
    for c in checks:
        if c.step != step:
            step = c.step
            print(f'\n{step}')
        print(f'  [{c.label:^12}] {c.name:<{width}}  {c.message}')
    failures = sum(c.status == FAIL for c in checks)
    print(f'\n{failures} problem{"s" if failures != 1 else ""} found.')
    return 1 if failures else 0


if __name__ == '__main__':
    sys.exit(main())
