"""One-time import from the Google Sheet CSV exports (mid-round cutover).

    python -m app.import_sheet [--current-book "Title"] [--votes CSV] [--previous CSV]

Refuses to run twice. Everything happens in one transaction: either the whole
import succeeds or nothing is written.
"""
import argparse
import csv
import json
import os
import sys
from datetime import date, datetime, timedelta, timezone

from . import db, schedule, voting
from .config import PROJECT_ROOT, Config

ALIASES = {'Rivera': 'Alex Rivera'}
# Labels that sit in the Name/Preference columns but are not people/ballots.
NON_MEMBER_NAMES = {'Example:'}
DEFAULT_VOTES = os.path.join(PROJECT_ROOT, 'data', 'Book_Preferences_-_Votes.csv')
DEFAULT_PREVIOUS = os.path.join(PROJECT_ROOT, 'data', 'Book_Preferences_-_Previous_books.csv')
IMPORTED_STEPS = ('countdown',)


class ImportError_(Exception):
    pass


def _empty(v):
    v = (v or '').strip()
    return None if v == '' or v.lower() == 'n/a' else v


def _int(v):
    v = _empty(v)
    return int(v.replace(',', '')) if v is not None else None


def _float(v):
    v = _empty(v)
    return float(v.replace(',', '')) if v is not None else None


def parse_votes(path):
    """Returns (members [names], nominations [dicts], ballots [(name, pref)])."""
    with open(path, encoding='utf-8-sig', newline='') as f:
        rows = list(csv.reader(f))
    members, nominations, ballots = [], [], []
    for row in rows[1:]:
        row = (row + [''] * 10)[:10]
        name, pref, _, code, title, author, pages, nominator, rating, reviews = row
        name = ALIASES.get(name.strip(), name.strip())
        if name and name not in NON_MEMBER_NAMES and name not in members:
            members.append(name)
        if name and name not in NON_MEMBER_NAMES and pref.strip():
            ballots.append((name, pref.strip()))
        if code.strip() and title.strip():
            nominator = nominator.strip()
            nominations.append({
                'code': code.strip(), 'title': title.strip(), 'author': _empty(author),
                'page_count': _int(pages), 'nominator': ALIASES.get(nominator, nominator),
                'goodreads_rating': _float(rating), 'goodreads_review_count': _int(reviews),
            })
    for n in nominations:
        if n['nominator'] and n['nominator'] not in members:
            raise ImportError_(
                f"Nominator {n['nominator']!r} of {n['code']} {n['title']!r} does not match any "
                f"member name (after aliases {ALIASES}). Fix the CSV or the alias map.")
    return members, nominations, ballots


def parse_previous(path):
    with open(path, encoding='utf-8-sig', newline='') as f:
        rows = list(csv.DictReader(f))
    out = []
    for r in rows:
        if not (r.get('ID') or '').strip():
            continue
        out.append((int(r['ID']), r['TITLE'].strip()))
    return out


def parse_preference(pref, code_to_id):
    """'J A/B/D I' -> [[id_J], [id_A, id_B, id_D], [id_I]]; unknown codes -> BallotError."""
    groups = []
    for token in pref.split():
        group = []
        for code in token.split('/'):
            if code not in code_to_id:
                raise voting.BallotError(f'unknown code {code!r}')
            group.append(code_to_id[code])
        groups.append(group)
    return groups


def run_import(conn, cfg, votes_path, previous_path, current_book=None,
               count_date=date(2026, 10, 2), now=None, out=print):
    now = now or datetime.now(timezone.utc)
    members, nominations, ballots = parse_votes(votes_path)
    previous = parse_previous(previous_path)
    club_id = cfg.club_id
    # As if a 7-day countdown had been started a week before the count date.
    started_on = count_date - timedelta(days=7)
    countdown_at = schedule.at_post_time(started_on, cfg).astimezone(timezone.utc)

    with db.transaction(conn):
        if conn.execute("SELECT 1 FROM meta WHERE key = 'sheet_imported'").fetchone() or \
           conn.execute('SELECT 1 FROM members WHERE club_id = ?', (club_id,)).fetchone() or \
           conn.execute('SELECT 1 FROM rounds WHERE club_id = ?', (club_id,)).fetchone():
            raise ImportError_('The database already has data; the import only runs once.')
        conn.execute('INSERT OR IGNORE INTO clubs (id, name) VALUES (?, ?)', (club_id, cfg.club_name))
        if current_book:
            conn.execute('UPDATE clubs SET current_book_title = ? WHERE id = ?',
                         (current_book.strip(), club_id))

        member_ids = {}
        for name in members:
            member_ids[name] = conn.execute('INSERT INTO members (club_id, name) VALUES (?, ?)',
                                            (club_id, name)).lastrowid
        for number, title in previous:
            conn.execute('INSERT INTO previous_books (club_id, number, title) VALUES (?, ?, ?)',
                         (club_id, number, title))
        code_to_id = {}
        for n in nominations:
            code_to_id[n['code']] = conn.execute(
                """INSERT INTO nominations (club_id, title, author, page_count, goodreads_rating,
                   goodreads_review_count, nominator_id, sheet_code) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (club_id, n['title'], n['author'], n['page_count'], n['goodreads_rating'],
                 n['goodreads_review_count'], member_ids.get(n['nominator']), n['code'])).lastrowid

        round_id = conn.execute(
            'INSERT INTO rounds (club_id, number, countdown_at, count_on, cycle) VALUES (?, 1, ?, ?, 1)',
            (club_id, countdown_at.strftime('%Y-%m-%dT%H:%M:%SZ'), count_date.isoformat())).lastrowid
        for step in IMPORTED_STEPS:
            conn.execute(
                "INSERT INTO step_log (club_id, round_id, cycle, step, t_date, status, sent_at, note) "
                "VALUES (?, ?, 1, ?, ?, 'sent', ?, 'imported from sheet')",
                (club_id, round_id, step, count_date.isoformat(), now.strftime('%Y-%m-%dT%H:%M:%SZ')))

        imported, invalid = [], []
        active = set(code_to_id.values())
        for name, pref in ballots:
            try:
                groups = voting.validate_ranking(parse_preference(pref, code_to_id), active)
            except voting.BallotError as e:
                invalid.append((name, pref, str(e)))
                continue
            conn.execute('INSERT INTO ballots (round_id, member_id, ranking_json) VALUES (?, ?, ?)',
                         (round_id, member_ids[name], json.dumps(groups)))
            imported.append((name, pref))
        conn.execute("INSERT INTO meta (key, value) VALUES ('sheet_imported', ?)", (now.isoformat(),))

    out(f'Imported {len(previous)} previous books (next number: {max(n for n, _ in previous) + 1}).')
    out(f'Imported {len(members)} placeholder members: {", ".join(members)}')
    out(f'Imported {len(nominations)} nominations:')
    for n in nominations:
        out(f"  {n['code']}: {n['title']} (nominated by {n['nominator']})")
    out(f'Imported {len(imported)} ballots:')
    for name, pref in imported:
        out(f'  {name}: {pref}')
    if invalid:
        out(f'!! {len(invalid)} INVALID BALLOT(S) NOT IMPORTED:')
        for name, pref, err in invalid:
            out(f'  {name}: {pref!r}: {err}')
    out(f'Round 1: countdown started {started_on}, T={count_date}; '
        f'marked {", ".join(IMPORTED_STEPS)} as already sent.')
    out(f'Current book: {current_book or "(not set)"}')
    res = voting.current_standings(conn, club_id, round_id)
    if res:
        id_to_code = {v: k for k, v in code_to_id.items()}
        titles = {n['code']: n['title'] for n in nominations}
        leaders = [id_to_code[i] for i in res['winner_ids']]
        top = res['ranking'][0]
        out(f"Current leader: {', '.join(f'{c} ({titles[c]})' for c in leaders)} "
            f"with {top['wins']} wins, {top['losses']} losses, {top['unresolved']} unresolved.")
    return {'members': members, 'nominations': nominations, 'imported': imported,
            'invalid': invalid, 'code_to_id': code_to_id, 'round_id': round_id}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--votes', default=DEFAULT_VOTES)
    ap.add_argument('--previous', default=DEFAULT_PREVIOUS)
    ap.add_argument('--current-book', help='title of the book the club is reading now')
    args = ap.parse_args(argv)
    cfg = Config.from_env()
    conn = db.connect(cfg.database_path)
    db.init_schema(conn)
    try:
        run_import(conn, cfg, args.votes, args.previous, args.current_book)
    except ImportError_ as e:
        print(f'ERROR: {e}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
