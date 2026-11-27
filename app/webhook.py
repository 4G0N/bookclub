"""Outbound Discord webhook. The URL is a secret: never log it in full."""
import logging
import re

from . import http

log = logging.getLogger(__name__)


class WebhookError(Exception):
    pass


def redact(url):
    """https://discord.com/api/webhooks/123456/abcdef... -> .../webhooks/123456/****"""
    return re.sub(r'(/webhooks/\d+/)[^/?]+', r'\1****', url or '')


def allowed_mentions(everyone=False, users=()):
    return {'parse': ['everyone'] if everyone else [], 'users': sorted(set(users))[:100]}


def send(cfg, content, mentions, url=None):
    """POST one message. Raises WebhookError on any failure.

    `url` is the webhook to post to; the default is the #announcements one."""
    base = url or cfg.discord_webhook_url
    if not base:
        raise WebhookError('DISCORD_WEBHOOK_URL is not configured')
    url = base + ('&' if '?' in base else '?') + 'wait=true'
    try:
        http.request_json('POST', url, json_body={'content': content, 'allowed_mentions': mentions},
                          headers={'User-Agent': cfg.user_agent}, timeout=10)
    except http.HTTPError as e:
        msg = f'webhook {redact(base)} returned HTTP {e.status}'
        log.error(msg)
        raise WebhookError(msg) from None
    except OSError as e:
        msg = f'webhook {redact(base)} failed: {type(e).__name__}'
        log.error(msg)
        raise WebhookError(msg) from None
