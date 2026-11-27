# bookclub

A small web app that runs a book club through its Discord server: members nominate books, rank them on a ranked-choice ballot, and the app counts the votes and posts the results to Discord on a schedule. Members log in with their Discord accounts.

Built with Flask and SQLite. It's designed for cheap cPanel shared hosting (Passenger + a cron job), but runs on any WSGI host.

## What it does

- **Log in with Discord.** Only members of your Discord server can log in. On first login, each person picks their name from the member list (or adds themself).
- **Nominations, at any time.** Search Open Library to fill in the title, author and page count, or enter a book by hand. Nominators can edit or withdraw their own books.
- **Ranked-choice voting.** Ballots rank nominations, and ties are allowed (`A B/D C`). Votes are counted with [Ranked Pairs](https://en.wikipedia.org/wiki/Ranked_pairs), using a Python 3 port of Andrew Plotkin's [`rpvote`](http://eblong.com/zarf/rpvote.html). Live standings and every past round's full results are public.
- **A countdown to the count.** Any member can start a 1–14 day countdown. The app pings `@everyone` in #announcements, sends a reminder before the end, then counts the votes, announces the winner and opens a new round. Books that nobody ranked are dropped from the next round. Tied first places are broken by a published random seed, so anyone can check the result.
- **Reading assignments.** Any member can post how much to read for the next meeting. Whoever posts it leads that meeting, and admins can name anyone as leader. The assignment goes to #planning, and the day before each meeting the app reminds #planning and tags the leader. Ticking "this is the last section" starts the countdown so the votes are counted at the final meeting.
- **A meeting calendar.** Meetings fall every 14 days from a fixed start date, and admins can skip dates.
- **Admin tools.** Count now, undo the last count, cancel a countdown, edit any ballot or nomination, manage members, and send test webhook messages. A `/setup-check` page checks the whole configuration, including Discord credentials, webhooks and cron, and explains how to fix each problem.

## Project layout

```
app/                 the Flask application
  views.py           public pages and member actions
  admin.py           admin page and actions
  auth.py            Discord OAuth login, CSRF, member/admin checks
  voting.py          ballots and standings
  counting.py        the count and "undo last count"
  rpvote.py          Python 3 port of rpvote (Ranked Pairs)
  schedule.py        meeting grid and step times
  cron.py            scheduled work              (python -m app.cron)
  messages.py        every Discord message template: edit the wording here
  import_sheet.py    one-time import from CSVs    (python -m app.import_sheet)
  setup_check.py     the /setup-check page
  templates/, static/
data/                anonymized sample CSVs and the original Python 2 rpvote.py
docs/DEPLOY.md       full deployment and operations guide
passenger_wsgi.py    WSGI entry point (exposes `application`)
tests/               pytest suite
```

## Running it locally

Requires Python 3.9 or newer.

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q                       # Discord and Open Library are mocked

cp .env.example .env                                # then fill it in (see below)
DATABASE_PATH=/tmp/dev.db .venv/bin/python -m app.import_sheet
DATABASE_PATH=/tmp/dev.db .venv/bin/flask --app passenger_wsgi run
```

Logging in needs a real Discord application. Create one at <https://discord.com/developers/applications> and add `http://localhost:5000/auth/callback` as an OAuth2 redirect. Then set `BASE_URL=http://localhost:5000` and the `DISCORD_*` values in `.env`. All the settings are listed in [`.env.example`](.env.example) and explained in [docs/DEPLOY.md](docs/DEPLOY.md#6-the-env-file).

## Deploying

[docs/DEPLOY.md](docs/DEPLOY.md) covers every step: creating the Discord application and webhooks, setting up cPanel's Python app, SSL, the `.env` file, the import, the cron job, and checking that `@everyone` pings work. It also covers day-to-day operations: how the schedule works, the admin buttons, and how to recover from a bad count.

Never commit or upload `.env` or the SQLite database. The database holds the club's entire state. Back it up by copying that one file.

## License

[MIT](LICENSE)
