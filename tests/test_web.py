import json
import re

import pytest

from app import create_app, http, import_sheet
from tests.conftest import PREVIOUS_CSV, VOTES_CSV, add_member, add_nomination, add_round, utc


@pytest.fixture
def app(cfg, conn):
    return create_app(cfg)


@pytest.fixture
def client(app):
    return app.test_client()


def login(client, discord_id):
    with client.session_transaction() as s:
        s['discord_id'] = discord_id
        s['_csrf'] = 'tok'
        s['discord_name'] = 'Discord Person'


def post(client, url, data=None, **kw):
    data = dict(data or {})
    data.setdefault('csrf_token', 'tok')
    return client.post(url, data=data, **kw)


@pytest.fixture
def imported(conn, cfg):
    return import_sheet.run_import(conn, cfg, VOTES_CSV, PREVIOUS_CSV, out=lambda *a: None)


def test_public_pages_readable_without_login(client, imported, clock):
    for url in ['/', '/nominations', '/vote', '/previous', '/rounds']:
        r = client.get(url)
        assert r.status_code == 200, url
    page = client.get('/vote').get_data(as_text=True)
    assert 'The Way of Judo' in page and 'Quinn' in page  # standings and public ballots
    assert 'Leading: <strong>The Way of Judo</strong>' in page
    assert client.get('/admin/').status_code == 302
    assert client.get('/nominate').status_code == 302


def test_post_requires_csrf(client, conn, clock):
    add_member(conn, 'Ann', '501')
    login(client, '501')
    r = client.post('/nominate', data={'title': 'X'})
    assert r.status_code == 400
    r = client.post('/nominate', data={'title': 'X', 'csrf_token': 'wrong'})
    assert r.status_code == 400
    assert conn.execute('SELECT COUNT(*) FROM nominations').fetchone()[0] == 0


def test_session_cookie_flags(app):
    assert app.config['SESSION_COOKIE_SECURE'] is True
    assert app.config['SESSION_COOKIE_HTTPONLY'] is True
    assert app.config['SESSION_COOKIE_SAMESITE'] == 'Lax'


def test_claim_placeholder_keeps_ballot(client, conn, imported, clock):
    login(client, '777')
    assert client.get('/vote').headers['Location'].endswith('/claim')
    page = client.get('/claim').get_data(as_text=True)
    assert 'Quinn' in page and "I'm new" in page
    quinn = conn.execute("SELECT id FROM members WHERE name = 'Quinn'").fetchone()[0]
    r = post(client, '/claim', {'member': quinn})
    assert r.status_code == 302
    page = client.get('/vote').get_data(as_text=True)
    assert 'came from the old spreadsheet and has books ranked as ties' in page
    assert conn.execute("SELECT discord_id FROM members WHERE id = ?", (quinn,)).fetchone()[0] == '777'
    # someone else can't claim the same placeholder
    client2 = client.application.test_client()
    login(client2, '888')
    post(client2, '/claim', {'member': quinn})
    assert conn.execute("SELECT discord_id FROM members WHERE id = ?", (quinn,)).fetchone()[0] == '777'


def test_claim_new_member(client, conn, clock):
    login(client, '777')
    post(client, '/claim', {'member': 'new', 'name': 'Newbie'})
    assert conn.execute("SELECT name FROM members WHERE discord_id = '777'").fetchone()[0] == 'Newbie'


def test_vote_save_and_validation(client, conn, imported, clock):
    thomas = conn.execute("SELECT id FROM members WHERE name = 'Thomas'").fetchone()[0]
    conn.execute("UPDATE members SET discord_id = '501' WHERE id = ?", (thomas,))
    login(client, '501')
    c = imported['code_to_id']
    r = post(client, '/vote', {'ranked': [c['A'], c['B'], c['A']]})
    assert r.status_code == 422 and 'more than once' in r.get_data(as_text=True)
    r = post(client, '/vote', {'ranked': [c['A'], 99999]})
    assert r.status_code == 422 and 'not a current nomination' in r.get_data(as_text=True)
    r = post(client, '/vote', {})
    assert r.status_code == 422 and 'at least one' in r.get_data(as_text=True)
    assert conn.execute('SELECT COUNT(*) FROM ballots WHERE member_id = ?', (thomas,)).fetchone()[0] == 0
    r = post(client, '/vote', {'ranked': [c['M'], c['A']]})
    assert r.status_code == 302
    row = conn.execute('SELECT ranking_json FROM ballots WHERE member_id = ?', (thomas,)).fetchone()
    assert json.loads(row[0]) == [[c['M']], [c['A']]]


def test_voting_is_open_before_anyone_presses_done(client, conn, clock):
    ann = add_member(conn, 'Ann', '501')
    n = add_nomination(conn, 'Alpha', ann)
    add_round(conn, 1)
    login(client, '501')
    page = client.get('/vote').get_data(as_text=True)
    assert 'Voting is open' in page and 'Save ballot' in page
    assert post(client, '/vote', {'ranked': [n]}).status_code == 302
    assert conn.execute('SELECT COUNT(*) FROM ballots').fetchone()[0] == 1


def test_copy_last_ballot_data(client, conn, clock):
    ann = add_member(conn, 'Ann', '501')
    a = add_nomination(conn, 'Alpha', ann)
    b = add_nomination(conn, 'Beta', ann)
    won = add_nomination(conn, 'Won', ann)
    conn.execute("UPDATE nominations SET status = 'won' WHERE id = ?", (won,))
    r1 = add_round(conn, 1, status='counted')
    conn.execute('INSERT INTO ballots (round_id, member_id, ranking_json) VALUES (?, ?, ?)',
                 (r1, ann, json.dumps([[b], [won], [a]])))
    add_round(conn, 2)
    c = add_nomination(conn, 'Gamma', ann)
    login(client, '501')
    page = client.get('/vote').get_data(as_text=True)
    data = json.loads(re.search(r'id="ballot-data">(.*?)</script>', page, re.S).group(1))
    assert data['copy'] == [b, a]         # winner removed
    assert data['newIds'] == [c]          # never ranked -> "new" badge


def test_nomination_permissions(client, conn, clock):
    ann = add_member(conn, 'Ann', '501')
    add_member(conn, 'Ben', '502')
    n = add_nomination(conn, 'Alpha', ann)
    login(client, '502')
    assert client.get(f'/nominations/{n}/edit').status_code == 403
    assert post(client, f'/nominations/{n}/withdraw').status_code == 403
    assert post(client, f'/nominations/{n}/edit', {'title': 'Hacked'}).status_code == 403
    login(client, '501')
    assert post(client, f'/nominations/{n}/edit', {'title': 'Alpha 2'}).status_code == 302
    assert post(client, f'/nominations/{n}/withdraw').status_code == 302
    assert conn.execute('SELECT title, status FROM nominations').fetchone()[:] == ('Alpha 2', 'withdrawn')


def test_admin_can_edit_any_nomination_and_access_admin(client, conn, clock):
    ann = add_member(conn, 'Ann', '501')
    add_member(conn, 'Admin', '1000')
    add_round(conn, 1)
    n = add_nomination(conn, 'Alpha', ann)
    login(client, '501')
    assert client.get('/admin/').status_code == 403
    assert post(client, '/admin/count', {'confirm': 'yes'}).status_code == 403
    login(client, '1000')
    assert client.get('/admin/').status_code == 200
    assert post(client, f'/nominations/{n}/withdraw').status_code == 302
    assert conn.execute('SELECT status FROM nominations').fetchone()[0] == 'removed'


def test_user_text_is_escaped(client, conn, clock):
    ann = add_member(conn, '<b>Ann</b>', '501')
    add_nomination(conn, '<script>alert(1)</script>', ann, goodreads_url='https://x.example/"onmouseover="x')
    add_round(conn, 1)
    login(client, '501')
    for url in ['/nominations', '/vote']:
        page = client.get(url).get_data(as_text=True)
        assert '<script>alert(1)</script>' not in page
        assert '&lt;script&gt;' in page or '\\u003cscript\\u003e' in page
        assert '<b>Ann</b>' not in page


def test_goodreads_url_must_be_http(client, conn, clock):
    add_member(conn, 'Ann', '501')
    login(client, '501')
    r = post(client, '/nominate', {'title': 'Book', 'goodreads_url': 'javascript:alert(1)'})
    assert r.status_code == 422
    assert conn.execute('SELECT COUNT(*) FROM nominations').fetchone()[0] == 0


def test_repeat_warning_then_nominate_anyway(client, conn, imported, clock):
    colfer = conn.execute("SELECT id FROM members WHERE name = 'Alex Rivera'").fetchone()[0]
    conn.execute("UPDATE members SET discord_id = '501' WHERE id = ?", (colfer,))
    login(client, '501')
    r = post(client, '/nominate', {'title': 'Sapiens'})
    page = r.get_data(as_text=True)
    assert 'This looks like #7 <cite>Sapiens: A Brief History of Humankind</cite>' in page
    assert 'Nominate anyway' in page
    before = conn.execute('SELECT COUNT(*) FROM nominations').fetchone()[0]
    r = post(client, '/nominate', {'title': 'Sapiens', 'confirm_repeat': '1'})
    assert r.status_code == 302
    assert conn.execute('SELECT COUNT(*) FROM nominations').fetchone()[0] == before + 1
    # the example from the spec: current nomination M vs previous #38
    r = post(client, '/nominate', {'title': 'Interpreter of Maladies'})
    page = r.get_data(as_text=True)
    assert '#38 <cite>The Interpreter of Maladies</cite>' in page
    assert 'already nominated' in page


def test_open_library_prefill(client, conn, clock, monkeypatch):
    add_member(conn, 'Ann', '501')
    login(client, '501')
    calls = []

    def fake(method, url, **kw):
        calls.append((url, kw))
        return 200, {'docs': [{'key': '/works/OL1W', 'title': 'Dune', 'author_name': ['Frank Herbert'],
                               'first_publish_year': 1965, 'number_of_pages_median': 604,
                               'id_goodreads': ['234225', '999']}]}
    monkeypatch.setattr(http, 'request_json', fake)
    page = client.get('/nominate?q=dune').get_data(as_text=True)
    assert 'Frank Herbert' in page and 'median across editions' in page
    assert 'value="https://www.goodreads.com/book/show/234225"' in page
    url, kw = calls[0]
    assert 'fields=key%2Ctitle%2Cauthor_name%2Cfirst_publish_year%2Cnumber_of_pages_median%2Cid_goodreads' in url
    assert kw['timeout'] == 5 and 'BookClub' in kw['headers']['User-Agent']
    page = client.get('/nominate?pick=1&title=Dune&author=Frank+Herbert&page_count=604'
                      '&goodreads_url=https://www.goodreads.com/book/show/234225').get_data(as_text=True)
    assert 'value="Dune"' in page and 'Open this book on Goodreads' in page


def test_open_library_down_allows_manual_entry(client, conn, clock, monkeypatch):
    add_member(conn, 'Ann', '501')
    login(client, '501')

    def down(*a, **kw):
        raise TimeoutError('timed out')
    monkeypatch.setattr(http, 'request_json', down)
    page = client.get('/nominate?q=dune').get_data(as_text=True)
    assert "isn't responding" in page and 'manual=1' in page
    assert post(client, '/nominate', {'title': 'Dune'}).status_code == 302


def test_webhook_url_never_rendered(client, conn, clock):
    add_member(conn, 'Admin', '1000')
    add_round(conn, 1)
    login(client, '1000')
    page = client.get('/admin/').get_data(as_text=True)
    assert 'SECRETTOKEN' not in page and '/webhooks/123/****' in page


def test_countdown_button(client, conn, hook, clock):
    ann = add_member(conn, 'Ann', '501')
    add_round(conn, 1)
    clock.set(utc(2026, 9, 22, 12))
    page = client.get('/').get_data(as_text=True)
    assert 'Time to pick the next book?' in page and 'Log in with Discord</a> to start it' in page
    assert post(client, '/countdown', {'days': '7'}).status_code in (302, 400)  # logged out: refused
    assert conn.execute('SELECT countdown_at FROM rounds').fetchone()[0] is None
    login(client, '501')
    page = client.get('/').get_data(as_text=True)
    assert 'Start the countdown' in page
    assert '<option value="7" selected>7 days: Tuesday, September 29 at 10:00 AM EDT</option>' in page
    assert '<option value="1">' in page and '<option value="14">' in page and 'value="15"' not in page
    for bad in ('0', '15', 'x', ''):
        post(client, '/countdown', {'days': bad})
    assert conn.execute('SELECT countdown_at FROM rounds').fetchone()[0] is None
    r = post(client, '/countdown', {'days': '3'}, follow_redirects=True)
    assert 'Discord has been told' in r.get_data(as_text=True)
    rnd = conn.execute('SELECT * FROM rounds').fetchone()
    assert (rnd['countdown_at'], rnd['countdown_by'], rnd['count_on'], rnd['cycle']) == (
        '2026-09-22T12:00:00Z', ann, '2026-09-25', 1)
    assert len(hook.sent) == 1 and 'remember to nominate and vote!' in hook.sent[0]['content']
    page = client.get('/').get_data(as_text=True)
    assert 'Get your votes in!' in page and 'Ann started it' in page
    post(client, '/countdown', {'days': '7'})  # a second press changes nothing
    assert conn.execute('SELECT count_on, cycle FROM rounds').fetchone()[:] == ('2026-09-25', 1)
    assert len(hook.sent) == 1


def test_countdown_when_post_fails(client, conn, hook, clock):
    add_member(conn, 'Ann', '501')
    add_round(conn, 1)
    login(client, '501')
    hook.fail = True
    r = post(client, '/countdown', {'days': '7'}, follow_redirects=True)
    assert "didn&#39;t go out yet" in r.get_data(as_text=True)
    assert conn.execute('SELECT countdown_at FROM rounds').fetchone()[0] is not None


def test_admin_calendar_and_cancel_countdown(client, conn, hook, clock):
    add_member(conn, 'Admin', '1000')
    add_round(conn, 1)
    login(client, '1000')
    clock.set(utc(2026, 9, 18, 12))
    post(client, '/countdown', {'days': '14'})  # count on Fri Oct 2, a meeting date
    page = client.get('/admin/').get_data(as_text=True)
    assert 'T: vote count' in page and 'vote_reminder' in page
    post(client, '/admin/countdown/undo')
    assert conn.execute('SELECT countdown_at, count_on FROM rounds').fetchone()[:] == (None, None)
    post(client, '/admin/skip', {'date': '2026-10-16', 'action': 'skip'})
    assert conn.execute('SELECT date FROM skipped_dates').fetchone()[0] == '2026-10-16'
    post(client, '/admin/skip', {'date': '2026-10-09', 'action': 'skip'})  # off-grid: refused
    assert conn.execute('SELECT COUNT(*) FROM skipped_dates').fetchone()[0] == 1


def test_admin_count_now_requires_confirmation(client, conn, hook, clock):
    add_member(conn, 'Admin', '1000')
    add_nomination(conn, 'Alpha')
    add_round(conn, 1)
    login(client, '1000')
    post(client, '/admin/count')
    assert conn.execute("SELECT status FROM rounds").fetchone()[0] == 'open'
    post(client, '/admin/count', {'confirm': 'yes'})
    assert conn.execute("SELECT status FROM rounds WHERE number = 1").fetchone()[0] == 'counted'
    assert 'None of you voted' in hook.sent[0]['content']


def test_admin_test_webhook_everyone(client, conn, hook, clock):
    add_member(conn, 'Admin', '1000')
    login(client, '1000')
    post(client, '/admin/test-webhook', {'content': 'ping test', 'everyone': 'yes'})
    assert hook.sent == [{'content': '@everyone ping test',
                          'mentions': {'parse': ['everyone'], 'users': []}}]


def test_reading_assignment_permissions(client, conn, hook, clock):
    ann = add_member(conn, 'Ann', '501')
    add_member(conn, 'Ben', '502')
    add_nomination(conn, 'Alpha', ann)
    add_round(conn, 1)
    from app import counting
    from app.config import Config
    counting.perform_count(conn, client.application.extensions['bookclub'], utc(2026, 10, 2, 14))
    # Logged out: no form, and posting is rejected.
    assert "Who's leading that meeting?" not in client.get('/').get_data(as_text=True)
    assert post(client, '/reading-assignment', {'reading_assignment': 'x'}).status_code in (302, 400)
    assert conn.execute('SELECT reading_assignment FROM previous_books').fetchone()[0] is None
    # Any member can set it, and leads it themself.
    login(client, '502')
    post(client, '/reading-assignment', {'reading_assignment': 'Chapters 1-4'})
    page = client.get('/').get_data(as_text=True)
    assert 'Chapters 1-4' in page and 'Led by Ben.' in page


def _counted_book(client, conn):
    from app import counting
    ann = add_member(conn, 'Ann', '501')
    add_member(conn, 'Ben', '502')
    add_nomination(conn, 'Alpha', ann)
    add_round(conn, 1)
    counting.perform_count(conn, client.application.extensions['bookclub'], utc(2026, 10, 2, 14))


def test_saving_assignment_posts_to_planning(client, conn, hook, clock):
    _counted_book(client, conn)
    n = len(hook.sent)
    clock.set(utc(2026, 10, 2, 15))
    login(client, '501')
    post(client, '/reading-assignment', {'reading_assignment': 'Chapters 1-4 @here'})
    post(client, '/reading-assignment', {'reading_assignment': 'Chapters 1-4 @here'})   # unchanged
    assert len(hook.sent) == n + 1
    assert hook.urls[-1] == 'https://discord.com/api/webhooks/456/PLANTOKEN'
    assert hook.sent[-1]['mentions'] == {'parse': [], 'users': []}
    assert hook.sent[-1]['content'].startswith(
        'Reading for **Alpha**, for our meeting on Friday, October 16, led by Ann: Chapters 1-4 @')
    assert '@here' not in hook.sent[-1]['content'] and '@everyone' not in hook.sent[-1]['content']
    post(client, '/reading-assignment', {'reading_assignment': ''})                     # cleared
    assert len(hook.sent) == n + 1
    clock.set(utc(2026, 10, 16, 23))
    post(client, '/reading-assignment', {'reading_assignment': 'Chapters 5-7'})
    assert len(hook.sent) == n + 2
    assert 'meeting on Friday, October 30, led by Ann: Chapters 5-7' in hook.sent[-1]['content']


def test_last_section_starts_countdown_to_that_meeting(client, conn, hook, clock):
    _counted_book(client, conn)
    n = len(hook.sent)
    clock.set(utc(2026, 10, 16, 23))  # after the Oct 16 meeting: the assignment is for Oct 30
    login(client, '501')
    page = client.get('/').get_data(as_text=True)
    assert 'This is the last section' in page and 'Friday, October 30 at 10:00 AM EDT' in page
    post(client, '/reading-assignment', {'reading_assignment': 'Chapters 5-7'})  # box not ticked
    assert conn.execute("SELECT countdown_at FROM rounds WHERE status = 'open'").fetchone()[0] is None
    r = post(client, '/reading-assignment', {'reading_assignment': 'Chapter 8 to the end',
                                              'last_section': 'yes'}, follow_redirects=True)
    assert 'The countdown has started' in r.get_data(as_text=True)
    rnd = conn.execute("SELECT * FROM rounds WHERE status = 'open'").fetchone()
    assert rnd['count_on'] == '2026-10-30'
    assert hook.contents()[n:][-2].startswith('Reading for **Alpha**, for our meeting on Friday, October 30')
    assert 'The votes are counted Friday, October 30 at 10:00 AM EDT' in hook.contents()[-1]
    page = client.get('/').get_data(as_text=True)
    assert 'This is the last section' not in page and 'Get your votes in!' in page
    # ticking it again while a countdown runs changes nothing
    post(client, '/reading-assignment', {'reading_assignment': 'Chapter 8 to the end!', 'last_section': 'yes'})
    assert conn.execute("SELECT cycle FROM rounds WHERE status = 'open'").fetchone()[0] == rnd['cycle']


def test_assignment_post_retried_after_failure(client, conn, hook, clock):
    _counted_book(client, conn)
    n = len(hook.sent)
    login(client, '501')
    hook.fail = True
    post(client, '/reading-assignment', {'reading_assignment': 'Chapters 1-4'})
    page = client.get('/').get_data(as_text=True)
    assert 'Chapters 1-4' in page and 'Press Save again' in page
    hook.fail = False
    post(client, '/reading-assignment', {'reading_assignment': 'Chapters 1-4'})
    assert len(hook.sent) == n + 1


def test_assignment_saved_without_planning_webhook(client, conn, hook, clock):
    _counted_book(client, conn)
    n = len(hook.sent)
    client.application.extensions['bookclub'].discord_planning_webhook_url = ''
    login(client, '501')
    post(client, '/reading-assignment', {'reading_assignment': 'Chapters 1-4'})
    assert len(hook.sent) == n
    assert 'DISCORD_PLANNING_WEBHOOK_URL is not set' in client.get('/').get_data(as_text=True)


def test_admin_picks_any_facilitator(client, conn, hook, clock):
    _counted_book(client, conn)
    ben = conn.execute("SELECT id FROM members WHERE name = 'Ben'").fetchone()['id']
    add_member(conn, 'Admin', '1000')
    login(client, '1000')
    page = client.get('/').get_data(as_text=True)
    assert "Who's leading that meeting?" in page and '>Ann</option>' in page and '>Ben</option>' in page
    n = len(hook.sent)
    post(client, '/reading-assignment', {'reading_assignment': 'Chapters 1-4', 'facilitator_id': str(ben)})
    assert 'Led by Ben.' in client.get('/').get_data(as_text=True)
    assert 'led by Ben: Chapters 1-4' in hook.sent[-1]['content'] and len(hook.sent) == n + 1
    # Changing only the leader posts again, naming the new leader.
    ann = conn.execute("SELECT id FROM members WHERE name = 'Ann'").fetchone()['id']
    post(client, '/reading-assignment', {'reading_assignment': 'Chapters 1-4', 'facilitator_id': str(ann)})
    assert 'led by Ann: Chapters 1-4' in hook.sent[-1]['content'] and len(hook.sent) == n + 2
    post(client, '/reading-assignment', {'reading_assignment': 'Chapters 1-4', 'facilitator_id': str(ben)})
    # A bogus id leaves the facilitator unchanged.
    post(client, '/reading-assignment', {'reading_assignment': 'Chapters 1-5', 'facilitator_id': '9999'})
    pb = conn.execute('SELECT * FROM previous_books ORDER BY number DESC LIMIT 1').fetchone()
    assert (pb['reading_assignment'], pb['facilitator_id']) == ('Chapters 1-5', ben)
    assert pb['reading_assignment_set_at']


def test_member_can_only_pick_themself_as_facilitator(client, conn, hook, clock):
    _counted_book(client, conn)
    ann = conn.execute("SELECT id FROM members WHERE name = 'Ann'").fetchone()['id']
    ben = conn.execute("SELECT id FROM members WHERE name = 'Ben'").fetchone()['id']
    login(client, '501')
    page = client.get('/').get_data(as_text=True)
    assert '>Ann</option>' in page and '>Ben</option>' not in page
    # A forged form naming someone else is ignored: the saver leads.
    post(client, '/reading-assignment', {'reading_assignment': 'Chapters 1-4', 'facilitator_id': str(ben)})
    assert conn.execute('SELECT facilitator_id FROM previous_books').fetchone()[0] == ann
    login(client, '502')
    post(client, '/reading-assignment', {'reading_assignment': 'Chapters 5-6', 'facilitator_id': str(ann)})
    pb = conn.execute('SELECT * FROM previous_books').fetchone()
    assert (pb['reading_assignment'], pb['facilitator_id']) == ('Chapters 5-6', ben)


def test_init_schema_adds_announced_column(cfg, tmp_path):
    from app import db
    c = db.connect(str(tmp_path / 'old.db'))
    c.executescript(db.SCHEMA.replace('    assignment_announced_text TEXT,', ''))
    assert 'assignment_announced_text' not in {r['name'] for r in c.execute('PRAGMA table_info(previous_books)')}
    db.init_schema(c)
    db.init_schema(c)
    assert 'assignment_announced_text' in {r['name'] for r in c.execute('PRAGMA table_info(previous_books)')}
    c.close()


# ------------------------------------------------------------ OAuth

def test_oauth_rejects_non_guild_members(client, conn, monkeypatch):
    client.get('/login')
    with client.session_transaction() as s:
        state = s['oauth_state']

    def fake(method, url, **kw):
        if url.endswith('/oauth2/token'):
            assert kw['form']['client_secret'] == 'csecret'
            return 200, {'access_token': 'at'}
        if url.endswith('/users/@me'):
            return 200, {'id': '123', 'username': 'u'}
        raise http.HTTPError(404, b'')
    monkeypatch.setattr(http, 'request_json', fake)
    r = client.get(f'/auth/callback?code=c&state={state}')
    assert r.status_code == 403 and 'Only members of our Discord server' in r.get_data(as_text=True)
    with client.session_transaction() as s:
        assert 'discord_id' not in s


def test_oauth_success_goes_to_claim(client, conn, monkeypatch):
    r = client.get('/login')
    assert 'guilds.members.read' in r.headers['Location']
    assert 'redirect_uri=https%3A%2F%2Fbookclub.example%2Fauth%2Fcallback' in r.headers['Location']
    with client.session_transaction() as s:
        state = s['oauth_state']

    def fake(method, url, **kw):
        if url.endswith('/oauth2/token'):
            return 200, {'access_token': 'at'}
        if url.endswith('/users/@me'):
            return 200, {'id': '123', 'username': 'u', 'global_name': 'Global'}
        assert url.endswith('/users/@me/guilds/999/member')
        return 200, {'nick': 'Nick'}
    monkeypatch.setattr(http, 'request_json', fake)
    r = client.get(f'/auth/callback?code=c&state={state}')
    assert r.status_code == 302
    with client.session_transaction() as s:
        assert s['discord_id'] == '123' and s['discord_name'] == 'Nick'
    assert client.get('/').headers['Location'].endswith('/claim')


def test_oauth_state_mismatch(client):
    client.get('/login')
    assert client.get('/auth/callback?code=c&state=nope').status_code == 400


# ------------------------------------------------------------ Goodreads links on the voting page

def _ballot_data(page):
    return json.loads(re.search(r'id="ballot-data">(.*?)</script>', page, re.S).group(1))


def test_goodreads_links_shown_on_vote_page(client, conn, clock):
    ann = add_member(conn, 'Ann', '501')
    ben = add_member(conn, 'Ben', '502')
    a = add_nomination(conn, 'Alpha', ann, goodreads_url='https://www.goodreads.com/book/show/1')
    b = add_nomination(conn, 'Beta', ben)
    r = add_round(conn, 1)
    conn.execute('INSERT INTO ballots (round_id, member_id, ranking_json) VALUES (?, ?, ?)',
                 (r, ben, json.dumps([[a], [b]])))
    login(client, '501')
    page = client.get('/vote').get_data(as_text=True)
    noms = {n['id']: n for n in _ballot_data(page)['noms']}
    assert noms[a]['goodreadsUrl'] == 'https://www.goodreads.com/book/show/1' and noms[a]['canEdit']
    assert noms[b]['goodreadsUrl'] is None and not noms[b]['canEdit']  # Ben's book
    # standings and public ballots link the title, opening in a new tab
    assert page.count('<a href="https://www.goodreads.com/book/show/1" target="_blank" '
                      'rel="noopener noreferrer">Alpha<span class="visually-hidden"> on Goodreads '
                      '(opens in new tab)</span></a>') == 2


def test_nominator_can_add_goodreads_link(client, conn, clock):
    ann = add_member(conn, 'Ann', '501')
    n = add_nomination(conn, 'Alpha', ann)
    login(client, '501')
    r = post(client, f'/nominations/{n}/goodreads',
             {'goodreads_url': ' https://www.goodreads.com/book/show/9 '},
             headers={'X-Requested-With': 'fetch'})
    assert r.status_code == 200 and r.get_json() == {'ok': True, 'url': 'https://www.goodreads.com/book/show/9'}
    assert conn.execute('SELECT goodreads_url FROM nominations').fetchone()[0] == \
        'https://www.goodreads.com/book/show/9'


def test_goodreads_link_permissions_and_validation(client, conn, clock):
    ann = add_member(conn, 'Ann', '501')
    add_member(conn, 'Ben', '502')
    add_member(conn, 'Admin', '1000')
    n = add_nomination(conn, 'Alpha', ann)
    fetch = {'X-Requested-With': 'fetch'}
    login(client, '502')
    r = post(client, f'/nominations/{n}/goodreads', {'goodreads_url': 'https://x.example/'}, headers=fetch)
    assert r.status_code == 403 and 'nominator or an admin' in r.get_json()['error']
    login(client, '501')
    for bad in ['javascript:alert(1)', 'www.goodreads.com/book/show/1', '']:
        r = post(client, f'/nominations/{n}/goodreads', {'goodreads_url': bad}, headers=fetch)
        assert r.status_code == 422 and r.get_json()['ok'] is False
    assert conn.execute('SELECT goodreads_url FROM nominations').fetchone()[0] is None
    login(client, '1000')  # admins may set any nomination's link
    r = post(client, f'/nominations/{n}/goodreads', {'goodreads_url': 'https://www.goodreads.com/book/show/2'},
             headers=fetch)
    assert r.get_json()['ok'] is True
    # CSRF still required
    r = client.post(f'/nominations/{n}/goodreads', data={'goodreads_url': 'https://a.example/'}, headers=fetch)
    assert r.status_code == 400
    # plain (non-JS) form posts redirect with a message
    r = post(client, f'/nominations/{n}/goodreads', {'goodreads_url': 'https://www.goodreads.com/book/show/3'})
    assert r.status_code == 302
