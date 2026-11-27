"""Open Library search, used to prefill the nomination form."""
import logging
import urllib.parse

from . import http

log = logging.getLogger(__name__)

SEARCH_URL = 'https://openlibrary.org/search.json'
FIELDS = 'key,title,author_name,first_publish_year,number_of_pages_median,id_goodreads'
TIMEOUT = 5


def goodreads_url(goodreads_id):
    return f'https://www.goodreads.com/book/show/{goodreads_id}' if goodreads_id else None


def search(query, user_agent, limit=5):
    """Returns a list of result dicts, or None if Open Library is unavailable."""
    url = SEARCH_URL + '?' + urllib.parse.urlencode({'q': query, 'fields': FIELDS, 'limit': limit})
    try:
        _, data = http.request_json('GET', url, headers={'User-Agent': user_agent,
                                                         'Accept': 'application/json'},
                                    timeout=TIMEOUT)
    except (http.HTTPError, OSError) as e:
        log.warning('Open Library search failed: %s', e)
        return None
    results = []
    for doc in (data or {}).get('docs', [])[:limit]:
        if not isinstance(doc, dict) or not doc.get('title'):
            continue
        gr_ids = doc.get('id_goodreads') or []
        pages = doc.get('number_of_pages_median')
        year = doc.get('first_publish_year')
        results.append({
            'title': str(doc['title']),
            'author': ', '.join(str(a) for a in (doc.get('author_name') or [])[:3]),
            'first_published_year': year if isinstance(year, int) else None,
            'page_count': pages if isinstance(pages, int) else None,
            'goodreads_url': goodreads_url(str(gr_ids[0])) if gr_ids else None,
            'openlibrary_key': doc.get('key'),
        })
    return results
