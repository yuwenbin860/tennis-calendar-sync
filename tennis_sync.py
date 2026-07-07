"""
Tennis Court -> Google Calendar Sync (runnable demo)

Mirrors tennis-court reservations from a sports-centre website to Google
Calendar, keeping both directions (create AND delete) in sync, and never
touching the user's other calendar events.

Run with zero dependencies:
    python tennis_sync.py

The demo uses in-memory mocks for both the website and the calendar, so it
runs instantly with no OAuth setup. The real GoogleCalendarClient (showing
the actual Calendar API calls + extendedProperties tagging) is included
below for reference.
"""
from __future__ import annotations

import hashlib
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timedelta

APP_TAG = "tennis_sync"  # how we stamp "this event was created by us"


# --------------------------------------------------------------------------- #
# 1. Data model
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Reservation:
    """One booking read from the sports-centre website."""
    date: str         # "2026-07-12"
    start_hour: int   # 18 (24h)
    duration_hr: int  # 1
    court: str        # "Court 3"
    location: str     # "City Sports Centre"

    @property
    def rid(self) -> str:
        """Stable id = hash of the fields that define a unique booking.

        Same booking -> same rid, forever. This is the join key between
        website and calendar, and what makes dedup + cancel detection a
        single set operation.
        """
        raw = f"{self.date}|{self.start_hour}|{self.duration_hr}|{self.court}|{self.location}"
        return hashlib.sha1(raw.encode()).hexdigest()[:12]

    @property
    def start(self) -> datetime:
        return datetime.fromisoformat(self.date).replace(hour=self.start_hour)

    @property
    def end(self) -> datetime:
        return self.start + timedelta(hours=self.duration_hr)

    @property
    def summary(self) -> str:
        return f"Tennis - {self.court}"


@dataclass
class CalendarEvent:
    """A calendar event we know about."""
    event_id: str   # calendar's own id
    rid: str        # our app tag, mirrored back from extendedProperties
    summary: str


# --------------------------------------------------------------------------- #
# 2. Calendar client - abstract + mock + real
# --------------------------------------------------------------------------- #
class CalendarClient(ABC):
    """What the sync engine needs from a calendar backend."""

    @abstractmethod
    def list_owned_events(self, app_tag: str) -> list[CalendarEvent]:
        """Return only events WE created (filtered by app_tag)."""

    @abstractmethod
    def insert(self, reservation: Reservation) -> CalendarEvent:
        """Create an event, tagged with our app + rid."""

    @abstractmethod
    def delete(self, event_id: str) -> None:
        ...


class MockCalendarClient(CalendarClient):
    """In-memory stand-in for Google Calendar.

    Simulates extendedProperties so the demo runs with zero deps and zero
    setup. Keeps state across calls; can hold unrelated events we must
    never touch.
    """

    def __init__(self) -> None:
        self._events: dict[str, dict] = {}  # event_id -> record
        self._n = 0

    def _next_id(self) -> str:
        self._n += 1
        return f"evt_{self._n:04d}"

    def list_owned_events(self, app_tag: str) -> list[CalendarEvent]:
        return [
            CalendarEvent(eid, rec["rid"], rec["summary"])
            for eid, rec in self._events.items()
            if rec.get("tags", {}).get("app") == app_tag
        ]

    def insert(self, r: Reservation) -> CalendarEvent:
        eid = self._next_id()
        self._events[eid] = {
            "rid": r.rid,
            "summary": r.summary,
            "start": r.start.isoformat(),
            "end": r.end.isoformat(),
            "tags": {"app": APP_TAG, "rid": r.rid},
        }
        return CalendarEvent(eid, r.rid, r.summary)

    def delete(self, event_id: str) -> None:
        self._events.pop(event_id, None)

    def add_unrelated_event(self, summary: str) -> None:
        """Seed a personal event to prove we leave it alone."""
        self._events[self._next_id()] = {"rid": "", "summary": summary, "tags": {}}

    def all_summaries(self) -> list[str]:
        return [rec["summary"] for rec in self._events.values()]


class GoogleCalendarClient(CalendarClient):
    """The real client. Not exercised by the demo, but shown here so the
    actual Calendar API calls + extendedProperties tagging are visible.

    Requires (only when wiring this up for real, NOT to run the demo):
        pip install google-api-python-client google-auth-oauthlib
    """

    def __init__(self, creds, calendar_id: str = "primary"):
        # Imported lazily so the demo runs without the google packages.
        from googleapiclient.discovery import build
        self._svc = build("calendar", "v3", credentials=creds)
        self._cal = calendar_id

    def list_owned_events(self, app_tag: str) -> list[CalendarEvent]:
        # privateExtendedProperty is the filter that guarantees we ONLY see
        # events we created - your personal events are invisible here.
        resp = self._svc.events().list(
            calendarId=self._cal,
            privateExtendedProperty=f"app={app_tag}",
            singleEvents=True,
            maxResults=2500,
        ).execute()
        out = []
        for item in resp.get("items", []):
            props = item.get("extendedProperties", {}).get("private", {})
            out.append(CalendarEvent(
                event_id=item["id"],
                rid=props.get("rid", ""),
                summary=item.get("summary", ""),
            ))
        return out

    def insert(self, r: Reservation) -> CalendarEvent:
        body = {
            "summary": r.summary,
            "location": r.location,
            "start": {"dateTime": r.start.isoformat(), "timeZone": "Europe/London"},
            "end":   {"dateTime": r.end.isoformat(),   "timeZone": "Europe/London"},
            "extendedProperties": {
                "private": {"app": APP_TAG, "rid": r.rid},
            },
        }
        created = self._svc.events().insert(calendarId=self._cal, body=body).execute()
        return CalendarEvent(created["id"], r.rid, r.summary)

    def delete(self, event_id: str) -> None:
        self._svc.events().delete(calendarId=self._cal, eventId=event_id).execute()


# --------------------------------------------------------------------------- #
# 3. The sync engine - this is the part that answers the client's questions
# --------------------------------------------------------------------------- #
class TennisCalendarSync:
    """One mechanism for create, dedup, cancel-detect, and ownership.

    The calendar (filtered to events we own) is the source of truth.
    Each run is two set differences - that's the whole algorithm.
    """

    def __init__(self, fetch_reservations, calendar: CalendarClient):
        self._fetch = fetch_reservations   # () -> list[Reservation]
        self._cal = calendar

    def run(self) -> dict:
        reservations = self._fetch()
        website_rids = {r.rid for r in reservations}

        owned = self._cal.list_owned_events(APP_TAG)
        calendar_rids = {e.rid for e in owned}

        to_create = website_rids - calendar_rids   # new bookings
        to_delete = calendar_rids - website_rids   # cancelled bookings

        by_rid = {r.rid: r for r in reservations}
        created = [self._cal.insert(by_rid[rid]) for rid in to_create]

        owned_by_rid = {e.rid: e for e in owned}
        deleted = [owned_by_rid[rid].summary for rid in to_delete]
        for rid in to_delete:
            self._cal.delete(owned_by_rid[rid].event_id)

        return {
            "created": created,
            "deleted": deleted,
            "website": len(reservations),
            "owned_before": len(owned),
        }


# --------------------------------------------------------------------------- #
# 4. Mock website - stands in for the Playwright scraper
# --------------------------------------------------------------------------- #
class MockWebsite:
    """Mimics the reservations page. Mutating self.reservations simulates
    the user making or cancelling a booking on the real site."""

    def __init__(self, reservations: list[Reservation]):
        self.reservations = list(reservations)

    def fetch(self) -> list[Reservation]:
        return list(self.reservations)


# --------------------------------------------------------------------------- #
# 5. Demo scenarios
# --------------------------------------------------------------------------- #
def show(result: dict, cal: MockCalendarClient) -> None:
    print(f"  -> created {len(result['created'])} | deleted {len(result['deleted'])}"
          f"   (website={result['website']}, calendar-owned-before={result['owned_before']})")
    print(f"     calendar now holds: {cal.all_summaries() or '(empty)'}")


def main() -> None:
    print("=" * 64)
    print(" Tennis Court -> Google Calendar Sync (demo)")
    print("=" * 64)

    cal = MockCalendarClient()
    # A personal event the sync must NEVER touch:
    cal.add_unrelated_event("Dentist (personal)")

    site = MockWebsite([
        Reservation("2026-07-12", 18, 1, "Court 3", "City Sports Centre"),
        Reservation("2026-07-14", 19, 1, "Court 1", "City Sports Centre"),
    ])
    sync = TennisCalendarSync(site.fetch, cal)

    print("\n--- Scenario 1: initial sync (2 bookings on the website) ---")
    show(sync.run(), cal)

    print("\n--- Scenario 2: re-run, no changes (must NOT duplicate) ---")
    show(sync.run(), cal)

    print("\n--- Scenario 3: one reservation was cancelled on the website ---")
    site.reservations.pop(0)   # the Court 3 booking disappears
    show(sync.run(), cal)

    print("\n--- Scenario 4: the personal event survived untouched ---")
    print(f"     'Dentist (personal)' still on calendar: "
          f"{'Dentist (personal)' in cal.all_summaries()}")

    print("\nOne extendedProperties tag gives us three guarantees:")
    print("  - dedup          : list-owned-before-insert")
    print("  - cancel-detect  : owned  \\  website")
    print("  - ownership      : filter = app=tennis_sync")
    print("=" * 64)


if __name__ == "__main__":
    main()
