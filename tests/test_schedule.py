from datetime import date, datetime, timezone

from app import schedule as s
from app.config import Config

ANCHOR = date(2026, 10, 2)


def d(x):
    return date.fromisoformat(x)


def test_grid():
    assert s.is_grid_date(d('2026-09-18'), ANCHOR)
    assert s.is_grid_date(d('2026-10-16'), ANCHOR)
    assert not s.is_grid_date(d('2026-10-09'), ANCHOR)
    assert s.grid_on_or_after(d('2026-09-22'), ANCHOR) == d('2026-10-02')
    assert s.grid_on_or_after(d('2026-10-02'), ANCHOR) == d('2026-10-02')
    assert s.upcoming_grid_dates(d('2026-09-19'), ANCHOR, 3) == [d('2026-10-02'), d('2026-10-16'), d('2026-10-30')]


def test_step_dues():
    cfg = Config()
    utc = timezone.utc
    countdown_at = datetime(2026, 9, 18, 23, 0, tzinfo=utc)  # 7 PM EDT on a meeting day
    assert s.step_dues(countdown_at, d('2026-10-02'), cfg) == {
        'countdown': countdown_at,
        'vote_reminder': datetime(2026, 9, 29, 14, 0, tzinfo=utc),
        'count': datetime(2026, 10, 2, 14, 0, tzinfo=utc)}


def test_no_reminder_on_or_before_the_press_day():
    cfg = Config()
    # Pressed Tue Sep 29 (EDT), count Fri Oct 2: the reminder would be Sep 29.
    countdown_at = datetime(2026, 9, 29, 12, 0, tzinfo=timezone.utc)
    assert list(s.step_dues(countdown_at, d('2026-10-02'), cfg)) == ['countdown', 'count']
    # Late on Sep 28 New York time is already Sep 29 in UTC; it's the local date that counts.
    countdown_at = datetime(2026, 9, 29, 2, 0, tzinfo=timezone.utc)
    assert list(s.step_dues(countdown_at, d('2026-10-02'), cfg)) == ['countdown', 'vote_reminder', 'count']


def test_dst_boundaries():
    cfg = Config()
    utc = timezone.utc
    # DST ends Sun 2026-11-01. Pressed Oct 30 (EDT), T = 2026-11-13: both later steps are EST.
    due = s.step_dues(datetime(2026, 10, 30, 20, 0, tzinfo=utc), d('2026-11-13'), cfg)
    assert due['vote_reminder'] == datetime(2026, 11, 10, 15, 0, tzinfo=utc)
    assert due['count'] == datetime(2026, 11, 13, 15, 0, tzinfo=utc)
    # DST starts Sun 2027-03-14. T = 2027-03-19 (on grid): reminder Mar 16 and count are EDT.
    t = d('2027-03-19')
    assert s.is_grid_date(t, ANCHOR)
    due = s.step_dues(datetime(2027, 3, 5, 20, 0, tzinfo=utc), t, cfg)
    assert due['vote_reminder'] == datetime(2027, 3, 16, 14, 0, tzinfo=utc)
    assert due['count'] == datetime(2027, 3, 19, 14, 0, tzinfo=utc)


def test_local_today_uses_club_timezone():
    cfg = Config()
    # 02:00 UTC on Oct 2 is still Oct 1 in New York
    assert s.local_today(datetime(2026, 10, 2, 2, tzinfo=timezone.utc), cfg) == d('2026-10-01')


def test_fmt_due():
    cfg = Config()
    assert s.fmt_due(d('2026-10-02'), cfg) == 'Friday, October 2 at 10:00 AM EDT'
    assert s.fmt_due(d('2026-11-13'), cfg) == 'Friday, November 13 at 10:00 AM EST'
