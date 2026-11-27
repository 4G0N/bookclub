import pytest

from app import voting


def test_tokens():
    assert [voting.token_for(i) for i in (0, 1, 25, 26, 27, 51, 52, 701, 702)] == \
        ['A', 'B', 'Z', 'AA', 'AB', 'AZ', 'BA', 'ZZ', 'AAA']
    assert voting.token_map([30, 10, 20]) == {10: 'A', 20: 'B', 30: 'C'}


def test_valid_ballot_normalizes():
    assert voting.validate_ranking([['3'], [1, '2']], [1, 2, 3]) == [[3], [1, 2]]


def test_duplicate_rejected():
    with pytest.raises(voting.BallotError, match='more than once'):
        voting.validate_ranking([[1], [2], [1]], [1, 2])
    with pytest.raises(voting.BallotError, match='more than once'):
        voting.validate_ranking([[1, 1]], [1, 2])


def test_unknown_id_rejected():
    with pytest.raises(voting.BallotError, match='not a current nomination'):
        voting.validate_ranking([[1], [99]], [1, 2])
    with pytest.raises(voting.BallotError, match='not a nomination ID'):
        voting.validate_ranking([['abc']], [1, 2])


def test_empty_ballot_rejected():
    with pytest.raises(voting.BallotError, match='at least one'):
        voting.validate_ranking([], [1, 2])
    with pytest.raises(voting.BallotError):
        voting.validate_ranking([[]], [1, 2])
    with pytest.raises(voting.BallotError):
        voting.validate_ranking('1 2', [1, 2])


def test_sanitize_never_raises():
    assert voting.sanitize([[1], [99], ['x'], [2, 1], [], 3, None], [1, 2, 3]) == [[1], [2], [3]]
    assert voting.sanitize('garbage', [1]) == []
    assert voting.sanitize(None, [1]) == []


def test_rpvote_text_uses_tokens_not_titles():
    text, tokens = voting.build_rpvote_text([5, 7, 9], [[[9], [5, 7]], [[7]]])
    assert text == '* A B C\nC A/B\nB\n'
    assert tokens == {5: 'A', 7: 'B', 9: 'C'}


def test_standings_maps_back_to_ids():
    res = voting.standings([5, 7, 9], [[[9], [5]], [[9], [7]], [[9]]])
    assert res['winner_ids'] == [9]
    assert res['ranking'][0]['nomination_id'] == 9
    assert res['ballot_count'] == 3


def test_standings_survive_bad_stored_ballots():
    # withdrawn IDs, duplicates and junk in stored ballots must not break the count
    res = voting.standings([1, 2], [[[3], [1], [1]], 'junk', [[2, 'x']], []])
    assert res is not None
    assert res['ballot_count'] == 2


def test_more_than_26_nominations():
    ids = list(range(1, 31))
    res = voting.standings(ids, [[[30], [29]]])
    assert res['winner_ids'] == [30]
    assert res['tokens']['AD'] == 30
