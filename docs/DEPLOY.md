# Deploying and running the site

This guide sets the app up on cPanel shared hosting ("Setup Python App", which runs it under Passenger), with a Discord server for logins and announcements. Replace `bookclub.example.com` with your own address and `USER` with your cPanel username throughout. Any other WSGI host works too: point it at `passenger_wsgi.py:application` and run `python -m app.cron` every 15 minutes.

## 1. Create the Discord application (for login)

1. Go to <https://discord.com/developers/applications> → **New Application**. Name it something like "Book Club Site".
2. **OAuth2** page (left sidebar):
   - Copy the **Client ID**. This is `DISCORD_CLIENT_ID`.
   - Click **Reset Secret** and copy it. This is `DISCORD_CLIENT_SECRET`. Keep it private.
   - Under **Redirects**, add exactly: `https://bookclub.example.com/auth/callback` (your `BASE_URL` + `/auth/callback`) and save.
3. You do **not** need a bot user, and you don't need the OAuth2 URL Generator: the site builds its own login link. It asks for the scopes `identify` and `guilds.members.read`, which let it check that a user is in the server.
   The first time someone logs in, Discord shows an "Authorize" screen. After that, logins skip it.

## 2. Create the #announcements webhook

You need the **Manage Webhooks** permission (server owners and admins have it).

1. In Discord, hover over **#announcements** → gear icon (**Edit Channel**) → **Integrations** → **Webhooks** → **New Webhook** (the button may say **Create Webhook** if the channel has none yet).
   You can also go to **Server Settings → Integrations → Webhooks**. If you do, make sure the webhook's **Channel** dropdown says **#announcements**, because it defaults to a different channel.
2. Name it (e.g. "Book Club"), optionally give it an avatar, click **Save Changes**, then **Copy Webhook URL**. This is `DISCORD_WEBHOOK_URL`.
3. Do the same in **#planning** and copy that webhook's URL. This is `DISCORD_PLANNING_WEBHOOK_URL`; reading assignments are posted there (no ping). If it's left empty, assignments are saved but not posted.
4. Treat the URLs like passwords: anyone who has it can post in the channel, including `@everyone` pings. Don't paste it in chat. The app never displays it in full. If it leaks, delete the webhook, make a new one and update `.env`.
4. The app controls pings itself: it sends Discord's `allowed_mentions` field on every message, so only the voting-open and count announcements can ping @everyone. Step 9 checks that the ping actually arrives.

## 3. Find the guild ID and admin user IDs

1. In Discord: **User Settings** (gear icon at the bottom left) → **Advanced** → turn on **Developer Mode**.
2. Right-click the server icon in the server list → **Copy Server ID**. This is `DISCORD_GUILD_ID`.
3. Right-click each admin's name or avatar → **Copy User ID**. Join them with commas for `ADMIN_DISCORD_IDS` (e.g. `123456789012345678,234567890123456789`).
   IDs are 17–20 digit numbers. On mobile, long-press instead of right-clicking.

## 4. Subdomain and SSL (cPanel)

1. cPanel → **Domains** (or **Subdomains**) → create `bookclub.example.com`. Let cPanel pick the document root (e.g. `~/bookclub.example.com`). The app code does **not** go there.
2. cPanel → **SSL/TLS Status** → select the new subdomain → **Run AutoSSL**. Wait until it shows a valid certificate, then open `https://bookclub.example.com` to check. (If AutoSSL isn't offered, ask your host to issue the certificate.)
3. The app sets `Secure` cookies whenever `BASE_URL` starts with `https://`, so logins only work over HTTPS.

## 5. Upload the code and set up the Python app

1. Upload this folder (without `.venv/`, `.env` and `*.db`) to your home directory, e.g. `~/bookclub`, using cPanel **File Manager** (upload a zip, then Extract) or `git`/`scp` if you have SSH. **Don't** put it inside `public_html` or the subdomain's document root.
2. cPanel → **Setup Python App** → **Create Application**:
   - **Python version:** **3.11** (3.9–3.11 all work). Avoid 3.12 and newer unless you know the server runs Passenger 6.0.19 or later: older Passenger can't start Python 3.12+ apps, and you get "Web application could not be started". If you change the version later, click **Run Pip Install** again (each version has its own virtualenv) and update the version number in the cron line.
   - **Application root:** `bookclub` (the folder from step 1).
   - **Application URL:** `bookclub.example.com`.
   - **Application startup file:** `passenger_wsgi.py`.
   - **Application Entry point:** `application`.
   - Click **Create**.
3. At the top of that page cPanel shows a command like
   `source /home/USER/virtualenv/bookclub/3.11/bin/activate && cd /home/USER/bookclub`.
   Note the virtualenv path. You need it for the cron line.
4. On the same page, under **Configuration files**, enter `requirements.txt` → **Add** → **Run Pip Install**. (Or, over SSH: activate the virtualenv, then run `pip install -r requirements.txt`.)

## 6. The `.env` file

Create `~/bookclub/.env` (File Manager → New File) from `.env.example`:

```
BASE_URL=https://bookclub.example.com
SECRET_KEY=<long random string>
DATABASE_PATH=/home/USER/bookclub-data/bookclub.db
DISCORD_CLIENT_ID=...
DISCORD_CLIENT_SECRET=...
DISCORD_GUILD_ID=...
DISCORD_WEBHOOK_URL=https://discord.com/api/webhooks/...
DISCORD_PLANNING_WEBHOOK_URL=https://discord.com/api/webhooks/...
ADMIN_DISCORD_IDS=123...,456...
CLUB_TIMEZONE=America/New_York
POST_TIME=10:00
MEETING_ANCHOR=2026-10-02
CLUB_NAME=Book Club
```

- Generate `SECRET_KEY` with `python3 -c "import secrets; print(secrets.token_hex(32))"`. Any 64 random characters will also do.
- `DATABASE_PATH` must be **outside** any web-served folder. The default (if unset) is `~/bookclub-data/bookclub.db`. The folder is created automatically.
- In File Manager, set the file's permissions to **600**.
- Real environment variables (e.g. ones set in the Setup Python App page) override `.env`.

Then click **Restart** on the Setup Python App page. Visiting the site should now show the home page.

## 7. Run the import (once)

The import loads the club's history from two CSVs in `data/` (previous books, and the nominations/ballots sheet) and creates the first voting round, so it's needed even for a new club. The files there are anonymized samples: replace them with your own exports, keeping the same columns. In a terminal (cPanel **Terminal**, or SSH), activate the virtualenv using the command from step 5.3, then run:

```
python -m app.import_sheet --current-book "Title of the book we're reading now"
```

- `--current-book` is optional. Without it, messages say "our current book".
- With the sample CSVs it prints a summary: 66 previous books (next number is #67), 16 placeholder members, 13 nominations (A–M) and 5 ballots. It also reports any invalid ballots, and the final line must be **`Current leader: J (The Way of Judo) with 12 wins, 0 losses, 0 unresolved.`**
- It refuses to run a second time. To redo it, delete the database file and run it again.
- If a nominator doesn't match a member name, it stops with an error and writes nothing. Fix the CSV or the `ALIASES` map in `app/import_sheet.py`.

## Checking your work: the setup-check page

Open **`https://bookclub.example.com/setup-check`** at any point after step 5. It checks everything it can and explains how to fix each problem:

- **App (step 5):** the Python version, that the app folder isn't inside `public_html`, and that the packages are installed.
- **`.env` (step 6):** that the file exists with permissions 600, and that every value is in the right format. For example, it catches a guild ID pasted where a user ID should be, a truncated webhook URL, `http://` in BASE_URL, or BASE_URL not matching the address you opened the page at.
- **Discord (steps 1–3):** it asks Discord whether the client ID and secret are valid, and whether the webhook exists and belongs to your server. It only reads; it never posts. It also shows the exact redirect URI you need in the Developer Portal, because Discord can't be asked about that.
- **Database (step 7):** that the file exists and is writable, that the import is present, and the current round, count date and leader.
- **Cron (step 8):** when the cron job last ran, and any recent errors in `cron.log`.
- **Login and ping test (step 9):** whether an admin has logged in, and whether the @everyone test has been sent.

"Not done yet" just means a later step. Anyone can open the page until an admin logs in and claims a name; after that it's admin-only (there's a link on the Admin page). Secret values are never shown.

If the site can't start at all (for example, a malformed value in `.env`), every page shows **"The book club site failed to start"**, with the reason and common fixes.

## 8. The cron job

cPanel → **Cron Jobs** → add a job with the common setting **Once Per Fifteen Minutes** (`*/15 * * * *`) and this command (use your username and the virtualenv path from step 5.3):

```
cd /home/USER/bookclub && /home/USER/virtualenv/bookclub/3.11/bin/python -m app.cron >> /home/USER/bookclub-data/cron.log 2>&1
```

- It loads `.env` itself. It's safe to run any number of times: nothing is posted twice.
- If a post fails (e.g. Discord is down), it's logged and retried on the next run.
- Check `~/bookclub-data/cron.log` after the first run. It should be empty or contain only INFO lines.
- The Admin page also has **Run scheduled tasks now**, which does the same thing.

## 9. Check that @everyone actually pings

1. Log in on the site (you'll see "Which of these is you?": pick your imported name).
2. Open **Admin → Webhook**. Leave the text as is, tick **Ping @everyone** and click **Send message to #announcements**.
3. In Discord, check that the message appears **and** that `@everyone` shows as a highlighted mention that notifies people. Ask someone else to confirm: your own notification settings may hide it, e.g. **Suppress @everyone and @here** in the server's notification settings.
   If it shows up as plain text, check that the message was posted in the right channel. Then check #announcements → Edit Channel → **Permissions** → **@everyone** role → **Mention @everyone, @here, and All Roles**. Discord doesn't document whether this permission affects webhooks. Allowing it for the @everyone role in that channel is harmless because only the webhook can post there. Then send the test again.
   If you'd rather not ping everyone just to test, do the test in a private test channel with its own webhook first, then switch `DISCORD_WEBHOOK_URL` to the real one.

## 10. Final checks

- `/setup-check` shows no problems, and nothing marked "Not done yet".
- Admin → **Scheduled posts** shows the upcoming steps with the times you expect.
- Ask members to log in and claim their names.

---

## Operations

### How the schedule works

Meetings fall every other Friday on a grid anchored at `MEETING_ANCHOR`. **Voting is always open**: ballots go into the current round at any time, and nominations are always open too.

When it's time to pick the next book, any logged-in member presses **Start the countdown** on the home page and picks how long it runs: 1 to 14 days (default 7). The app stores the time of the press (`countdown_at`), who pressed it, and the count date **T** = the press date + that many days (`count_on`). Skipping meetings doesn't move T. While a countdown is running the button is hidden; only an admin can cancel it (Admin → Cancel the countdown).

The usual way to start it is the **"This is the last section"** checkbox on the reading-assignment form. Whoever saves the assignment for the final section ticks it, and the countdown ends at the meeting that assignment is for (the next meeting after today, POST_TIME), so the winner is announced on the day of the final meeting. The button is there for when nobody ticks the box.

| Step | When | Posts |
|---|---|---|
| `countdown` | right after the press | "The countdown has started: remember to nominate and vote!", with T; @everyone |
| `vote_reminder` | T−3d | reminder; pings active non-voters if fewer than 4 ballots. Left out when T−3d is on or before the press day. |
| `count` | T | counts, records, prunes, announces (@everyone), starts a new round |
| `nudge` | day after the count | pings the winner's nominator if no reading assignment has been entered |
| `meeting_reminder` | day before every meeting, POST_TIME | in #planning: "Meeting tomorrow to cover … led by @facilitator" (tags only the facilitator). If no assignment was saved since the previous meeting, it says so instead. Needs `DISCORD_PLANNING_WEBHOOK_URL`. |

Any logged-in member can save the reading assignment on the home page. Whoever saves it leads that meeting (the facilitator); only an admin can name someone else as the leader (it defaults to the nominator). The assignment is posted in **#planning** without a ping. The post names who leads that meeting. They save a new one for each section of the book. Saving the same text and leader again doesn't post it again; if a post fails, pressing Save again retries it.

- **Catch-up:** if several steps are overdue at once, only the latest one is posted, with wording that covers the missed ones. The others show as *skipped (catch-up)*.
- The button posts the `countdown` announcement straight away. If that post fails, the countdown still stands and cron retries the post.

### Admin buttons

- **Skip / Unskip** (calendar): remove or restore a meeting date. The grid never shifts. This affects the #planning meeting reminders, not the vote count.
- **Cancel the countdown**: cancels the countdown started from the home page. Ballots are kept. If anything had been posted, the next cron run posts "Never mind, the countdown is cancelled; the votes won't be counted yet." Pressing the home-page button again later restarts the sequence.
- **Scheduled posts** table: the time and status of every step (pending / sent / skipped / failed (will retry)), with the exact message text.
- **Run scheduled tasks now**: runs the cron job immediately.
- **Count now** (tick the box first): counts immediately, the same way as the scheduled count, then posts the result.
- **Undo last count**: see below.
- **Webhook**: sends a test or custom message, optionally with @everyone.
- **Nominations**: admins can edit or remove any nomination from the Nominations page.
- **Ballots**: edit anyone's ballot (`/vote?member=ID`) or delete it.
- **Members**: **Unlink** a Discord account from a name (that person will see "Which of these is you?" again), **Assign** a Discord user ID to a name directly, or **Rename**.

### Rules worth knowing

- Ties for first are broken with `random.Random(seed).choice(sorted(tied_ids))`, where the seed comes from `secrets.randbits(64)`. The seed and the tied books are shown in the announcement and on the round's results page, so anyone can check it.
- **Zero ballots:** a random nomination wins (with a recorded seed), and **nothing is pruned**. Pruning "books on no ballot" would otherwise delete every nomination.
- **Pruning** happens at every count with at least one ballot. Any nomination that is on nobody's ballot is removed, including one added an hour before the count.
- A ballot that mentions a book withdrawn later still counts; the withdrawn book is just ignored.

### If a count went wrong

**Easy case: nobody has voted in the new round yet.** Use Admin → **Undo last count**. It:
- reopens the counted round with its countdown restored,
- makes the winner and the pruned books active nominations again,
- deletes the new previous-books entry and the new, empty round.

It does **not** delete the Discord announcement, and it does **not** recount by itself. Fix the problem (e.g. edit a ballot), then press **Count now**. Post a short note in Discord yourself using the Webhook box.

**Manual recovery** (if undo refuses). Stop cron first (disable the cron job), then back up the database: `cp bookclub.db bookclub.db.bak`. Open it with `sqlite3 ~/bookclub-data/bookclub.db` and run:

```sql
-- find the rounds
SELECT id, number, status, winner_nomination_id, previous_book_id FROM rounds ORDER BY number;
-- say the bad count was round id 5 (number 5) and the new round is id 6
BEGIN;
-- move any ballots already cast in the new round back to the old round (or delete them)
UPDATE ballots SET round_id = 5 WHERE round_id = 6
  AND member_id NOT IN (SELECT member_id FROM ballots WHERE round_id = 5);
DELETE FROM ballots WHERE round_id = 6;
DELETE FROM step_log WHERE round_id = 6;
DELETE FROM rounds WHERE id = 6;
UPDATE nominations SET status = 'active', removed_at = NULL, removed_round_id = NULL
  WHERE removed_round_id = 5 AND status IN ('won', 'pruned');
DELETE FROM previous_books WHERE id = (SELECT previous_book_id FROM rounds WHERE id = 5);
DELETE FROM step_log WHERE round_id = 5 AND step = 'nudge';
UPDATE step_log SET status = 'skipped', note = 'count undone' WHERE round_id = 5 AND step = 'count' AND status = 'pending';
UPDATE rounds SET status = 'open', counted_at = NULL,
  countdown_at = count_countdown_at, nudge_due_at = NULL, winner_nomination_id = NULL,
  previous_book_id = NULL, result_json = NULL, margins_text = NULL, outrankings_text = NULL,
  tally_text = NULL, rpvote_text = NULL WHERE id = 5;
COMMIT;
```

Then re-enable cron and use **Count now**.

**If an announcement never posted,** the count is still saved. The message waits in `step_log` with status `pending`, and every cron run retries it. The Scheduled posts table shows "sending (retrying)" and the error.

**Backups:** the entire state is the one SQLite file. Copy it (for example with a daily cron job: `cp bookclub.db backups/bookclub-$(date +%F).db`).
