"""Pure helpers for the Calendar tools: compact events, send_updates rules, attendee and reminder bodies."""

from .calendar_time import local_string

SEND_UPDATES = ("all", "externalOnly", "none")
RESPONSES = ("accepted", "declined", "tentative")
VISIBILITIES = ("default", "public", "private", "confidential")
DESCRIPTION_LIMIT = 2000


def _is_self(attendee: dict, email: str | None) -> bool:
    return bool(attendee.get("self")) or bool(
        email and (attendee.get("email") or "").lower() == email.lower())


def has_guests(attendees: list[dict] | None, email: str | None) -> bool:
    """True when attendees lists someone other than the account itself (rooms do not count)."""
    return any(not _is_self(a, email) and not a.get("resource") for a in attendees or [])


def resolve_send_updates(value: str | None, attendees: list[dict] | None, email: str | None) -> str:
    """Validate value, or pick the default: 'all' when there are other guests, else 'none'."""
    if value is None:
        return "all" if has_guests(attendees, email) else "none"
    if value not in SEND_UPDATES:
        raise ValueError(f"send_updates must be one of {', '.join(SEND_UPDATES)}, not {value!r}.")
    return value


def check_choice(name: str, value: str | None, choices: tuple[str, ...]) -> None:
    if value is not None and value not in choices:
        raise ValueError(f"{name} must be one of {', '.join(choices)}, not {value!r}.")


def self_attendee(attendees: list[dict] | None, email: str | None) -> dict | None:
    return next((a for a in attendees or [] if _is_self(a, email)), None)


def merge_attendees(current: list[dict] | None, add: list[str] | None,
                    remove: list[str] | None) -> list[dict]:
    """Return current attendees with add appended (once each) and remove taken out.

    Raises ValueError when an address in remove is not on the event.
    """
    out = [dict(a) for a in current or []]
    if remove:
        present = {(a.get("email") or "").lower() for a in out}
        missing = [e for e in remove if e.strip().lower() not in present]
        if missing:
            raise ValueError(f"Not attendees of this event: {', '.join(missing)}.")
        drop = {e.strip().lower() for e in remove}
        out = [a for a in out if (a.get("email") or "").lower() not in drop]
    for email in add or []:
        email = email.strip()
        if email and email.lower() not in {(a.get("email") or "").lower() for a in out}:
            out.append({"email": email})
    return out


def new_attendees(attendees: list[str] | None, optional: list[str] | None) -> list[dict]:
    out = [{"email": e.strip()} for e in attendees or [] if e.strip()]
    out += [{"email": e.strip(), "optional": True} for e in optional or [] if e.strip()]
    return out


def reminders_body(minutes: list[int] | None) -> dict | None:
    """None keeps the calendar's defaults. A list sets popup overrides, and [] turns reminders off."""
    if minutes is None:
        return None
    if any(m < 0 for m in minutes):
        raise ValueError("Reminder minutes cannot be negative.")
    return {"useDefault": False, "overrides": [{"method": "popup", "minutes": int(m)} for m in minutes]}


def meet_request(request_id: str) -> dict:
    return {"createRequest": {"requestId": request_id,
                              "conferenceSolutionKey": {"type": "hangoutsMeet"}}}


def conference_uri(event: dict) -> str | None:
    if event.get("hangoutLink"):
        return event["hangoutLink"]
    points = (event.get("conferenceData") or {}).get("entryPoints") or []
    video = next((p for p in points if p.get("entryPointType") == "video"), None)
    return (video or (points[0] if points else {})).get("uri")


def compact_event(event: dict, zone: str | None, email: str | None) -> dict:
    """Return the fields of a Calendar event that the tools report, dropping empty ones."""
    start, end = event.get("start") or {}, event.get("end") or {}
    attendees = event.get("attendees") or []
    me = self_attendee(attendees, email)
    description = event.get("description")
    if description and len(description) > DESCRIPTION_LIMIT:
        description = description[:DESCRIPTION_LIMIT] + "... [truncated]"
    out = {
        "id": event.get("id"),
        "summary": event.get("summary"),
        "start": start or None,
        "end": end or None,
        "startLocal": local_string(start, zone),
        "endLocal": local_string(end, zone),
        "allDay": bool(start.get("date")) and not start.get("dateTime"),
        "location": event.get("location"),
        "description": description,
        "status": event.get("status"),
        "organizer": (event.get("organizer") or {}).get("email"),
        "attendees": [{k: a[k] for k in ("email", "responseStatus", "optional", "self") if k in a}
                      for a in attendees] or None,
        "myResponseStatus": me.get("responseStatus") if me else None,
        "recurringEventId": event.get("recurringEventId"),
        "recurrence": event.get("recurrence"),
        "conference": conference_uri(event),
        "htmlLink": event.get("htmlLink"),
    }
    return {k: v for k, v in out.items() if v is not None and v != ""}
