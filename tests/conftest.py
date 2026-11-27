import json
import os
import sys
from datetime import date, datetime, timezone

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import db, schedule, webhook  # noqa: E402
from app.config import Config  # noqa: E402

DATA = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'data')
VOTES_CSV = os.path.join(DATA, 'Book_Preferences_-_Votes.csv')
PREVIOUS_CSV = os.path.join(DATA, 'Book_Preferences_-_Previous_books.csv')


def utc(*args):
    return datetime(*args, tzinfo=timezone.utc)


@pytest.fixture
def cfg(tmp_path):
    return Config(base_url='https://bookclub.example', secret_key='test',
                  database_path=str(tmp_path / 'test.db'),
                  discord_webhook_url='https://discord.com/api/webhooks/123/SECRETTOKEN',
                  discord_planning_webhook_url='https://discord.com/api/webhooks/456/PLANTOKEN',
                  discord_client_id='cid', discord_client_secret='csecret', discord_guild_id='999',
                  admin_discord_ids=frozenset({'1000'}), meeting_anchor=date(2026, 10, 2))


@pytest.fixture
def conn(cfg):
    c = db.connect(cfg.database_path)
    db.init_schema(c)
    db.ensure_club(c, cfg.club_id, cfg.club_name)
    yield c
    c.close()


class FakeWebhook:
    def __init__(self):
        self.sent = []
        self.urls = []          # per message: the url= override, or None for #announcements
        self.fail = False

    def __call__(self, cfg, content, mentions, url=None):
        if self.fail:
            raise webhook.WebhookError('simulated failure')
        self.sent.append({'content': content, 'mentions': mentions})
        self.urls.append(url)

    def contents(self):
        return [m['content'] for m in self.sent]


@pytest.fixture
def hook(monkeypatch):
    fake = FakeWebhook()
    monkeypatch.setattr(webhook, 'send', fake)
    return fake


@pytest.fixture
def clock(monkeypatch):
    """Set the app's notion of 'now': clock.set(utc(...))."""
    class Clock:
        now = utc(2026, 9, 22, 12)

        def set(self, dt):
            self.now = dt

    c = Clock()
    monkeypatch.setattr(schedule, 'utcnow', lambda: c.now)
    return c


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Tests must never touch the network."""
    from app import http

    def refuse(*a, **kw):
        raise AssertionError('unexpected network call: %r' % (a,))
    monkeypatch.setattr(http, 'request_json', refuse)


# ---------------------------------------------------------------- builders

def add_member(conn, name, discord_id=None, club_id=1):
    with db.transaction(conn):
        return conn.execute('INSERT INTO members (club_id, name, discord_id) VALUES (?, ?, ?)',
                            (club_id, name, discord_id)).lastrowid


def add_nomination(conn, title, nominator_id=None, club_id=1, **kw):
    cols = ['club_id', 'title', 'nominator_id'] + list(kw)
    vals = [club_id, title, nominator_id] + list(kw.values())
    with db.transaction(conn):
        return conn.execute(f"INSERT INTO nominations ({', '.join(cols)}) VALUES "
                            f"({', '.join('?' * len(vals))})", vals).lastrowid


def add_round(conn, number=1, countdown_at=None, count_on=None, cycle=None, status='open',
              club_id=1):
    if cycle is None:
        cycle = 1 if countdown_at else 0
    with db.transaction(conn):
        return conn.execute(
            'INSERT INTO rounds (club_id, number, countdown_at, count_on, cycle, status) '
            'VALUES (?, ?, ?, ?, ?, ?)',
            (club_id, number, countdown_at, count_on, cycle, status)).lastrowid


def add_ballot(conn, round_id, member_id, groups):
    groups = [g if isinstance(g, list) else [g] for g in groups]
    with db.transaction(conn):
        conn.execute('INSERT INTO ballots (round_id, member_id, ranking_json) VALUES (?, ?, ?)',
                     (round_id, member_id, json.dumps(groups)))


def steps(conn, round_id=None):
    q = 'SELECT step, status, note FROM step_log'
    args = ()
    if round_id is not None:
        q += ' WHERE round_id = ?'
        args = (round_id,)
    return [(r['step'], r['status'], r['note']) for r in conn.execute(q + ' ORDER BY id', args)]
