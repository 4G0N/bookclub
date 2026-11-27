"""Configuration, read from environment variables and an optional .env file."""
import os
from dataclasses import dataclass, field
from datetime import date, time
from zoneinfo import ZoneInfo

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class ConfigError(ValueError):
    pass


def dotenv_path():
    return os.path.join(PROJECT_ROOT, '.env')


def load_dotenv(path=None):
    """Minimal .env loader: KEY=VALUE lines; real env vars take precedence."""
    path = path or dotenv_path()
    if not os.path.exists(path):
        return
    with open(path, encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            key, _, value = line.partition('=')
            key = key.strip()
            if key.startswith('export '):
                key = key[len('export '):].strip()
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in '"\'':
                value = value[1:-1]
            os.environ.setdefault(key, value)


@dataclass
class Config:
    base_url: str = 'http://localhost:5000'
    secret_key: str = 'dev-insecure-secret'
    database_path: str = ''
    discord_client_id: str = ''
    discord_client_secret: str = ''
    discord_guild_id: str = ''
    discord_webhook_url: str = ''
    discord_planning_webhook_url: str = ''
    admin_discord_ids: frozenset = field(default_factory=frozenset)
    club_id: int = 1
    club_name: str = 'Book Club'
    timezone: ZoneInfo = field(default_factory=lambda: ZoneInfo('America/New_York'))
    post_time: time = time(10, 0)
    meeting_anchor: date = date(2026, 10, 2)
    user_agent: str = 'BookClubVotingApp/1.0'

    @property
    def secure_cookies(self):
        return self.base_url.startswith('https://')

    @classmethod
    def from_env(cls, load_env_file=True):
        if load_env_file:
            load_dotenv()
        env = os.environ.get

        def parse(name, default, fn, expected):
            raw = (env(name) or default).strip()
            try:
                return fn(raw)
            except Exception:
                raise ConfigError(f'{name} should be {expected}, but it is {raw!r}. '
                                  f'Fix it in .env, then click Restart in Setup Python App.') from None

        def parse_time(raw):
            hh, mm = raw.split(':')
            return time(int(hh), int(mm))
        default_db = os.path.join(os.path.expanduser('~'), 'bookclub-data', 'bookclub.db')
        base_url = (env('BASE_URL') or 'http://localhost:5000').rstrip('/')
        return cls(
            base_url=base_url,
            secret_key=env('SECRET_KEY') or 'dev-insecure-secret',
            database_path=env('DATABASE_PATH') or default_db,
            discord_client_id=env('DISCORD_CLIENT_ID', ''),
            discord_client_secret=env('DISCORD_CLIENT_SECRET', ''),
            discord_guild_id=env('DISCORD_GUILD_ID', ''),
            discord_webhook_url=env('DISCORD_WEBHOOK_URL', ''),
            discord_planning_webhook_url=env('DISCORD_PLANNING_WEBHOOK_URL', ''),
            admin_discord_ids=frozenset(
                x.strip() for x in (env('ADMIN_DISCORD_IDS') or '').split(',') if x.strip()),
            club_id=parse('CLUB_ID', '1', int, 'a whole number such as 1'),
            club_name=env('CLUB_NAME') or 'Book Club',
            timezone=parse('CLUB_TIMEZONE', 'America/New_York', ZoneInfo,
                           'a timezone name such as America/New_York'),
            post_time=parse('POST_TIME', '10:00', parse_time, 'a 24-hour time such as 10:00'),
            meeting_anchor=parse('MEETING_ANCHOR', '2026-10-02', date.fromisoformat,
                                 'a date such as 2026-10-02'),
            user_agent=env('USER_AGENT') or f'BookClubVotingApp/1.0 (+{base_url})',
        )
