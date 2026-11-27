"""Nomination form parsing and duplicate/repeat detection."""
import difflib
import re
import unicodedata
from urllib.parse import urlparse

_ARTICLES = re.compile(r'^(the|a|an)\s+')


def normalize_title(title):
    t = unicodedata.normalize('NFKD', title or '').encode('ascii', 'ignore').decode().lower()
    t = t.replace('&', ' and ')
    t = re.sub(r'[^a-z0-9 ]+', ' ', t)
    t = re.sub(r'\s+', ' ', t).strip()
    return _ARTICLES.sub('', t)


def _main_title(title):
    """Title without a subtitle ('Sapiens: A Brief History' -> 'Sapiens')."""
    return re.split(r'[:(]| - ', title or '', maxsplit=1)[0]


def titles_match(a, b, threshold=0.88):
    na, nb = normalize_title(a), normalize_title(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    ma, mb = normalize_title(_main_title(a)), normalize_title(_main_title(b))
    if ma and mb and ma == mb and min(len(ma), len(mb)) >= 4:
        return True
    return max(difflib.SequenceMatcher(None, na, nb).ratio(),
               difflib.SequenceMatcher(None, ma, mb).ratio() if ma and mb else 0) >= threshold


def find_repeats(conn, club_id, title, exclude_nomination_id=None):
    """Previous books and current nominations whose title looks like `title`."""
    hits = []
    for pb in conn.execute('SELECT number, title FROM previous_books WHERE club_id = ? '
                           'ORDER BY number', (club_id,)):
        if titles_match(title, pb['title']):
            hits.append({'kind': 'previous', 'number': pb['number'], 'title': pb['title']})
    for n in conn.execute("SELECT id, title FROM nominations WHERE club_id = ? AND status = 'active'",
                          (club_id,)):
        if n['id'] != exclude_nomination_id and titles_match(title, n['title']):
            hits.append({'kind': 'nomination', 'id': n['id'], 'title': n['title']})
    return hits


FIELDS = ('title', 'author', 'first_published_year', 'page_count', 'goodreads_url',
          'goodreads_rating', 'goodreads_review_count')


class FormError(ValueError):
    pass


def check_url(url):
    """Returns (url or None, error message or None). Only http(s) links are
    allowed, so a stored link can never run script when clicked."""
    url = (url or '').strip()
    if not url:
        return None, None
    p = urlparse(url)
    if p.scheme not in ('http', 'https') or not p.netloc or len(url) > 500:
        return None, 'Enter a web address starting with https://'
    return url, None


def parse_form(form):
    """Validate the nomination form. Returns (values, errors {field: message})."""
    values, errors = {}, {}
    for f in FIELDS:
        values[f] = (form.get(f) or '').strip()
    if not values['title']:
        errors['title'] = 'Enter a title.'
    elif len(values['title']) > 300:
        errors['title'] = 'That title is too long (300 characters maximum).'
    if len(values['author']) > 200:
        errors['author'] = 'That author name is too long (200 characters maximum).'

    def as_int(field, label, lo, hi):
        v = values[field].replace(',', '')
        if not v:
            values[field] = None
            return
        try:
            n = int(v)
        except ValueError:
            errors[field] = f'{label} must be a whole number.'
            return
        if not lo <= n <= hi:
            errors[field] = f'{label} must be between {lo} and {hi}.'
            return
        values[field] = n

    as_int('first_published_year', 'Year', -3000, 2100)
    as_int('page_count', 'Page count', 1, 100000)
    as_int('goodreads_review_count', 'Number of reviews', 0, 100000000)
    r = values['goodreads_rating']
    if not r:
        values['goodreads_rating'] = None
    else:
        try:
            rv = float(r)
            if not 0 <= rv <= 5:
                raise ValueError
            values['goodreads_rating'] = rv
        except ValueError:
            errors['goodreads_rating'] = 'Rating must be a number from 0 to 5.'
    values['goodreads_url'], err = check_url(values['goodreads_url'])
    if err:
        errors['goodreads_url'] = err
    values['author'] = values['author'] or None
    return values, errors
