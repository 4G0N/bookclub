"""Discord message templates. Edit the wording here.

Placeholders are filled with str.format. {site} is BASE_URL. User-supplied
text (titles, names) is escaped for Discord markdown before it is inserted.
"""

# Posted when a member presses "Start the countdown".
COUNTDOWN = (
    "@everyone The countdown has started: remember to nominate and vote! {site} "
    "The votes are counted {t_date}. You can also copy your last ballot with one click. "
    "To hear more about the nominations, scroll up through #nominations.")

VOTE_REMINDER = "Remember to vote! {n_ballots} so far. {site} {mentions}"

# vote_reminder when the countdown announcement was missed (catch-up).
VOTE_REMINDER_CATCHUP = (
    "@everyone The countdown has started: remember to nominate and vote! {site} "
    "The votes are counted {t_date}. {n_ballots} so far. You can also copy your last ballot "
    "with one click. {mentions}")

COUNT = (
    "@everyone The winner is **{title}**{by_author}{goodreads}! {nominator_mention} should "
    "let us know how much to read within the next day. Full results: {results_url}"
    "{tie_line}{pruned_line}")

COUNT_ZERO_BALLOTS = (
    "@everyone None of you voted! Shame on you! As punishment, here's your random book: "
    "**{title}**{by_author}{goodreads}! {nominator_mention} should let us know how much to "
    "read within the next day. Full results: {results_url}{pruned_line}")

COUNT_NO_NOMINATIONS = (
    "@everyone It's counting day, but there are no nominations, so there's no winner. "
    "Please nominate at {site}!")

TIE_LINE = "\nIt was a tie between {tied}, so I picked one at random (seed `{seed}`)."

PRUNED_LINE = (
    "\nThese nominations weren't on anyone's ballot, so they've been removed: {items}. "
    "You're welcome to nominate them again.")

NUDGE = ("{nominator_mention}, how much should we read of **{title}** for the first "
         "meeting? Enter it at {site}.")

# Posted to #planning when the reading assignment is saved.
ASSIGNMENT = "Reading for **{title}**, for our meeting on {meeting_date}, led by {facilitator}: {assignment}"

# Posted to #planning the day before each meeting.
MEETING_REMINDER = "Meeting tomorrow to cover {assignment} led by {facilitator}"

# The same, when nothing new was saved since the previous meeting.
MEETING_REMINDER_NO_ASSIGNMENT = (
    "Meeting tomorrow led by {facilitator}. No reading assignment has been entered yet: {site}")

CANCEL = "Never mind, the countdown is cancelled; the votes won't be counted yet."

TEST = "Test message from the book club site ({site}). If you can read this, the webhook works."


DISCORD_LIMIT = 2000


def escape_md(text):
    text = text or ''
    for ch in '\\*_~`|>[]':
        text = text.replace(ch, '\\' + ch)
    return text.replace('@', '@​')


def mention(discord_id, name):
    return f'<@{discord_id}>' if discord_id else escape_md(name or 'someone')


def current_book_phrase(title):
    return f'**{escape_md(title)}**' if title else 'our current book'


def plural(n, word):
    return f'{n} {word}' if n == 1 else f'{n} {word}s'


def truncate(text):
    if len(text) <= DISCORD_LIMIT:
        return text
    return text[:DISCORD_LIMIT - 1] + '…'
