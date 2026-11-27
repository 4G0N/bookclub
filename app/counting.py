"""The count: resolve, record, prune, start a new round."""
import json
import random
import secrets
from datetime import timedelta, timezone

from . import db, messages, schedule, voting, webhook
from .messages import escape_md, mention


class CountError(Exception):
    pass


def current_book(conn, club_id):
    """The book being read now: the latest winner recorded by the app, or the
    title given at import. Returns (title or None, previous_books row or None)."""
    pb = conn.execute(
        """SELECT pb.*, m.discord_id AS nominator_discord_id FROM previous_books pb
           LEFT JOIN members m ON m.id = pb.nominator_id
           WHERE pb.club_id = ? AND pb.round_id IS NOT NULL
           ORDER BY pb.number DESC LIMIT 1""", (club_id,)).fetchone()
    if pb is not None:
        return pb['title'], pb
    club = conn.execute('SELECT current_book_title FROM clubs WHERE id = ?', (club_id,)).fetchone()
    return (club['current_book_title'] if club else None) or None, None


def facilitator(conn, book):
    """(discord_id, name) of whoever leads the next meeting on `book`: the
    facilitator picked with the reading assignment, else the nominator."""
    member_id = book['facilitator_id'] or book['nominator_id']
    m = conn.execute('SELECT discord_id, name FROM members WHERE id = ?',
                     (member_id,)).fetchone() if member_id else None
    if m is not None:
        return m['discord_id'], m['name']
    return None, book['nominator_name']


def _now_iso(now):
    return now.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def perform_count(conn, cfg, now, *, t_date=None, covered=(), seed=None):
    """Count the open round in one transaction and queue the announcement.

    Returns the step_log id of the queued (status 'pending') announcement.
    Call flush_pending() after this returns to post it.
    `seed` is only for tests; normally a fresh secrets.randbits(64) is used.
    """
    club_id = cfg.club_id
    with db.transaction(conn):
        rnd = schedule.current_round(conn, club_id)
        if rnd is None:
            raise CountError('There is no open round to count.')
        count_date = t_date or schedule.local_today(now, cfg)
        noms = voting.active_nominations(conn, club_id)
        noms_by_id = {n['id']: n for n in noms}
        ids = sorted(noms_by_id)
        ballot_rows = voting.round_ballots(conn, rnd['id'])
        ballots = [voting.sanitize(voting.load_ranking(b['ranking_json']), ids) for b in ballot_rows]
        ballots = [b for b in ballots if b]

        result = {'ballot_count': len(ballots), 'seed': None, 'tied_ids': [], 'pruned_ids': [],
                  'winner_id': None, 'ranking': []}
        res = voting.standings(ids, ballots) if ids else None
        if not ids:
            result['mode'] = 'no_nominations'
        elif not ballots:
            result['mode'] = 'zero_ballots'
            result['seed'] = secrets.randbits(64) if seed is None else seed
            result['winner_id'] = random.Random(result['seed']).choice(ids)
        elif len(res['winner_ids']) > 1:
            result['mode'] = 'tie'
            result['seed'] = secrets.randbits(64) if seed is None else seed
            result['tied_ids'] = sorted(res['winner_ids'])
            result['winner_id'] = random.Random(result['seed']).choice(result['tied_ids'])
        else:
            result['mode'] = 'normal'
            result['winner_id'] = res['winner_ids'][0]

        if res is not None:
            result['ranking'] = [{
                'place': r['place'], 'tied': r['tied'], 'token': r['key'],
                'nomination_id': r['nomination_id'],
                'title': noms_by_id[r['nomination_id']]['title'],
                'author': noms_by_id[r['nomination_id']]['author'],
                'nominator_name': noms_by_id[r['nomination_id']]['nominator_name'],
                'wins': r['wins'], 'losses': r['losses'], 'unresolved': r['unresolved'],
            } for r in res['ranking']]

        # Prune nominations that appear on no ballot (not when nobody voted:
        # that would wipe out every nomination).
        if ballots:
            on_a_ballot = {nid for b in ballots for g in b for nid in g}
            result['pruned_ids'] = [nid for nid in ids
                                    if nid not in on_a_ballot and nid != result['winner_id']]
        now_iso = _now_iso(now)
        for nid in result['pruned_ids']:
            conn.execute("UPDATE nominations SET status = 'pruned', removed_at = ?, "
                         "removed_round_id = ? WHERE id = ?", (now_iso, rnd['id'], nid))

        previous_book_id = None
        winner = noms_by_id.get(result['winner_id'])
        if winner is not None:
            conn.execute("UPDATE nominations SET status = 'won', removed_at = ?, "
                         "removed_round_id = ? WHERE id = ?", (now_iso, rnd['id'], winner['id']))
            number = conn.execute('SELECT COALESCE(MAX(number), 0) + 1 FROM previous_books '
                                  'WHERE club_id = ?', (club_id,)).fetchone()[0]
            previous_book_id = conn.execute(
                """INSERT INTO previous_books (club_id, number, title, author, nominator_id,
                   nominator_name, won_on, goodreads_url, nomination_id, round_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (club_id, number, winner['title'], winner['author'], winner['nominator_id'],
                 winner['nominator_name'], count_date.isoformat(), winner['goodreads_url'],
                 winner['id'], rnd['id'])).lastrowid
            result['previous_book_number'] = number

        nudge_due = schedule.at_post_time(count_date + timedelta(days=schedule.NUDGE_OFFSET_DAYS), cfg)
        conn.execute(
            """UPDATE rounds SET status = 'counted', counted_at = ?,
               count_t_date = ?, count_cycle = ?, count_countdown_at = countdown_at,
               countdown_at = NULL, count_on = NULL, nudge_due_at = ?, winner_nomination_id = ?,
               previous_book_id = ?, result_json = ?, margins_text = ?, outrankings_text = ?,
               tally_text = ?, rpvote_text = ? WHERE id = ?""",
            (now_iso, count_date.isoformat(), rnd['cycle'],
             nudge_due.isoformat() if winner is not None else None,
             result['winner_id'], previous_book_id, json.dumps(result),
             res['margins'] if res else None, res['outrankings'] if res else None,
             res['tally'] if res else None, res['text'] if res else None, rnd['id']))
        conn.execute('INSERT INTO rounds (club_id, number) VALUES (?, ?)', (club_id, rnd['number'] + 1))

        content, users = count_message(cfg, rnd, result, noms_by_id)
        for step in covered:
            conn.execute(
                "INSERT INTO step_log (club_id, round_id, cycle, step, t_date, status, note) "
                "VALUES (?, ?, ?, ?, ?, 'skipped', 'catch-up')",
                (club_id, rnd['id'], rnd['cycle'], step, count_date.isoformat()))
        log_id = conn.execute(
            """INSERT INTO step_log (club_id, round_id, cycle, step, t_date, status, message,
               mentions_json) VALUES (?, ?, ?, 'count', ?, 'pending', ?, ?)""",
            (club_id, rnd['id'], rnd['cycle'], count_date.isoformat(), content,
             json.dumps(webhook.allowed_mentions(everyone=True, users=users)))).lastrowid
    return log_id


def count_message(cfg, rnd, result, noms_by_id):
    site = cfg.base_url
    users = []

    def who(nom):
        if nom['nominator_discord_id']:
            users.append(nom['nominator_discord_id'])
        return mention(nom['nominator_discord_id'], nom['nominator_name'])

    if result['mode'] == 'no_nominations':
        return messages.COUNT_NO_NOMINATIONS.format(site=site), users

    w = noms_by_id[result['winner_id']]
    pruned_line = ''
    if result['pruned_ids']:
        items = ', '.join(f"*{escape_md(noms_by_id[n]['title'])}* ({who(noms_by_id[n])})"
                          for n in result['pruned_ids'])
        pruned_line = messages.PRUNED_LINE.format(items=items)
    fields = dict(
        title=escape_md(w['title']),
        by_author=f" by {escape_md(w['author'])}" if w['author'] else '',
        goodreads=f" ([Goodreads](<{w['goodreads_url']}>))" if w['goodreads_url'] else '',
        nominator_mention=who(w),
        results_url=f"{site}/rounds/{rnd['number']}",
        site=site,
        pruned_line=pruned_line,
        tie_line='',
    )
    if result['mode'] == 'zero_ballots':
        text = messages.COUNT_ZERO_BALLOTS.format(**fields)
    else:
        if result['mode'] == 'tie':
            titles = [f"**{escape_md(noms_by_id[n]['title'])}**" for n in result['tied_ids']]
            tied = ', '.join(titles[:-1]) + ' and ' + titles[-1]
            fields['tie_line'] = messages.TIE_LINE.format(tied=tied, seed=result['seed'])
        text = messages.COUNT.format(**fields)
    return messages.truncate(text), users


def flush_pending(conn, cfg):
    """Post queued announcements (count results). Returns number posted."""
    rows = conn.execute("SELECT * FROM step_log WHERE club_id = ? AND status = 'pending' "
                        "ORDER BY id", (cfg.club_id,)).fetchall()
    posted = 0
    for row in rows:
        try:
            webhook.send(cfg, row['message'], json.loads(row['mentions_json']))
        except webhook.WebhookError as e:
            with db.transaction(conn):
                conn.execute('UPDATE step_log SET error = ? WHERE id = ?', (str(e), row['id']))
            continue
        with db.transaction(conn):
            conn.execute("UPDATE step_log SET status = 'sent', sent_at = ?, error = NULL "
                         "WHERE id = ?", (_now_iso(schedule.utcnow()), row['id']))
        posted += 1
    return posted


class UndoError(Exception):
    pass


def undo_last_count(conn, cfg):
    """Reverse the most recent count, if the new round hasn't been used yet.

    Restores the winner and pruned nominations, deletes the new previous-book
    entry and the new round, and reopens the counted round.
    Does not recount and does not post anything: fix what went wrong, then
    use "Count now". An already-posted Discord announcement is not deleted.
    """
    club_id = cfg.club_id
    with db.transaction(conn):
        last = conn.execute("SELECT * FROM rounds WHERE club_id = ? AND status = 'counted' "
                            "ORDER BY number DESC LIMIT 1", (club_id,)).fetchone()
        if last is None:
            raise UndoError('No round has been counted yet.')
        new = conn.execute('SELECT * FROM rounds WHERE club_id = ? AND number = ?',
                           (club_id, last['number'] + 1)).fetchone()
        if new is None or new['status'] != 'open':
            raise UndoError('The round after the last count is not open; cannot undo.')
        if conn.execute('SELECT 1 FROM ballots WHERE round_id = ?', (new['id'],)).fetchone():
            raise UndoError('Someone has already voted in the new round; undo is not possible. '
                            'See the README for manual recovery.')
        if conn.execute("SELECT 1 FROM step_log WHERE round_id = ? AND status = 'sent'",
                        (new['id'],)).fetchone():
            raise UndoError('Messages have already been posted for the new round; undo is not possible.')
        if last['previous_book_id']:
            top = conn.execute('SELECT MAX(number) FROM previous_books WHERE club_id = ?',
                               (club_id,)).fetchone()[0]
            pb = conn.execute('SELECT * FROM previous_books WHERE id = ?',
                              (last['previous_book_id'],)).fetchone()
            if pb is None or pb['number'] != top:
                raise UndoError('The previous-books list changed since the count; cannot undo.')
            if pb['reading_assignment']:
                raise UndoError('A reading assignment was already entered for the winner.')
        result = json.loads(last['result_json'] or '{}')
        restore = list(result.get('pruned_ids') or [])
        if last['winner_nomination_id']:
            restore.append(last['winner_nomination_id'])
        for nid in restore:
            conn.execute("UPDATE nominations SET status = 'active', removed_at = NULL, "
                         "removed_round_id = NULL WHERE id = ? AND removed_round_id = ? "
                         "AND status IN ('won', 'pruned')", (nid, last['id']))
        if last['previous_book_id']:
            conn.execute('DELETE FROM previous_books WHERE id = ?', (last['previous_book_id'],))
        conn.execute('DELETE FROM step_log WHERE round_id = ?', (new['id'],))
        conn.execute('DELETE FROM rounds WHERE id = ?', (new['id'],))
        # Keep the count step "done" so cron doesn't recount on its own; an
        # announcement that never got posted is cancelled.
        conn.execute("UPDATE step_log SET status = 'skipped', note = 'count undone' "
                     "WHERE round_id = ? AND step = 'count' AND status = 'pending'", (last['id'],))
        conn.execute("DELETE FROM step_log WHERE round_id = ? AND step = 'nudge'", (last['id'],))
        conn.execute(
            """UPDATE rounds SET status = 'open', counted_at = NULL,
               countdown_at = count_countdown_at, count_on = count_t_date, nudge_due_at = NULL,
               winner_nomination_id = NULL, previous_book_id = NULL, result_json = NULL,
               margins_text = NULL, outrankings_text = NULL, tally_text = NULL,
               rpvote_text = NULL WHERE id = ?""", (last['id'],))
    return last['number']
