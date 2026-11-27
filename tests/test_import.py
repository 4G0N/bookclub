import csv
import json

import pytest

from app import import_sheet, voting
from tests.conftest import PREVIOUS_CSV, VOTES_CSV, steps


def do_import(conn, cfg, **kw):
    lines = []
    res = import_sheet.run_import(conn, cfg, kw.pop('votes', VOTES_CSV), PREVIOUS_CSV,
                                  out=lines.append, **kw)
    return res, lines


def test_import_provided_csvs(conn, cfg):
    res, lines = do_import(conn, cfg, current_book='Some Book')
    names = [r['name'] for r in conn.execute('SELECT name FROM members ORDER BY id')]
    assert 'Alex Rivera' in names and 'Rivera' not in names
    assert 'Example:' not in names and 'Kai' in names
    assert len(names) == 16
    assert conn.execute('SELECT COUNT(*) FROM previous_books').fetchone()[0] == 66
    assert conn.execute('SELECT title FROM previous_books WHERE number = 65').fetchone()[0] == \
        'In the Blink of an Eye, 2nd Edition'
    noms = {r['sheet_code']: r for r in conn.execute(
        'SELECT n.*, m.name AS nominator FROM nominations n JOIN members m ON m.id = n.nominator_id')}
    assert sorted(noms) == list('ABCDEFGHIJKLM')
    assert noms['A']['title'] == 'Wuthering Heights' and noms['A']['goodreads_review_count'] == 87076
    assert noms['G']['goodreads_rating'] is None and noms['G']['goodreads_review_count'] == 0
    assert noms['G']['title'].endswith('How to Stop It')  # trailing space trimmed
    assert noms['I']['nominator'] == 'Alex Rivera'
    assert noms['J']['nominator'] == 'Pat' and noms['J']['page_count'] == 240
    assert not res['invalid']
    assert [n for n, _ in res['imported']] == ['Quinn', 'Alex Rivera', 'Sam Okafor', 'Pat', 'Dana']
    quinn = conn.execute("SELECT ranking_json FROM ballots b JOIN members m ON m.id = b.member_id "
                          "WHERE m.name = 'Quinn'").fetchone()[0]
    c = res['code_to_id']
    assert json.loads(quinn) == [[c['J']], [c['A'], c['B'], c['D'], c['F'], c['H']], [c['I']], [c['E']]]
    rnd = conn.execute('SELECT * FROM rounds').fetchone()
    assert (rnd['number'], rnd['countdown_at'], rnd['count_on'], rnd['cycle']) == (1, '2026-09-25T14:00:00Z', '2026-10-02', 1)
    assert steps(conn) == [('countdown', 'sent', 'imported from sheet')]
    assert conn.execute('SELECT current_book_title FROM clubs').fetchone()[0] == 'Some Book'
    assert any('Current leader: J (The Way of Judo)' in line for line in lines)


def test_regression_leader_is_the_way_of_judo(conn, cfg):
    res, _ = do_import(conn, cfg)
    st = voting.current_standings(conn, cfg.club_id, res['round_id'])
    j = res['code_to_id']['J']
    assert st['winner_ids'] == [j]
    top = st['ranking'][0]
    assert (top['nomination_id'], top['wins'], top['losses'], top['unresolved']) == (j, 12, 0, 0)
    assert not st['ranking'][1]['place'] == 1


def test_refuses_to_run_twice(conn, cfg):
    do_import(conn, cfg)
    with pytest.raises(import_sheet.ImportError_, match='only runs once'):
        do_import(conn, cfg)
    assert conn.execute('SELECT COUNT(*) FROM members').fetchone()[0] == 16


def _modified_csv(tmp_path, change):
    with open(VOTES_CSV, encoding='utf-8-sig', newline='') as f:
        rows = list(csv.reader(f))
    change(rows)
    p = tmp_path / 'votes.csv'
    with open(p, 'w', encoding='utf-8', newline='') as f:
        csv.writer(f).writerows(rows)
    return str(p)


def test_unknown_nominator_is_an_error(conn, cfg, tmp_path):
    def change(rows):
        rows[3][7] = 'Bob'  # nominator of C
    path = _modified_csv(tmp_path, change)
    with pytest.raises(import_sheet.ImportError_, match="'Bob'"):
        do_import(conn, cfg, votes=path)
    assert conn.execute('SELECT COUNT(*) FROM members').fetchone()[0] == 0
    assert conn.execute('SELECT COUNT(*) FROM nominations').fetchone()[0] == 0


def test_alias_is_needed(monkeypatch, conn, cfg):
    monkeypatch.setattr(import_sheet, 'ALIASES', {})
    with pytest.raises(import_sheet.ImportError_, match="'Rivera'"):
        do_import(conn, cfg)


def test_invalid_ballot_is_reported_not_dropped_silently(conn, cfg, tmp_path):
    def change(rows):
        rows[8][1] = 'A B A'   # Morgan: duplicate
        rows[9][1] = 'A Q'     # Riley: unknown code (Q has no title)
    path = _modified_csv(tmp_path, change)
    res, lines = do_import(conn, cfg, votes=path)
    assert {n for n, _, _ in res['invalid']} == {'Morgan', 'Riley'}
    assert any('INVALID' in line for line in lines)
    assert conn.execute('SELECT COUNT(*) FROM ballots').fetchone()[0] == 5
