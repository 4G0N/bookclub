"""Tiny JSON-over-HTTP helper built on urllib (no extra dependencies)."""
import json
import urllib.error
import urllib.parse
import urllib.request


class HTTPError(Exception):
    def __init__(self, status, body):
        super().__init__(f'HTTP {status}')
        self.status = status
        self.body = body


def request_json(method, url, *, json_body=None, form=None, headers=None, timeout=10):
    """Returns (status, parsed JSON or None). Raises HTTPError on 4xx/5xx and
    OSError (incl. URLError, timeouts) on network failure."""
    headers = dict(headers or {})
    data = None
    if json_body is not None:
        data = json.dumps(json_body).encode()
        headers['Content-Type'] = 'application/json'
    elif form is not None:
        data = urllib.parse.urlencode(form).encode()
        headers['Content-Type'] = 'application/x-www-form-urlencoded'
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read()
            status = resp.status
    except urllib.error.HTTPError as e:
        raise HTTPError(e.code, e.read()[:500]) from None
    try:
        return status, (json.loads(body) if body else None)
    except ValueError:
        return status, None
