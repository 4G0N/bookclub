import io
import threading
from contextlib import redirect_stdout

import pytest

from app import rpvote

REGRESSION = """* A B C D E F G H I J K L M
J A/B/D/F/H I E
I L M J F A C D E G H K
K C E F H I J B D A G
J A/B/D/F/H K I E
G K
"""

INPUTS = [
    REGRESSION,
    "* AAA BBB CCC DDD\nDDD CCC BBB AAA\nDDD AAA BBB\nDDD AAA/CCC BBB\nCCC AAA/DDD/BBB\nAAA\nAAA/DDD\n",
    "* A B C\n" + "A B C\n" * 3 + "B C A\n" * 3 + "C A B\n" * 3,
    "* X Y\n",
    "* A B C D E\nA B C D E\nE D C B A\nC\nB/C A\nD E\n",
    "* Q\nQ\n",
]


def cli_output(text, complete):
    buf = io.StringIO()
    args = ['--complete'] if complete else []
    import sys
    old = sys.stdin
    sys.stdin = io.StringIO(text)
    try:
        with redirect_stdout(buf):
            rc = rpvote.main(args)
    finally:
        sys.stdin = old
    assert rc == 0
    return buf.getvalue()


@pytest.mark.parametrize('text', INPUTS)
@pytest.mark.parametrize('complete', [True, False])
def test_resolve_matches_cli_output(text, complete):
    """resolve() returns exactly what the (printing) CLI prints, without printing."""
    buf = io.StringIO()
    with redirect_stdout(buf):
        res = rpvote.resolve(text, assume_complete=complete)
    assert buf.getvalue() == '', 'resolve() must not write to stdout'
    assert res['margins'] + res['outrankings'] + res['tally'] == cli_output(text, complete)


def test_regression_output_is_pinned():
    """Golden output of the ported printers for the sheet ballots (Python 2 print layout)."""
    res = rpvote.resolve(REGRESSION, assume_complete=True)
    assert res['margins'].splitlines()[:3] == [
        'Margins:',
        '      A   B   C   D   E   F   G   H   I   J   K   L   M',
        '  A   `   0   2   0   2  -2   3   0   0  -4   1   2   2',
    ]
    assert res['outrankings'].splitlines()[11] == \
        '  J   +   +   +   +   +   +   +   +   +   `   +   +   +'
    assert res['tally'].splitlines()[:5] == [
        'Place: Name (wins, losses, unresolved)',
        '  1:   J (12, 0, 0)',
        '  2:   F (11, 1, 0)',
        '  3:   A (8, 2, 2)',
        '  ":   D (8, 2, 2)',
    ]


def test_regression_j_is_sole_winner():
    res = rpvote.resolve(REGRESSION, assume_complete=True)
    assert res['winners'] == ['J']
    top = res['ranking'][0]
    assert (top['key'], top['wins'], top['losses'], top['unresolved']) == ('J', 12, 0, 0)


def test_cycle_is_three_way_tie():
    text = "* A B C\n" + "A B C\n" * 3 + "B C A\n" * 3 + "C A B\n" * 3
    res = rpvote.resolve(text, assume_complete=True)
    assert sorted(res['winners']) == ['A', 'B', 'C']
    assert all(r['place'] == 1 for r in res['ranking'])
    assert [r['tied'] for r in res['ranking']] == [False, True, True]


def test_docstring_example_no_votes_is_full_tie():
    res = rpvote.resolve("* AAA BBB CCC DDD\n", assume_complete=True)
    assert res['winners'] == ['AAA', 'BBB', 'CCC', 'DDD']
    assert res['tally'].splitlines()[1:] == [
        '  1: AAA (0, 0, 3)', '  ": BBB (0, 0, 3)', '  ": CCC (0, 0, 3)', '  ": DDD (0, 0, 3)']


def test_incomplete_vs_complete_differ():
    text = "* A B C\nA\nB C\n"
    assert rpvote.resolve(text, False)['margins'] != rpvote.resolve(text, True)['margins']


@pytest.mark.parametrize('bad', ["A B\n", "* A A\n", "* A B\nA C\n", "* A B\nA A\n", "*\n"])
def test_malformed_input_raises(bad):
    with pytest.raises(Exception):
        rpvote.resolve(bad)


def test_threads_do_not_interfere():
    expected = {t: rpvote.resolve(t) for t in INPUTS}
    errors = []

    def worker(t):
        for _ in range(20):
            if rpvote.resolve(t) != expected[t]:
                errors.append(t)

    threads = [threading.Thread(target=worker, args=(t,)) for t in INPUTS * 2]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert not errors
