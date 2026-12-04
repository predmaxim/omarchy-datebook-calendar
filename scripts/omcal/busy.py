"""When the calendar says you are busy: merged intervals, no titles.

For other programs: calendar-ctl busy <from> <to>. Hidden calendars are not
here already, since the sync does not download them.
"""

from .model import parse_instant


def busy(events, frm, to):
    """Sorted, merged (start, end) pairs of busy time inside [frm, to), as aware datetimes.

    Free, declined, cancelled and all-day events don't count (an all-day event
    says a day is taken, not when). Tentative ones do. Only a "busy" flag that
    is explicitly false means free: a missing or null one counts as busy. An
    event with no readable start or end is skipped, never fatal. Naive frm or
    to is a bug in the caller: ValueError.
    """
    if frm.utcoffset() is None or to.utcoffset() is None:
        raise ValueError("busy() needs aware datetimes")
    spans = []
    for e in events:
        try:
            if e.get("allDay") or e.get("busy") is False or e.get("response") == "declined" \
                    or e.get("status") == "cancelled":
                continue
            start, end = max(parse_instant(e["start"]), frm), min(parse_instant(e["end"]), to)
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
        if start < end:
            spans.append((start, end))
    spans.sort()
    merged = []
    for start, end in spans:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged
