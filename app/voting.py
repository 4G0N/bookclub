"""Ballots: validation, rpvote translation and standings."""
import json

from . import rpvote

MAX_BALLOT_LENGTH = 500


class BallotError(ValueError):
    pass


def token_for(index):
    """0 -> A, 25 -> Z, 26 -> AA, 27 -> AB, ... (bijective base 26)."""
    s = ''
    n = index + 1
    while n > 0:
        n, r = divmod(n - 1, 26)
        s = chr(ord('A') + r) + s
    return s


def token_map(nomination_ids):
    """Map nomination IDs (sorted ascending) to per-round tokens."""
    return {nid: token_for(i) for i, nid in enumerate(sorted(nomination_ids))}


def validate_ranking(groups, active_ids):
    """Validate a ballot given as a list of groups (lists) of nomination IDs.

    Returns the normalized ballot. Raises BallotError with a message suitable
    for showing to the voter.
    """
    if not isinstance(groups, list):
        raise BallotError('The ballot was not in the expected format.')
    active_ids = set(active_ids)
    seen = set()
    out = []
    for group in groups:
        if not isinstance(group, list) or not group:
            raise BallotError('The ballot was not in the expected format.')
        norm = []
        for raw in group:
            try:
                nid = int(raw)
            except (TypeError, ValueError):
                raise BallotError(f'"{raw}" is not a nomination ID.')
            if isinstance(raw, bool) or nid not in active_ids:
                raise BallotError(
                    f'Nomination #{nid} is not a current nomination. It may have been '
                    'withdrawn; reload the page and try again.')
            if nid in seen:
                raise BallotError(f'Nomination #{nid} appears more than once.')
            seen.add(nid)
            norm.append(nid)
        out.append(norm)
    if not out:
        raise BallotError('Rank at least one book before saving (or delete your ballot).')
    if len(seen) > MAX_BALLOT_LENGTH:
        raise BallotError('That ballot is too long.')
    return out


def sanitize(groups, active_ids):
    """Best-effort cleanup used at count time: never raises.

    Drops IDs that are no longer current (e.g. withdrawn after the ballot was
    saved), duplicates, junk and empty groups.
    """
    active_ids = set(active_ids)
    seen = set()
    out = []
    if not isinstance(groups, list):
        return out
    for group in groups:
        if not isinstance(group, list):
            group = [group]
        norm = []
        for raw in group:
            try:
                nid = int(raw)
            except (TypeError, ValueError):
                continue
            if nid in active_ids and nid not in seen:
                seen.add(nid)
                norm.append(nid)
        if norm:
            out.append(norm)
    return out


def load_ranking(ranking_json):
    try:
        return json.loads(ranking_json)
    except (TypeError, ValueError):
        return []


def build_rpvote_text(nomination_ids, ballots):
    """Build rpvote input. Titles never appear here, only tokens.

    ballots: list of already-sanitized rankings (lists of groups of IDs).
    Returns (text, {nomination_id: token}).
    """
    tokens = token_map(nomination_ids)
    lines = ['* ' + ' '.join(tokens[nid] for nid in sorted(nomination_ids))]
    for groups in ballots:
        if groups:
            lines.append(' '.join('/'.join(tokens[n] for n in g) for g in groups))
    return '\n'.join(lines) + '\n', tokens


def standings(nomination_ids, ballots):
    """Run Ranked Pairs over sanitized ballots.

    Returns None when there are no nominations. Otherwise a dict: the rpvote
    result plus 'ranking' rows carrying 'nomination_id', 'winner_ids' (tied
    for first) and 'tokens' ({token: nomination_id}).
    """
    nomination_ids = sorted(nomination_ids)
    if not nomination_ids:
        return None
    ballots = [sanitize(b, nomination_ids) for b in ballots]
    ballots = [b for b in ballots if b]
    text, tokens = build_rpvote_text(nomination_ids, ballots)
    res = rpvote.resolve(text, assume_complete=True)
    by_token = {tok: nid for nid, tok in tokens.items()}
    for row in res['ranking']:
        row['nomination_id'] = by_token[row['key']]
    res['winner_ids'] = [by_token[k] for k in res['winners']]
    res['tokens'] = by_token
    res['text'] = text
    res['ballot_count'] = len(ballots)
    return res


# ---------------------------------------------------------------- DB helpers

def active_nominations(conn, club_id):
    return conn.execute(
        """SELECT n.*, m.name AS nominator_name, m.discord_id AS nominator_discord_id
           FROM nominations n LEFT JOIN members m ON m.id = n.nominator_id
           WHERE n.club_id = ? AND n.status = 'active' ORDER BY n.id""",
        (club_id,)).fetchall()


def round_ballots(conn, round_id):
    return conn.execute(
        """SELECT b.*, m.name AS member_name, m.discord_id AS member_discord_id
           FROM ballots b JOIN members m ON m.id = b.member_id
           WHERE b.round_id = ? ORDER BY m.name COLLATE NOCASE""",
        (round_id,)).fetchall()


def current_standings(conn, club_id, round_id):
    noms = active_nominations(conn, club_id)
    ids = [n['id'] for n in noms]
    ballots = [load_ranking(b['ranking_json']) for b in round_ballots(conn, round_id)]
    return standings(ids, ballots)
