from datetime import datetime, timedelta
from uuid import UUID
import hashlib

def _fmt(dt: datetime, event_tz=None) -> str:
    """ICS UTC form YYYYMMDDTHHMMSSZ — must be UTC.

    An aware datetime is converted to UTC. A NAIVE one is the organizer's event-local wall-clock time (the Event
    contract, docs/event-timezone-contract.md), so it is read in ``event_tz`` first; without an ``event_tz`` it is
    treated as UTC (e.g. DTSTAMP, which is generated server-side in UTC).
    """
    from datetime import timezone
    from app.utils.event_utils import resolve_naive_or_aware
    return resolve_naive_or_aware(dt, event_tz or timezone.utc).strftime("%Y%m%dT%H%M%SZ")

def _escape(text: str | None) -> str:
    if not text: return ""
    # RFC5545: escape \ ; , \n and fold lines at 75 octets (handled by join)
    return text.replace("\\", "\\\\").replace("\r\n", "\\n").replace("\r", "\\n").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")

def event_to_ics(event, sessions: list | None = None, *, meetings: dict | None = None, thing: str = "event") -> str:
    """`meetings` ({"" or session id: (link, passcode)}) is given only for the owning business: a file can be forwarded, so everyone else gets the
    joining instruction and no link. `thing` is what the instruction calls the listing ("event" / "course")."""
    from app.utils.event_utils import get_event_timezone

    online = getattr(event, "delivery_mode", None) in ("online", "hybrid")
    join = _escape(f"Online: sign in to the Invigorate Health app and open the {thing} to join; the link opens shortly before the start.") if online else ""

    def access(session_id: str) -> tuple[list[str], str | None]:
        """(description lines, link) for one entry."""
        link, passcode = ((meetings or {}).get(session_id) or (meetings or {}).get("") or (None, None))
        lines = [join] if join else []
        if link:
            lines.append(_escape(f"Meeting link: {link}"))
            if passcode:
                lines.append(_escape(f"Passcode: {passcode}"))
        return lines, link

    uid_base = str(event.id)
    event_tz = get_event_timezone(event)
    now = _fmt(datetime.utcnow())
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Classifieds Marketplace//Event//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
    ]
    # Main event
    dtstart = _fmt(event.start_date, event_tz) if event.start_date else now
    if event.end_date:
        dtend = _fmt(event.end_date, event_tz)
    elif event.start_date:
        dtend = _fmt(event.start_date + timedelta(hours=1), event_tz)
    else:
        dtend = _fmt(datetime.utcnow() + timedelta(hours=1))
    summary = _escape(event.title or "Event")
    desc = _escape(event.description or "")
    location = ""
    if event.venue and isinstance(event.venue, dict):
        location = _escape(event.venue.get("address") or event.venue.get("city") or "")
    elif event.venue and isinstance(event.venue, str):
        location = _escape(event.venue)
    extra, url = access("")
    desc = "\\n".join(x for x in (desc, *extra) if x)
    if not location and online:
        location = "Online"
    lines += [
        "BEGIN:VEVENT",
        f"UID:{uid_base}@marketplace",
        f"DTSTAMP:{now}",
        f"DTSTART:{dtstart}",
        f"DTEND:{dtend}",
        f"SUMMARY:{summary}",
        f"DESCRIPTION:{desc}",
        f"LOCATION:{location}",
    ]
    if url:
        lines.append(f"URL:{url}")
    lines.append("END:VEVENT")
    # Sessions as separate VEVENTs
    for s in sessions or event.sessions or []:
        if not isinstance(s, dict): continue
        sid = s.get("id") or hashlib.md5(str(s).encode()).hexdigest()[:8]
        title = _escape(s.get("title") or "Session")
        speaker = _escape(s.get("speaker") or "")
        sdesc = _escape(f"Speaker: {speaker}" if speaker else "")
        # session_date + start_time
        sd = s.get("session_date")
        st = s.get("start_time")
        et = s.get("end_time")
        try:
            # parse session_date
            if sd:
                from datetime import datetime as _dt
                base = _dt.fromisoformat(str(sd)) if "T" in str(sd) else _dt.strptime(str(sd)[:10], "%Y-%m-%d")
                def _parse_time(t):
                    if not t: return None
                    t = str(t).strip()
                    for fmt in ("%H:%M", "%H:%M:%S", "%I:%M %p"):
                        try: return _dt.strptime(t, fmt).time()
                        except: pass
                    return None
                st_t = _parse_time(st)
                et_t = _parse_time(et)
                s_start = datetime.combine(base.date(), st_t) if st_t else base
                try:
                    length = int(str(s.get("duration_minutes") or 60))
                except ValueError:
                    length = 60
                s_end = datetime.combine(base.date(), et_t) if et_t else s_start + timedelta(minutes=length)
                dt_s = _fmt(s_start, event_tz)
                dt_e = _fmt(s_end, event_tz)
            else:
                continue
        except Exception:
            continue
        loc = _escape(s.get("location")) or location
        extra, slink = ([], None) if s.get("in_person") else access(str(sid))          # a class in a room has nothing to join
        sdesc = "\\n".join(x for x in (sdesc, *extra) if x)
        lines += [
            "BEGIN:VEVENT",
            f"UID:{sid}@{uid_base}",
            f"DTSTAMP:{now}",
            f"DTSTART:{dt_s}",
            f"DTEND:{dt_e}",
            f"SUMMARY:{title}",
            f"DESCRIPTION:{sdesc}",
            f"LOCATION:{loc}",
        ]
        if slink:
            lines.append(f"URL:{slink}")
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines)
