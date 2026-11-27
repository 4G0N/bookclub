import json
import re

import pytest

from app import cron, db, import_sheet
from tests.conftest import (PREVIOUS_CSV, VOTES_CSV, add_ballot, add_member, add_nomination,
                            add_round, steps, utc)


@pytest.fixture
def imported(conn, cfg):
    return import_sheet.run_import(conn, cfg, VOTES_CSV, PREVIOUS_CSV, current_book='Now Reading',
                                   out=lambda *a: None)


def run(conn, cfg, clock, when):
    clock.set(when)
    cron.run(conn, cfg, when)


# ------------------------------------------------------------ the real cutover

def test_imported_round_only_posts_reminder_count_and_nudge(conn, cfg, imported, hook, clock):
    run(conn, cfg, clock, utc(2026, 9, 22, 12))
    run(conn, cfg, clock, utc(2026, 9, 29, 13, 59))  # 09:59 EDT
    assert hook.sent == []

    run(conn, cfg, clock, utc(2026, 9, 29, 14, 0))   # 10:00 EDT
    assert hook.contents() == ['Remember to vote! 5 ballots so far. https://bookclub.example']
    assert hook.sent[0]['mentions'] == {'parse': [], 'users': []}  # no history: no mentions

    run(conn, cfg, clock, utc(2026, 9, 29, 14, 15))
    run(conn, cfg, clock, utc(2026, 10, 1, 12))
    assert len(hook.sent) == 1  # idempotent

    run(conn, cfg, clock, utc(2026, 10, 2, 14, 0))
    assert len(hook.sent) == 2
    count = hook.sent[1]
    assert count['content'].startswith('@everyone The winner is **The Way of Judo** by John Stevens! '
                                       'Pat should let us know how much to read')
    assert count['mentions'] == {'parse': ['everyone'], 'users': []}
    assert 'removed' not in count['content']  # every nomination was on some ballot
    pb = conn.execute('SELECT * FROM previous_books ORDER BY number DESC LIMIT 1').fetchone()
    assert (pb['number'], pb['title']) == (67, 'The Way of Judo')

    run(conn, cfg, clock, utc(2026, 10, 2, 14, 15))
    assert len(hook.sent) == 2
    run(conn, cfg, clock, utc(2026, 10, 3, 14, 0))  # T+1: nudge
    assert hook.sent[2]['content'] == ('Pat, how much should we read of **The Way of Judo** for the '
                                       'first meeting? Enter it at https://bookclub.example.')
    run(conn, cfg, clock, utc(2026, 10, 3, 14, 15))
    run(conn, cfg, clock, utc(2026, 10, 20, 14, 15))
    assert len(hook.sent) == 3


def test_nudge_skipped_when_assignment_entered(conn, cfg, imported, hook, clock):
    run(conn, cfg, clock, utc(2026, 10, 2, 14, 0))
    conn.execute("UPDATE previous_books SET reading_assignment = 'Ch. 1-3' WHERE number = 67")
    run(conn, cfg, clock, utc(2026, 10, 3, 14, 0))
    assert not any('how much should we read' in c for c in hook.contents()[1:])
    assert ('nudge', 'skipped', 'assignment already entered') in steps(conn)


def test_failed_webhook_is_retried_and_not_marked_sent(conn, cfg, imported, hook, clock):
    hook.fail = True
    run(conn, cfg, clock, utc(2026, 9, 29, 14, 0))
    assert ('vote_reminder', 'failed', None) in steps(conn)
    hook.fail = False
    run(conn, cfg, clock, utc(2026, 9, 29, 14, 15))
    assert hook.contents() == ['Remember to vote! 5 ballots so far. https://bookclub.example']
    run(conn, cfg, clock, utc(2026, 9, 29, 14, 30))
    assert len(hook.sent) == 1


# ------------------------------------------------------------ fresh club

@pytest.fixture
def fresh(conn):
    with db.transaction(conn):
        conn.execute("UPDATE clubs SET current_book_title = 'Now Reading'")
    ann = add_member(conn, 'Ann', '501')
    add_nomination(conn, 'Alpha', ann)
    return add_round(conn, 1)


# Fri Sep 18, 7 PM EDT, with a 14-day countdown: the count is Fri Oct 2.
PRESS = utc(2026, 9, 18, 23, 0)


def press(conn, round_id, when=PRESS, count_on='2026-10-02'):
    with db.transaction(conn):
        conn.execute('UPDATE rounds SET countdown_at = ?, count_on = ?, cycle = cycle + 1 WHERE id = ?',
                     (when.strftime('%Y-%m-%dT%H:%M:%SZ'), count_on, round_id))


def undo(conn, round_id):
    with db.transaction(conn):
        conn.execute('UPDATE rounds SET countdown_at = NULL, count_on = NULL WHERE id = ?', (round_id,))


DONE_MSG = ("@everyone The countdown has started: remember to nominate and vote! "
            "https://bookclub.example The votes are counted Friday, October 2 at 10:00 AM EDT.")


def test_nothing_happens_until_pressed(conn, cfg, fresh, hook, clock):
    for day in (11, 18, 25, 29):
        run(conn, cfg, clock, utc(2026, 9, day, 14, 0))
    run(conn, cfg, clock, utc(2026, 10, 2, 14, 0))
    assert hook.sent == [] and steps(conn) == []


def test_normal_sequence(conn, cfg, fresh, hook, clock):
    press(conn, fresh)
    run(conn, cfg, clock, PRESS)
    assert hook.contents()[0].startswith(DONE_MSG)
    assert hook.sent[0]['mentions']['parse'] == ['everyone']
    run(conn, cfg, clock, utc(2026, 9, 29, 13, 59))
    assert len(hook.sent) == 1
    run(conn, cfg, clock, utc(2026, 9, 29, 14, 0))
    assert hook.contents()[1] == 'Remember to vote! 0 ballots so far. https://bookclub.example'
    run(conn, cfg, clock, utc(2026, 10, 2, 14, 0))
    assert len(hook.sent) == 3 and hook.contents()[2].startswith('@everyone None of you voted!')
    assert [s for s in steps(conn) if s[1] != 'sent'] == []


def test_short_countdown_has_no_reminder(conn, cfg, fresh, hook, clock):
    press(conn, fresh, utc(2026, 9, 29, 16, 0))  # Tue, 3 days: count Fri
    run(conn, cfg, clock, utc(2026, 9, 29, 16, 0))
    run(conn, cfg, clock, utc(2026, 10, 1, 14, 0))
    run(conn, cfg, clock, utc(2026, 10, 2, 14, 0))
    assert len(hook.sent) == 2
    assert hook.contents()[0].startswith(DONE_MSG)
    assert [s for s, _, _ in steps(conn)] == ['countdown', 'count']


def test_skipping_a_meeting_does_not_move_the_count(conn, cfg, fresh, hook, clock):
    press(conn, fresh)
    run(conn, cfg, clock, PRESS)
    conn.execute("INSERT INTO skipped_dates (club_id, date) VALUES (1, '2026-10-02')")
    run(conn, cfg, clock, utc(2026, 9, 19, 12))
    assert len(hook.sent) == 1
    run(conn, cfg, clock, utc(2026, 10, 2, 14, 0))
    assert hook.contents()[-1].startswith('@everyone None of you voted!')


def test_catch_up_when_announcement_failed_until_reminder(conn, cfg, fresh, hook, clock):
    press(conn, fresh)
    hook.fail = True
    run(conn, cfg, clock, PRESS)
    hook.fail = False
    run(conn, cfg, clock, utc(2026, 9, 30, 12, 0))
    assert len(hook.sent) == 1
    msg = hook.sent[0]
    assert msg['content'].startswith(DONE_MSG + ' 0 ballots so far.')
    assert msg['mentions']['parse'] == ['everyone']
    assert ('countdown', 'skipped', 'catch-up') in steps(conn)


def test_undo_after_post_sends_cancel_and_repress_restarts(conn, cfg, fresh, hook, clock):
    press(conn, fresh)
    run(conn, cfg, clock, PRESS)
    undo(conn, fresh)
    run(conn, cfg, clock, utc(2026, 9, 19, 12, 0))
    assert hook.contents()[-1] == ("Never mind, the countdown is cancelled; the votes won't be counted yet.")
    run(conn, cfg, clock, utc(2026, 9, 19, 12, 15))
    assert len(hook.sent) == 2
    press(conn, fresh, utc(2026, 9, 19, 12, 30))  # pressed again: the sequence runs again
    run(conn, cfg, clock, utc(2026, 9, 19, 12, 30))
    assert hook.contents()[-1].startswith(DONE_MSG)
    assert len(hook.sent) == 3


def test_undo_before_any_post_is_silent(conn, cfg, fresh, hook, clock):
    press(conn, fresh)
    undo(conn, fresh)
    run(conn, cfg, clock, utc(2026, 9, 19, 12, 0))
    assert hook.sent == []


def test_cancel_retried_after_failure(conn, cfg, fresh, hook, clock):
    press(conn, fresh)
    run(conn, cfg, clock, PRESS)
    undo(conn, fresh)
    hook.fail = True
    run(conn, cfg, clock, utc(2026, 9, 19, 12, 0))
    hook.fail = False
    run(conn, cfg, clock, utc(2026, 9, 19, 12, 15))
    run(conn, cfg, clock, utc(2026, 9, 19, 12, 30))
    assert [c for c in hook.contents() if c.startswith('Never mind')] == [
        "Never mind, the countdown is cancelled; the votes won't be counted yet."]


def test_migration_drops_penultimate_schedule_quietly(cfg, hook, clock):
    """An old database with a penultimate schedule in progress: after the
    upgrade nothing is scheduled and no "never mind" is posted."""
    import sqlite3
    old = sqlite3.connect(cfg.database_path)
    schema = db.SCHEMA
    for col in ('countdown_at TEXT,', 'countdown_by INTEGER REFERENCES members(id),',
                'count_on TEXT,', 'count_countdown_at TEXT,'):
        schema = re.sub(r'\n    ' + re.escape(col) + '.*', '', schema)
    old.executescript(schema)
    old.execute("INSERT INTO clubs (id, name) VALUES (1, 'Club')")
    old.execute("INSERT INTO rounds (club_id, number, penultimate_raw, voting_open, cycle) "
                "VALUES (1, 1, '2026-09-18', 1, 1)")
    old.execute("INSERT INTO step_log (club_id, round_id, cycle, step, status) "
                "VALUES (1, 1, 1, 'voting_open', 'sent')")
    old.commit()
    old.close()
    conn = db.connect(cfg.database_path)
    db.init_schema(conn)
    rnd = conn.execute('SELECT * FROM rounds').fetchone()
    assert rnd['penultimate_raw'] is None and rnd['countdown_at'] is None
    run(conn, cfg, clock, utc(2026, 10, 2, 14, 0))
    assert hook.sent == []
    assert ('cancel', 'skipped', 'replaced by the countdown button') in steps(conn)


def test_vote_reminder_mentions_active_non_voters(conn, cfg, hook, clock):
    ids = {n: add_member(conn, n, d) for n, d in
           [('Ann', '501'), ('Ben', '502'), ('Cat', None), ('Dan', '504'), ('Eve', '505')]}
    nom = add_nomination(conn, 'Alpha', ids['Ann'])
    r1 = add_round(conn, 1, status='counted')
    r2 = add_round(conn, 2, status='counted')
    r3 = add_round(conn, 3, countdown_at='2026-09-25T14:00:00Z', count_on='2026-10-02')
    add_ballot(conn, r1, ids['Ben'], [nom])   # voted two rounds ago
    add_ballot(conn, r2, ids['Cat'], [nom])   # no Discord ID
    add_ballot(conn, r2, ids['Dan'], [nom])   # voted last round
    add_ballot(conn, r2, ids['Ann'], [nom])
    add_ballot(conn, r3, ids['Ann'], [nom])   # already voted this round
    conn.execute("INSERT INTO step_log (club_id, round_id, cycle, step, t_date, status) "
                 "VALUES (1, ?, 1, 'countdown', '2026-10-02', 'sent')", (r3,))
    run(conn, cfg, clock, utc(2026, 9, 29, 14, 0))
    assert hook.contents() == ['Remember to vote! 1 ballot so far. https://bookclub.example <@502> <@504>']
    assert hook.sent[0]['mentions'] == {'parse': [], 'users': ['502', '504']}


def test_no_mentions_with_four_or_more_ballots(conn, cfg, hook, clock):
    ids = [add_member(conn, f'M{i}', str(600 + i)) for i in range(6)]
    nom = add_nomination(conn, 'Alpha', ids[0])
    r1 = add_round(conn, 1, status='counted')
    r2 = add_round(conn, 2, countdown_at='2026-09-25T14:00:00Z', count_on='2026-10-02')
    for m in ids:
        add_ballot(conn, r1, m, [nom])
    for m in ids[:4]:
        add_ballot(conn, r2, m, [nom])
    conn.execute("INSERT INTO step_log (club_id, round_id, cycle, step, t_date, status) "
                 "VALUES (1, ?, 1, 'countdown', '2026-10-02', 'sent')", (r2,))
    run(conn, cfg, clock, utc(2026, 9, 29, 14, 0))
    assert hook.sent[0]['mentions'] == {'parse': [], 'users': []}
    assert hook.contents()[0] == 'Remember to vote! 4 ballots so far. https://bookclub.example'


def test_two_consecutive_runs_post_nothing_new_across_whole_cycle(conn, cfg, fresh, hook, clock):
    press(conn, fresh)
    for day, hour in [(18, 23), (25, 14), (29, 14), (30, 0)]:
        run(conn, cfg, clock, utc(2026, 9, day, hour))
        n = len(hook.sent)
        run(conn, cfg, clock, utc(2026, 9, day, hour, 1))
        assert len(hook.sent) == n
    run(conn, cfg, clock, utc(2026, 10, 2, 14))
    n = len(hook.sent)
    run(conn, cfg, clock, utc(2026, 10, 2, 14, 15))
    assert len(hook.sent) == n == 3
    assert json.loads(conn.execute("SELECT result_json FROM rounds WHERE number = 1").fetchone()[0])['mode'] == 'zero_ballots'


def test_webhook_url_is_redacted():
    from app.webhook import redact
    assert redact('https://discord.com/api/webhooks/123456/abcDEF_ghi-jkl') == \
        'https://discord.com/api/webhooks/123456/****'


# ------------------------------------------------------------ day-before meeting reminder

PLAN = 'https://discord.com/api/webhooks/456/PLANTOKEN'


@pytest.fixture
def reading(conn, cfg, hook, clock):
    """Book 'Alpha' counted on Fri Oct 2; Ann (501) nominated it, Ben (502) is a member."""
    from app import counting
    ann = add_member(conn, 'Ann', '501')
    ben = add_member(conn, 'Ben', '502')
    add_nomination(conn, 'Alpha', ann)
    add_round(conn, 1)
    counting.perform_count(conn, cfg, utc(2026, 10, 2, 14))
    counting.flush_pending(conn, cfg)
    hook.sent.clear()
    hook.urls.clear()
    return {'ann': ann, 'ben': ben}


def save_assignment(conn, text, when, facilitator_id=None):
    with db.transaction(conn):
        conn.execute("UPDATE previous_books SET reading_assignment = ?, reading_assignment_set_at = ?, "
                     "facilitator_id = ? WHERE number = (SELECT MAX(number) FROM previous_books)",
                     (text, when.strftime('%Y-%m-%dT%H:%M:%SZ'), facilitator_id))


def test_meeting_reminder_day_before(conn, cfg, reading, hook, clock):
    save_assignment(conn, 'Chapters 1-4', utc(2026, 10, 2, 20), reading['ben'])
    run(conn, cfg, clock, utc(2026, 10, 15, 13, 59))   # Thu 09:59 EDT
    assert hook.sent == []
    run(conn, cfg, clock, utc(2026, 10, 15, 14, 0))
    run(conn, cfg, clock, utc(2026, 10, 15, 14, 15))
    run(conn, cfg, clock, utc(2026, 10, 16, 14, 0))    # meeting day: nothing
    assert hook.sent == [{'content': 'Meeting tomorrow to cover Chapters 1-4 led by <@502>',
                          'mentions': {'parse': [], 'users': ['502']}}]
    assert hook.urls == [PLAN]


def test_meeting_reminder_flags_missing_assignment(conn, cfg, reading, hook, clock):
    save_assignment(conn, 'Chapters 1-4', utc(2026, 10, 2, 20), reading['ben'])
    run(conn, cfg, clock, utc(2026, 10, 15, 14, 0))
    # Nothing new saved after the Oct 16 meeting: the Oct 29 reminder flags it.
    run(conn, cfg, clock, utc(2026, 10, 29, 14, 0))
    assert hook.contents()[-1] == ('Meeting tomorrow led by <@502>. No reading assignment has been '
                                   'entered yet: https://bookclub.example')
    # Saved on the meeting day itself counts for the next meeting.
    save_assignment(conn, 'Chapters 5-7', utc(2026, 10, 30, 23), None)
    run(conn, cfg, clock, utc(2026, 11, 12, 15, 0))     # EST now
    assert hook.contents()[-1] == 'Meeting tomorrow to cover Chapters 5-7 led by <@501>'


def test_meeting_reminder_retries_and_respects_skips(conn, cfg, reading, hook, clock):
    save_assignment(conn, 'Chapters 1-4 @everyone', utc(2026, 10, 2, 20))
    with db.transaction(conn):
        conn.execute("INSERT INTO skipped_dates (club_id, date) VALUES (1, '2026-10-16')")
    run(conn, cfg, clock, utc(2026, 10, 15, 14, 0))
    assert hook.sent == []
    hook.fail = True
    run(conn, cfg, clock, utc(2026, 10, 29, 14, 0))
    hook.fail = False
    run(conn, cfg, clock, utc(2026, 10, 29, 14, 15))
    run(conn, cfg, clock, utc(2026, 10, 29, 14, 30))
    assert len(hook.sent) == 1
    assert '@everyone' not in hook.contents()[0] and 'Chapters 1-4 @' in hook.contents()[0]
    assert hook.sent[0]['mentions'] == {'parse': [], 'users': ['501']}


def test_meeting_reminder_needs_planning_webhook(conn, cfg, reading, hook, clock):
    cfg.discord_planning_webhook_url = ''
    run(conn, cfg, clock, utc(2026, 10, 15, 14, 0))
    assert not any(c.startswith('Meeting tomorrow') for c in hook.contents())
    assert conn.execute('SELECT COUNT(*) FROM meeting_reminders').fetchone()[0] == 0
