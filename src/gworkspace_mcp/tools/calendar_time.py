"""Pure time helpers for the Calendar tools: parse user times, build event times, find free slots.

Accepted inputs:

- RFC 3339 date-times with an offset, such as ``2026-12-03T14:00:00-05:00`` or ``...Z``.
- Naive date-times, such as ``2026-12-03T14:00``, read in a given IANA time zone.
- Plain dates, such as ``2026-12-03``, which mean all-day events (end date exclusive).
"""

import re
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

_DATE_ONLY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SLOT_STEP = timedelta(minutes=15)


def zone_info(name: str) -> ZoneInfo:
    """Return the ZoneInfo for an IANA name, raising ValueError for an unknown name."""
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError(f"Unknown time zone {name!r}. Use an IANA name such as 'America/New_York'.") from None


def is_naive(value: str) -> bool:
    """True when value is a date-time without an offset, so it needs a time zone to mean anything."""
    point = _parse_raw(value)
    return isinstance(point, datetime) and point.tzinfo is None


def _parse_raw(value: str) -> date | datetime:
    text = value.strip()
    if _DATE_ONLY.match(text):
        try:
            return date.fromisoformat(text)
        except ValueError:
            raise ValueError(f"Not a valid date: {value!r}.") from None
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        raise ValueError(
            f"Not a valid time: {value!r}. Use 2026-12-03T14:00:00-05:00, 2026-12-03T14:00 "
            "(read in the calendar's time zone) or 2026-12-03 (all day)."
        ) from None


def parse_point(value: str, zone: str | None) -> date | datetime:
    """Parse value into a date (all day) or an aware datetime.

    A naive date-time is read in zone. Raises ValueError when it is naive and zone is None.
    """
    point = _parse_raw(value)
    if isinstance(point, datetime) and point.tzinfo is None:
        if not zone:
            raise ValueError(f"Time {value!r} has no offset and no time zone was given.")
        point = point.replace(tzinfo=zone_info(zone))
    return point


def add_duration(start: datetime, delta: timedelta) -> datetime:
    """Add elapsed time to an aware datetime, correct across DST changes, keeping start's zone."""
    return (start.astimezone(UTC) + delta).astimezone(start.tzinfo)


def elapsed(start: datetime, end: datetime) -> timedelta:
    """Return the real time between two aware datetimes, correct across DST changes.

    Python subtracts two datetimes that share one ZoneInfo by their wall clocks and
    ignores an offset change between them, so both go to UTC first.
    """
    return end.astimezone(UTC) - start.astimezone(UTC)


def shift_like(new: date | datetime, old: date | datetime, base: date | datetime,
               zone: str) -> date | datetime:
    """Move base by the change from old to new, measured on the wall clock of zone.

    Used to apply an edit made on one instance of a recurring event to the series
    master. When old and new are both date-times, base moves by the same wall-clock
    shift (days and time of day), so 10:00 to 14:00 on the instance moves the master
    from 10:00 to 14:00 on its own date. When new and old differ in kind (all day and
    timed), base moves by the change in calendar days, and a timed result takes new's
    time of day. The result has new's kind.
    """
    tz = zone_info(zone)

    def local(p):
        return p.astimezone(tz).replace(tzinfo=None) if isinstance(p, datetime) else p

    def day(p):
        return p.date() if isinstance(p, datetime) else p

    new_l, old_l, base_l = local(new), local(old), local(base)
    if all(isinstance(p, datetime) for p in (new_l, old_l, base_l)):
        return (base_l + (new_l - old_l)).replace(tzinfo=tz)
    moved = day(base_l) + (day(new_l) - day(old_l))
    if not isinstance(new_l, datetime):
        return moved
    return datetime.combine(moved, new_l.time(), tz)


def event_time(point: date | datetime, zone: str | None = None) -> dict:
    """Return a Calendar API start or end object for a date or an aware datetime."""
    if not isinstance(point, datetime):
        return {"date": point.isoformat()}
    out = {"dateTime": point.isoformat()}
    if zone:
        out["timeZone"] = zone
    return out


def event_range(start: str, end: str | None, zone: str | None,
                default: timedelta = timedelta(hours=1)) -> tuple[dict, dict]:
    """Return (start, end) Calendar API objects from user strings.

    A date start makes an all-day event whose end defaults to the next day. A
    timed start without an end lasts ``default``. Start and end must be the same
    kind, and end must come after start.
    """
    s = parse_point(start, zone)
    if end is None:
        e = s + timedelta(days=1) if not isinstance(s, datetime) else add_duration(s, default)
    else:
        e = parse_point(end, zone)
    check_order(s, e)
    return event_time(s, zone), event_time(e, zone)


def check_order(start: date | datetime, end: date | datetime) -> None:
    """Raise ValueError when start and end mix dates with date-times or end is not after start."""
    if isinstance(start, datetime) != isinstance(end, datetime):
        raise ValueError("Start and end must both be dates (all day) or both be date-times.")
    if end <= start:
        raise ValueError("End must be after start. For all-day events the end date is exclusive.")


def google_point(t: dict) -> date | datetime:
    """Parse a Calendar API start or end object into a date or an aware datetime."""
    if t.get("dateTime"):
        point = datetime.fromisoformat(t["dateTime"])
        if point.tzinfo is None:
            point = point.replace(tzinfo=zone_info(t.get("timeZone") or "UTC"))
        return point
    return date.fromisoformat(t["date"])


def to_rfc3339(value: str, zone: str | None) -> str:
    """Return an RFC 3339 instant for a query bound. A plain date means midnight in zone."""
    point = parse_point(value, zone)
    if not isinstance(point, datetime):
        point = datetime.combine(point, time(), zone_info(zone) if zone else UTC)
    return point.isoformat()


def local_string(t: dict | None, zone: str | None) -> str | None:
    """Return a readable local time for a Calendar API start or end object, in zone."""
    if not t:
        return None
    if not t.get("dateTime"):
        return t.get("date")
    point = google_point(t)
    if zone:
        point = point.astimezone(zone_info(zone))
    return point.strftime("%a %Y-%m-%d %H:%M %Z").strip()


def parse_clock(value: str) -> time:
    """Parse an HH:MM wall-clock time."""
    try:
        return time.fromisoformat(value.strip())
    except ValueError:
        raise ValueError(f"Not a valid time of day: {value!r}. Use HH:MM, such as 09:00.") from None


def align_up(point: datetime, step: timedelta = SLOT_STEP) -> datetime:
    """Round an aware datetime up to the next step boundary on its local clock."""
    midnight = point.replace(hour=0, minute=0, second=0, microsecond=0)
    since = point.replace(tzinfo=None) - midnight.replace(tzinfo=None)
    rounded = -(-since // step) * step
    return (midnight.replace(tzinfo=None) + rounded).replace(tzinfo=point.tzinfo)


def merge_busy(busy: list[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    """Sort busy intervals and merge the ones that overlap or touch."""
    merged: list[list[datetime]] = []
    for start, end in sorted(busy):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [(s, e) for s, e in merged]


def find_free_slots(busy: list[tuple[datetime, datetime]], window_start: datetime,
                    window_end: datetime, zone: str, duration: timedelta,
                    work_start: time = time(9), work_end: time = time(17),
                    include_weekends: bool = False, max_results: int = 10,
                    step: timedelta = SLOT_STEP) -> list[tuple[datetime, datetime]]:
    """Return free gaps of at least duration inside working hours, in zone.

    Each gap starts on a step boundary of the local clock and runs until the next
    busy block, the end of working hours, or window_end. Days that fall on a
    weekend are skipped unless include_weekends is set.
    """
    if duration <= timedelta(0):
        raise ValueError("Duration must be positive.")
    if work_end <= work_start:
        raise ValueError("Working hours must end after they start.")
    tz = zone_info(zone)
    blocks = merge_busy(busy)
    slots: list[tuple[datetime, datetime]] = []
    day = window_start.astimezone(tz).date()
    last = window_end.astimezone(tz).date()
    while day <= last and len(slots) < max_results:
        if include_weekends or day.weekday() < 5:
            lo = max(window_start, datetime.combine(day, work_start, tz))
            hi = min(window_end, datetime.combine(day, work_end, tz))
            cursor = lo
            for b_start, b_end in [*[b for b in blocks if b[1] > lo and b[0] < hi], (hi, hi)]:
                gap_end = min(b_start, hi)
                begin = align_up(cursor.astimezone(tz), step)
                if elapsed(begin, gap_end) >= duration:
                    slots.append((begin, gap_end.astimezone(tz)))
                    if len(slots) >= max_results:
                        break
                cursor = max(cursor, b_end)
        day += timedelta(days=1)
    return slots
