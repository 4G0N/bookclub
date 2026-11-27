import json
import random

import pytest

from app import counting, cron
from tests.conftest import add_ballot, add_member, add_nomination, add_round, utc


DONE_AT = '2026-09-25T14:00:00Z'


@pytest.fixture
def club(conn):
    """66 previous books, three members, three nominations, round 1 open."""
    for i in range(1, 67):
        conn.execute('INSERT INTO previous_books (club_id, number, title) VALUES (1, ?, ?)', (i, f'Old {i}'))
    m = {name: add_member(conn, name, did) for name, did in
         [('Ann', '501'), ('Ben', '502'), ('Cat', None)]}
    n = {'A': add_nomination(conn, 'Alpha', m['Ann'], author='Al Author',
                             goodreads_url='https://www.goodreads.com/book/show/1'),
         'B': add_nomination(conn, 'Beta', m['Ben']),
         'C': add_nomination(conn, 'Gamma', m['Cat'])}
    r = add_round(conn, 1, countdown_at=DONE_AT, count_on='2026-10-02')
    for step in ('countdown', 'vote_reminder'):
        conn.execute("INSERT INTO step_log (club_id, round_id, cycle, step, t_date, status) "
                     "VALUES (1, ?, 1, ?, '2026-10-02', 'sent')", (r, step))
    return {'m': m, 'n': n, 'round': r}


NOW = utc(2026, 10, 2, 14)


def test_normal_winner_prune_and_numbering(conn, cfg, club, hook):
    add_ballot(conn, club['round'], club['m']['Ann'], [club['n']['A'], club['n']['B']])
    add_ballot(conn, club['round'], club['m']['Ben'], [club['n']['A']])
    counting.perform_count(conn, cfg, NOW)
    assert counting.flush_pending(conn, cfg) == 1
    old = conn.execute('SELECT * FROM rounds WHERE number = 1').fetchone()
    result = json.loads(old['result_json'])
    assert result['mode'] == 'normal' and result['winner_id'] == club['n']['A']
    assert result['pruned_ids'] == [club['n']['C']]
    assert old['status'] == 'counted' and old['countdown_at'] is None and old['count_countdown_at'] == DONE_AT
    assert 'Margins:' in old['margins_text'] and 'Outrankings:' in old['outrankings_text']
    statuses = dict(conn.execute('SELECT title, status FROM nominations').fetchall())
    assert statuses == {'Alpha': 'won', 'Beta': 'active', 'Gamma': 'pruned'}
    pb = conn.execute('SELECT * FROM previous_books ORDER BY number DESC LIMIT 1').fetchone()
    assert (pb['number'], pb['title'], pb['nominator_name']) == (67, 'Alpha', 'Ann')
    new = conn.execute("SELECT * FROM rounds WHERE status = 'open'").fetchone()
    assert new['number'] == 2 and new['countdown_at'] is None and new['count_on'] is None
    assert conn.execute('SELECT COUNT(*) FROM ballots WHERE round_id = ?', (new['id'],)).fetchone()[0] == 0
    msg = hook.sent[0]
    assert msg['content'].startswith('@everyone The winner is **Alpha** by Al Author '
                                     '([Goodreads](<https://www.goodreads.com/book/show/1>))! <@501> should')
    assert 'https://bookclub.example/rounds/1' in msg['content']
    assert '*Gamma* (Cat)' in msg['content']  # pruned, nominator without Discord ID
    assert msg['mentions'] == {'parse': ['everyone'], 'users': ['501']}


def test_tie_is_seeded_and_deterministic(conn, cfg, club, hook):
    a, b = club['n']['A'], club['n']['B']
    add_ballot(conn, club['round'], club['m']['Ann'], [a, b, club['n']['C']])
    add_ballot(conn, club['round'], club['m']['Ben'], [b, a, club['n']['C']])
    counting.perform_count(conn, cfg, NOW, seed=12345)
    counting.flush_pending(conn, cfg)
    result = json.loads(conn.execute('SELECT result_json FROM rounds WHERE number = 1').fetchone()[0])
    assert result['mode'] == 'tie' and result['tied_ids'] == sorted([a, b])
    assert result['seed'] == 12345
    assert result['winner_id'] == random.Random(12345).choice(sorted([a, b]))
    assert 'It was a tie between **Alpha** and **Beta**' in hook.sent[0]['content']
    assert 'seed `12345`' in hook.sent[0]['content']


def test_tie_seed_comes_from_secrets(conn, cfg, club, hook, monkeypatch):
    monkeypatch.setattr(counting.secrets, 'randbits', lambda k: 7 if k == 64 else 0)
    a, b = club['n']['A'], club['n']['B']
    add_ballot(conn, club['round'], club['m']['Ann'], [a, b])
    add_ballot(conn, club['round'], club['m']['Ben'], [b, a])
    counting.perform_count(conn, cfg, NOW)
    result = json.loads(conn.execute('SELECT result_json FROM rounds WHERE number = 1').fetchone()[0])
    assert result['seed'] == 7
    assert result['winner_id'] == random.Random(7).choice(sorted([a, b]))


def test_zero_ballots(conn, cfg, club, hook):
    counting.perform_count(conn, cfg, NOW, seed=99)
    counting.flush_pending(conn, cfg)
    result = json.loads(conn.execute('SELECT result_json FROM rounds WHERE number = 1').fetchone()[0])
    ids = sorted(club['n'].values())
    assert result['mode'] == 'zero_ballots'
    assert result['winner_id'] == random.Random(99).choice(ids)
    assert result['pruned_ids'] == []  # nobody voted: don't wipe out every nomination
    assert hook.sent[0]['content'].startswith("@everyone None of you voted! Shame on you! "
                                              "As punishment, here's your random book: ")
    assert conn.execute("SELECT COUNT(*) FROM nominations WHERE status = 'active'").fetchone()[0] == 2


def test_no_nominations(conn, cfg, hook):
    add_round(conn, 1)
    counting.perform_count(conn, cfg, NOW)
    counting.flush_pending(conn, cfg)
    assert "no nominations" in hook.sent[0]['content']
    assert conn.execute("SELECT number FROM rounds WHERE status = 'open'").fetchone()[0] == 2


def test_bad_stored_ballots_cannot_break_count(conn, cfg, club, hook):
    a = club['n']['A']
    conn.execute('INSERT INTO ballots (round_id, member_id, ranking_json) VALUES (?, ?, ?)',
                 (club['round'], club['m']['Ann'], 'not json'))
    conn.execute('INSERT INTO ballots (round_id, member_id, ranking_json) VALUES (?, ?, ?)',
                 (club['round'], club['m']['Ben'], json.dumps([[a], [a], [9999], 'x'])))
    counting.perform_count(conn, cfg, NOW)
    result = json.loads(conn.execute('SELECT result_json FROM rounds WHERE number = 1').fetchone()[0])
    assert result['winner_id'] == a and result['ballot_count'] == 1


def test_withdrawn_nomination_on_ballot_is_ignored(conn, cfg, club, hook):
    a, b = club['n']['A'], club['n']['B']
    add_ballot(conn, club['round'], club['m']['Ann'], [a, b])
    conn.execute("UPDATE nominations SET status = 'withdrawn' WHERE id = ?", (a,))
    counting.perform_count(conn, cfg, NOW)
    result = json.loads(conn.execute('SELECT result_json FROM rounds WHERE number = 1').fetchone()[0])
    assert result['winner_id'] == b


def test_count_announcement_retried_after_webhook_failure(conn, cfg, club, hook, clock):
    add_ballot(conn, club['round'], club['m']['Ann'], [club['n']['A']])
    hook.fail = True
    clock.set(NOW)
    cron.run(conn, cfg, NOW)
    assert conn.execute("SELECT status FROM rounds WHERE number = 1").fetchone()[0] == 'counted'
    row = conn.execute("SELECT * FROM step_log WHERE step = 'count'").fetchone()
    assert row['status'] == 'pending' and 'simulated' in row['error']
    hook.fail = False
    cron.run(conn, cfg, NOW)
    assert len(hook.sent) == 1 and 'Alpha' in hook.sent[0]['content']
    cron.run(conn, cfg, NOW)
    assert len(hook.sent) == 1
    assert conn.execute("SELECT COUNT(*) FROM rounds").fetchone()[0] == 2  # counted only once


def test_undo_last_count(conn, cfg, club, hook):
    add_ballot(conn, club['round'], club['m']['Ann'], [club['n']['A']])
    counting.perform_count(conn, cfg, NOW)
    assert counting.undo_last_count(conn, cfg) == 1
    rnd = conn.execute("SELECT * FROM rounds WHERE status = 'open'").fetchone()
    assert (rnd['number'], rnd['countdown_at'], rnd['count_on']) == (1, DONE_AT, '2026-10-02')
    assert conn.execute('SELECT COUNT(*) FROM rounds').fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM nominations WHERE status = 'active'").fetchone()[0] == 3
    assert conn.execute('SELECT MAX(number) FROM previous_books').fetchone()[0] == 66
    # the queued announcement was cancelled, and cron won't recount by itself
    counting.flush_pending(conn, cfg)
    assert hook.sent == []
    cron.run(conn, cfg, NOW)
    assert conn.execute("SELECT status FROM rounds WHERE number = 1").fetchone()[0] == 'open'
    # recount by hand
    counting.perform_count(conn, cfg, NOW)
    counting.flush_pending(conn, cfg)
    assert len(hook.sent) == 1
    assert conn.execute('SELECT MAX(number) FROM previous_books').fetchone()[0] == 67


def test_undo_refused_after_new_round_has_votes(conn, cfg, club, hook):
    add_ballot(conn, club['round'], club['m']['Ann'], [club['n']['A']])
    counting.perform_count(conn, cfg, NOW)
    new = conn.execute("SELECT id FROM rounds WHERE status = 'open'").fetchone()[0]
    add_ballot(conn, new, club['m']['Ann'], [club['n']['B']])
    with pytest.raises(counting.UndoError):
        counting.undo_last_count(conn, cfg)
