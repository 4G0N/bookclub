"""Entry point for cPanel "Setup Python App" (Phusion Passenger)."""
import html
import os
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    from app import create_app
    application = create_app()
except Exception as exc:  # show a readable page instead of Passenger's generic error
    _message = f'{type(exc).__name__}: {exc}'
    _trace = traceback.format_exc()
    print(_trace, file=sys.stderr)

    def application(environ, start_response):
        body = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Site failed to start</title>
<style>body{{font:1rem/1.5 system-ui,sans-serif;max-width:50rem;margin:2rem auto;padding:0 1rem}}
pre{{white-space:pre-wrap;background:#f4f4f4;padding:1rem;overflow-x:auto}}</style></head><body>
<main><h1>The book club site failed to start</h1>
<p><strong>{html.escape(_message)}</strong></p>
<h2>Common causes</h2><ul>
<li>A value in <code>.env</code> is malformed (the message above names it).</li>
<li>Packages aren't installed: Setup Python App, then Run Pip Install for <code>requirements.txt</code>.</li>
<li>The Python version is older than 3.9: pick a newer one in Setup Python App.</li>
<li>After any fix, click <strong>Restart</strong> in Setup Python App.</li></ul>
<details><summary>Technical details</summary><pre>{html.escape(_trace)}</pre></details></main></body></html>"""
        start_response('500 Internal Server Error', [('Content-Type', 'text/html; charset=utf-8')])
        return [body.encode('utf-8')]
