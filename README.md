# Tennis Court → Google Calendar Sync

Mirrors tennis-court reservations from a sports-centre website to Google
Calendar, keeping both directions in sync — **create new events, delete
cancelled ones, and never touch the user's other events.**

A small, focused demo I wrote to show the **core sync algorithm** for a
tennis-court ↔ Google Calendar integration. It runs with **zero
dependencies** and **zero setup**: clone and run.

```bash
git clone https://github.com/yuwenbin860/tennis-calendar-sync.git
cd tennis-calendar-sync
python tennis_sync.py
```

Output walks through four scenarios: initial sync → re-sync with no
duplicates → cancellation auto-delete → proof that unrelated personal
events are never touched.

---

## The one idea that does three jobs

Every event this tool creates is tagged with a Google Calendar
**private `extendedProperty`**:

```python
extendedProperties = {
    "private": {"app": "tennis_sync", "rid": "<hash>"}
}
```

`rid` is a stable hash of the booking's defining fields (date + start +
duration + court + location). **Same booking → same `rid`, forever.**
That single tag gives us three guarantees at once:

| Job | How the same tag does it |
|---|---|
| **Prevent duplicates** | Before inserting, list events filtered by `app=tennis_sync`; skip if the booking's `rid` is already there. The calendar itself is the source of truth — no local DB needed. |
| **Detect cancellations** | Each run: `website_rids` (from scraping) and `calendar_rids` (owned events). Events in calendar but not on website = cancelled → delete them. Pure set difference. |
| **Ownership isolation** | The `app=tennis_sync` filter means the script only ever sees events it created. Your personal calendar is invisible to it — it cannot create, modify, or delete anything else. |

The whole sync engine is **two set differences per run**. That's it.

```
to_create = website_rids  -  calendar_rids   # new bookings
to_delete = calendar_rids  -  website_rids   # cancelled bookings
```

---

## How a reservation is matched to a calendar event

A reservation's identity is the **hash of its semantic fields**:

```
rid = sha1(date | start_hour | duration_hr | court | location)[:12]
```

This is deliberately **not** the website's row ID or DOM position, which
change if the site is redesigned. If the same booking appears on the
website in any order or markup, it produces the same `rid`, so the event
is recognised as "already exists" and never duplicated. When the booking
vanishes from the website, its `rid` vanishes with it, and the
set-difference flags the event for deletion.

---

## Architecture

```
tennis_sync.py
├── Reservation        dataclass; fields + rid hash + start/end/summary
├── CalendarClient     ABC: list_owned_events / insert / delete
├── MockCalendarClient in-memory backend (used by the demo)
├── GoogleCalendarClient  <-- the REAL client, shown for reference
├── TennisCalendarSync the engine: fetch → 2 set diffs → create/delete
└── MockWebsite        stands in for the Playwright scraper
```

`GoogleCalendarClient` shows the **actual** `googleapiclient` calls with
the `extendedProperties` tagging, `privateExtendedProperty` filter, and
insert/delete logic. It is not exercised by the demo (no OAuth needed
to run it) but it is complete and ready to wire in for real.

---

## Wiring it up for real

For a live deployment you'd swap the two mocks for real backends:

```python
# 1. Real calendar (OAuth user creds, the standard for personal Gmail)
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

creds = InstalledAppFlow.from_client_secrets_file(
    "client_secret.json",
    ["https://www.googleapis.com/auth/calendar.events"],
).run_local_server(port=0)
cal = GoogleCalendarClient(creds)

# 2. Real website (Playwright headless)
def fetch_reservations():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        # login, navigate to reservations page, parse rows -> [Reservation, ...]

sync = TennisCalendarSync(fetch_reservations, cal)
```

Then schedule it:

```cron
# every 30 minutes
*/30 * * * * /path/to/venv/bin/python /path/to/tennis_sync.py
```

Credentials (`client_secret.json`, tokens) stay out of git via `.gitignore`
and are loaded from environment / local files at runtime only.

---

## Why this design

- **No local database required.** The calendar is the system of record;
  re-syncing from scratch never duplicates. A small local JSON cache can
  be added as a fallback for API flakiness, but it is not the source of
  truth.
- **One tag, three guarantees.** Dedup, cancellation, and ownership all
  fall out of the same `extendedProperties` mechanism — no bookkeeping to
  drift out of sync.
- **Scraper decoupled.** The engine only needs a `() -> list[Reservation]`
  function, so the website-extraction layer (Playwright / requests) can be
  swapped without touching sync logic.

## License

MIT
