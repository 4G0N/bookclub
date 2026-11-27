import os
import subprocess
import sys
from dataclasses import replace
from datetime import timedelta

import pytest

from app import create_app, http, import_sheet, setup_check as sc
from tests.conftest import PREVIOUS_CSV, VOTES_CSV, utc

GOOD = dict(base_url='https://bookclub.example', secret_key='x' * 64,
            discord_client_id='123456789012345678', discord_client_secret='s' * 32,
            discord_guild_id='223456789012345678',
            discord_webhook_url='https://discord.com/api/webhooks/323456789012345678/tok-EN_1',
            admin_discord_ids=frozenset({'423456789012345678'}))


@pytest.fixture
def good(cfg, conn, monkeypatch, tmp_path):
    monkeypatch.setenv('DATABASE_PATH', cfg.database_path)
    env = tmp_path / '.env'
    env.write_text('SECRET_KEY=x\n')
    env.chmod(0o600)
    monkeypatch.setattr(sc, 'dotenv_path', lambda: str(env))
    import_sheet.run_import(conn, cfg, VOTES_CSV, PREVIOUS_CSV, out=lambda *a: None)
    return replace(cfg, **GOOD)


@pytest.fixture
def discord_ok(monkeypatch):
    calls = []

    def fake(method, url, **kw):
        calls.append((method, url, kw))
        if url.endswith('/oauth2/token'):
            assert kw['headers']['Authorization'].startswith('Basic ')
            return 200, {'access_token': 'x'}
        if '/webhooks/' in url:
            assert method == 'GET'  # never posts
            return 200, {'name': 'Book Club', 'guild_id': '223456789012345678'}
        raise AssertionError(url)
    monkeypatch.setattr(http, 'request_json', fake)
    return calls


def by_name(checks):
    return {c.name: c for c in checks}


def test_good_setup_has_no_problems(good, discord_ok):
    checks = sc.run_checks(good, request_host='bookclub.example', now=utc(2026, 9, 23, 12))
    fails = [(c.name, c.message) for c in checks if c.status == sc.FAIL]
    assert fails == []
    c = by_name(checks)
    assert c['Client ID and secret'].status == sc.OK
    assert c['Webhook'].status == sc.OK and '"Book Club"' in c['Webhook'].message
    assert 'Leading: The Way of Judo' in c['Current round'].message
    assert 'Friday, October 2' in c['Current round'].message
    assert c['Cron job'].status == sc.TODO and c['Admin login'].status == sc.TODO
    assert c['@everyone test'].status == sc.TODO
    # never leaks secrets
    text = ' '.join(ch.message for ch in checks)
    for secret in (GOOD['secret_key'], GOOD['discord_client_secret'], 'tok-EN_1'):
        assert secret not in text


@pytest.mark.parametrize('change, name, needle', [
    (dict(base_url='http://bookclub.example'), 'BASE_URL', 'https://'),
    (dict(base_url='https://bookclub.example/vote'), 'BASE_URL', 'nothing after the domain'),
    (dict(base_url='https://other.example'), 'BASE_URL', 'must match'),
    (dict(secret_key='replace-with-output'), 'SECRET_KEY', 'example value'),
    (dict(secret_key='short'), 'SECRET_KEY', 'at least 32'),
    (dict(discord_guild_id='12345'), 'DISCORD_GUILD_ID', '17–20 digit'),
    (dict(discord_guild_id=''), 'DISCORD_GUILD_ID', 'Copy Server ID'),
    (dict(admin_discord_ids=frozenset()), 'ADMIN_DISCORD_IDS', 'empty'),
    (dict(admin_discord_ids=frozenset({'223456789012345678'})), 'ADMIN_DISCORD_IDS', 'server ID'),
    (dict(admin_discord_ids=frozenset({'4234 5678'})), 'ADMIN_DISCORD_IDS', 'commas'),
    (dict(discord_webhook_url='https://discord.com/channels/1/2'), 'DISCORD_WEBHOOK_URL', 'webhooks/'),
    (dict(discord_client_secret=''), 'DISCORD_CLIENT_SECRET', 'empty'),
])
def test_config_mistakes_are_reported(good, discord_ok, change, name, needle):
    checks = by_name(sc.run_checks(replace(good, **change), request_host='bookclub.example'))
    assert checks[name].status == sc.FAIL
    assert needle in checks[name].message


def test_discord_rejections(good, monkeypatch):
    def fake(method, url, **kw):
        if url.endswith('/oauth2/token'):
            raise http.HTTPError(401, b'')
        raise http.HTTPError(404, b'')
    monkeypatch.setattr(http, 'request_json', fake)
    checks = by_name(sc.run_checks(good))
    assert checks['Client ID and secret'].status == sc.FAIL
    assert 'Reset Secret' in checks['Client ID and secret'].message
    assert checks['Webhook'].status == sc.FAIL and 'Copy the webhook URL' in checks['Webhook'].message


def test_webhook_from_other_server(good, monkeypatch):
    monkeypatch.setattr(http, 'request_json', lambda m, url, **kw: (200, {'name': 'X', 'guild_id': '1'})
                        if '/webhooks/' in url else (200, {}))
    assert by_name(sc.run_checks(good))['Webhook'].status == sc.FAIL


def test_discord_unreachable_is_a_warning(good, monkeypatch):
    def down(*a, **kw):
        raise TimeoutError()
    monkeypatch.setattr(http, 'request_json', down)
    checks = by_name(sc.run_checks(good))
    assert checks['Webhook'].status == sc.WARN


def test_missing_database_and_public_html(good, discord_ok, tmp_path, monkeypatch):
    missing = replace(good, database_path=str(tmp_path / 'nope' / 'x.db'))
    assert by_name(sc.run_checks(missing))['Database file'].status == sc.FAIL
    web = str(tmp_path / 'public_html' / 'x.db')
    monkeypatch.setenv('DATABASE_PATH', web)
    assert by_name(sc.run_checks(replace(good, database_path=web)))['DATABASE_PATH'].status == sc.FAIL


def test_env_file_checks(good, discord_ok, tmp_path, monkeypatch):
    env = tmp_path / '.env'
    env.chmod(0o644)
    c = by_name(sc.run_checks(good))['.env file']
    assert c.status == sc.WARN and '600' in c.message
    monkeypatch.setattr(sc, 'dotenv_path', lambda: str(tmp_path / 'missing'))
    monkeypatch.delenv('SECRET_KEY', raising=False)
    assert by_name(sc.run_checks(good))['.env file'].status == sc.FAIL


def test_not_imported(cfg, conn, discord_ok):
    checks = by_name(sc.run_checks(replace(cfg, **GOOD)))
    assert checks['Import'].status == sc.FAIL


def test_cron_heartbeat_and_staleness(good, conn, discord_ok):
    sc.record(conn, 'last_cron_run', utc(2026, 9, 23, 12))
    assert by_name(sc.run_checks(good, now=utc(2026, 9, 23, 12, 10)))['Cron job'].status == sc.OK
    stale = by_name(sc.run_checks(good, now=utc(2026, 9, 23, 12, 50)))['Cron job']
    assert stale.status == sc.FAIL and '50 minutes' in stale.message


def test_cron_log_errors_surface(good, discord_ok):
    log = os.path.join(os.path.dirname(good.database_path), 'cron.log')
    with open(log, 'w') as f:
        f.write('2026 INFO fine\n2026 ERROR app.cron: step vote_reminder failed: HTTP 404\n')
    c = by_name(sc.run_checks(good))['cron.log']
    assert c.status == sc.WARN and 'HTTP 404' in c.message


def test_cron_main_records_heartbeat(good, monkeypatch, hook):
    monkeypatch.setattr('app.config.Config.from_env', classmethod(lambda cls, **kw: good))
    from app import cron, db
    assert cron.main() == 0
    c = db.connect(good.database_path)
    assert c.execute("SELECT value FROM meta WHERE key = 'last_cron_run'").fetchone()


def test_page_access_rules(good, conn, discord_ok):
    app = create_app(good)
    client = app.test_client()
    r = client.get('/setup-check', base_url='https://bookclub.example')
    assert r.status_code == 200 and 'No problems found' in r.get_data(as_text=True)
    # once an admin has claimed a member, only admins may view it
    conn.execute("UPDATE members SET discord_id = '423456789012345678' WHERE name = 'Thomas'")
    assert client.get('/setup-check', base_url='https://bookclub.example').status_code == 404
    with client.session_transaction(base_url='https://bookclub.example') as s:
        s['discord_id'] = '423456789012345678'
    r = client.get('/setup-check', base_url='https://bookclub.example')
    assert r.status_code == 200 and 'Logged in and claimed: Thomas' in r.get_data(as_text=True)


def test_everyone_test_is_recorded(good, conn, discord_ok, hook):
    app = create_app(good)
    client = app.test_client()
    conn.execute("UPDATE members SET discord_id = '423456789012345678' WHERE name = 'Thomas'")
    with client.session_transaction() as s:
        s['discord_id'] = '423456789012345678'
        s['_csrf'] = 'tok'
    client.post('/admin/test-webhook', data={'csrf_token': 'tok', 'everyone': 'yes'})
    assert by_name(sc.run_checks(good))['@everyone test'].status == sc.OK


def test_startup_failure_page(tmp_path):
    """A malformed .env value produces a readable error page, not a crash."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    code = ("import passenger_wsgi as p\n"
            "out = []\n"
            "body = b''.join(p.application({}, lambda s, h: out.append(s)))\n"
            "print(out[0]); print(body.decode())")
    env = dict(os.environ, POST_TIME='10am', DATABASE_PATH=str(tmp_path / 'x.db'))
    r = subprocess.run([sys.executable, '-c', code], cwd=root, env=env, capture_output=True, text=True)
    assert r.stdout.startswith('500')
    assert "POST_TIME should be a 24-hour time such as 10:00, but it is &#x27;10am&#x27;" in r.stdout
