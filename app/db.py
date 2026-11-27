"""SQLite access: connections, schema, and a transaction helper."""
import os
import sqlite3
from contextlib import contextmanager

SCHEMA = """
CREATE TABLE IF NOT EXISTS clubs (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    current_book_title TEXT          -- used until the app records its first winner
);

CREATE TABLE IF NOT EXISTS members (
    id INTEGER PRIMARY KEY,
    club_id INTEGER NOT NULL REFERENCES clubs(id),
    name TEXT NOT NULL,
    discord_id TEXT,
    discord_username TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    UNIQUE (club_id, discord_id)
);

CREATE TABLE IF NOT EXISTS nominations (
    id INTEGER PRIMARY KEY,
    club_id INTEGER NOT NULL REFERENCES clubs(id),
    title TEXT NOT NULL,
    author TEXT,
    first_published_year INTEGER,
    page_count INTEGER,
    goodreads_url TEXT,
    goodreads_rating REAL,
    goodreads_review_count INTEGER,
    nominator_id INTEGER REFERENCES members(id),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    status TEXT NOT NULL DEFAULT 'active',   -- active | won | withdrawn | pruned | removed
    removed_at TEXT,
    removed_round_id INTEGER,
    sheet_code TEXT
);

CREATE TABLE IF NOT EXISTS rounds (
    id INTEGER PRIMARY KEY,
    club_id INTEGER NOT NULL REFERENCES clubs(id),
    number INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',     -- open | counted
    voting_open INTEGER NOT NULL DEFAULT 0,  -- unused: voting is always open
    penultimate_raw TEXT,                    -- unused: replaced by countdown_at
    countdown_at TEXT,                       -- when "Start the countdown" was pressed, or NULL
    countdown_by INTEGER REFERENCES members(id),  -- who pressed it
    count_on TEXT,                           -- T: the count date the countdown ends on
    cycle INTEGER NOT NULL DEFAULT 0,        -- bumped on every countdown press
    started_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    counted_at TEXT,
    count_t_date TEXT,
    count_cycle INTEGER,
    count_penultimate_raw TEXT,              -- unused: replaced by count_countdown_at
    count_countdown_at TEXT,
    nudge_due_at TEXT,
    winner_nomination_id INTEGER,
    previous_book_id INTEGER,
    result_json TEXT,
    margins_text TEXT,
    outrankings_text TEXT,
    tally_text TEXT,
    rpvote_text TEXT,
    UNIQUE (club_id, number)
);

CREATE TABLE IF NOT EXISTS ballots (
    id INTEGER PRIMARY KEY,
    round_id INTEGER NOT NULL REFERENCES rounds(id),
    member_id INTEGER NOT NULL REFERENCES members(id),
    ranking_json TEXT NOT NULL,              -- [[nom_id], [nom_id, nom_id], ...]
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    UNIQUE (round_id, member_id)
);

CREATE TABLE IF NOT EXISTS previous_books (
    id INTEGER PRIMARY KEY,
    club_id INTEGER NOT NULL REFERENCES clubs(id),
    number INTEGER NOT NULL,
    title TEXT NOT NULL,
    author TEXT,
    nominator_id INTEGER REFERENCES members(id),
    nominator_name TEXT,
    won_on TEXT,
    goodreads_url TEXT,
    nomination_id INTEGER,
    round_id INTEGER,
    reading_assignment TEXT,
    assignment_announced_text TEXT,          -- the message last posted to #planning
    reading_assignment_set_at TEXT,          -- when reading_assignment was last saved
    facilitator_id INTEGER REFERENCES members(id),  -- leads the next meeting; NULL = nominator
    UNIQUE (club_id, number)
);

CREATE TABLE IF NOT EXISTS skipped_dates (
    club_id INTEGER NOT NULL REFERENCES clubs(id),
    date TEXT NOT NULL,
    PRIMARY KEY (club_id, date)
);

-- One row per attempt to handle a scheduled step.
-- status: sent | skipped | pending | failed. A step counts as done for a
-- (round, cycle) when a sent/skipped/pending row exists. "pending" is only
-- used for count announcements, whose DB work is already committed and
-- whose stored message is retried until it posts.
CREATE TABLE IF NOT EXISTS step_log (
    id INTEGER PRIMARY KEY,
    club_id INTEGER NOT NULL REFERENCES clubs(id),
    round_id INTEGER NOT NULL REFERENCES rounds(id),
    cycle INTEGER NOT NULL,
    step TEXT NOT NULL,
    t_date TEXT,
    status TEXT NOT NULL,
    sent_at TEXT,
    message TEXT,
    mentions_json TEXT,
    note TEXT,
    error TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
CREATE INDEX IF NOT EXISTS step_log_round ON step_log (round_id, cycle, step);

-- The day-before-meeting post in #planning, one row per meeting.
-- status: sending | sent | failed (failed is retried until the meeting day).
CREATE TABLE IF NOT EXISTS meeting_reminders (
    club_id INTEGER NOT NULL REFERENCES clubs(id),
    meeting_date TEXT NOT NULL,
    status TEXT NOT NULL,
    message TEXT,
    error TEXT,
    sent_at TEXT,
    PRIMARY KEY (club_id, meeting_date)
);

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""


def connect(path):
    if path != ':memory:':
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    conn = sqlite3.connect(path, timeout=10, isolation_level=None,
                           check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA busy_timeout = 10000')
    conn.execute('PRAGMA foreign_keys = ON')
    return conn


# Columns added after the first release: (table, column, type, backfill SQL).
# The backfill (None, one statement or a tuple of them) runs once, right
# after the column is added.
MIGRATIONS = [
    ('previous_books', 'assignment_announced_text', 'TEXT', None),
    # Assignments saved before this column existed count as saved now.
    ('previous_books', 'reading_assignment_set_at', 'TEXT',
     "UPDATE previous_books SET reading_assignment_set_at = strftime('%Y-%m-%dT%H:%M:%SZ','now') "
     "WHERE reading_assignment IS NOT NULL"),
    ('previous_books', 'facilitator_id', 'INTEGER REFERENCES members(id)', None),
    # The "penultimate" schedule is replaced by the countdown button. A
    # schedule in progress is dropped without a "never mind" post.
    ('rounds', 'countdown_at', 'TEXT', (
        "INSERT INTO step_log (club_id, round_id, cycle, step, status, note) "
        "SELECT club_id, id, cycle, 'cancel', 'skipped', 'replaced by the countdown button' "
        "FROM rounds WHERE status = 'open' AND penultimate_raw IS NOT NULL",
        "UPDATE rounds SET penultimate_raw = NULL WHERE status = 'open'")),
    ('rounds', 'countdown_by', 'INTEGER REFERENCES members(id)', None),
    ('rounds', 'count_on', 'TEXT', None),
    ('rounds', 'count_countdown_at', 'TEXT', None),
]


def init_schema(conn):
    conn.executescript(SCHEMA)
    for table, column, coltype, backfill in MIGRATIONS:
        have = {r['name'] for r in conn.execute(f'PRAGMA table_info({table})')}
        if column in have:
            continue
        try:
            with transaction(conn):
                conn.execute(f'ALTER TABLE {table} ADD COLUMN {column} {coltype}')
                for sql in (backfill,) if isinstance(backfill, str) else backfill or ():
                    conn.execute(sql)
        except sqlite3.OperationalError as e:
            # The site and cron can start at the same moment; whoever is
            # second finds the column already there.
            if 'duplicate column' not in str(e):
                raise


def ensure_club(conn, club_id, name):
    with transaction(conn):
        conn.execute('INSERT OR IGNORE INTO clubs (id, name) VALUES (?, ?)', (club_id, name))


@contextmanager
def transaction(conn):
    """BEGIN IMMEDIATE ... COMMIT, rolling back on any exception.

    Nested use joins the outer transaction.
    """
    if conn.in_transaction:
        yield conn
        return
    conn.execute('BEGIN IMMEDIATE')
    try:
        yield conn
    except BaseException:
        conn.execute('ROLLBACK')
        raise
    else:
        conn.execute('COMMIT')
