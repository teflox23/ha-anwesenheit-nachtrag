"""Build presence intervals and clip them to outage gaps."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from .const import (
    MIN_GAP,
    RETENTION,
    RUN_GAP,
    STATUS_FILLED,
    STATUS_PENDING,
    STATUS_UNKNOWN,
)
from .parser import MacEvent

UNAVAILABLE_STATES = frozenset({"unavailable", "unknown"})


@dataclass(frozen=True)
class Span:
    """A half-open presence interval, start inclusive and end exclusive."""

    start: datetime
    end: datetime


def to_iso(value: datetime) -> str:
    """Serialize an aware timestamp as UTC."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def from_iso(value: str) -> datetime:
    """Parse an ISO timestamp, treating a naive value as UTC."""
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def _second(value: datetime) -> datetime:
    return value.astimezone(timezone.utc).replace(microsecond=0)


def intervals_for_mac(events: list[MacEvent], log_end: datetime) -> list[Span]:
    """Turn one MAC's events into intervals.

    A connect without a later disconnect stays open until ``log_end`` (the
    moment the log was read) or until the next disconnect, whichever comes
    first. A disconnect with no preceding connect does not invent a start.
    """
    ordered = sorted(events, key=lambda event: (event.at, event.seq))
    spans: list[Span] = []
    open_at: datetime | None = None
    for event in ordered:
        if event.kind == "connect":
            if open_at is None:
                open_at = event.at
            continue
        if open_at is not None and event.at > open_at:
            spans.append(Span(open_at, event.at))
        open_at = None
    if open_at is not None and log_end > open_at:
        spans.append(Span(open_at, log_end))
    return spans


def merge_spans(spans: list[Span], gap: timedelta) -> list[Span]:
    """Union overlapping spans and bridge holes no longer than ``gap``."""
    if not spans:
        return []
    ordered = sorted(spans, key=lambda span: (span.start, span.end))
    merged = [ordered[0]]
    for span in ordered[1:]:
        last = merged[-1]
        if span.start <= last.end + gap:
            merged[-1] = Span(last.start, max(last.end, span.end))
        else:
            merged.append(span)
    return merged


def build_person_intervals(
    events: list[MacEvent],
    macs: set[str],
    log_end: datetime,
    merge: timedelta,
) -> list[Span]:
    """Presence of one person: the union of that person's MAC addresses."""
    by_mac: dict[str, list[MacEvent]] = {}
    for event in events:
        if event.mac in macs:
            by_mac.setdefault(event.mac, []).append(event)
    pieces: list[Span] = []
    for mac_events in by_mac.values():
        pieces.extend(intervals_for_mac(mac_events, log_end))
    return merge_spans(pieces, merge)


def clip_span(span: Span, start: datetime, end: datetime) -> Span | None:
    """Return the part of ``span`` that lies inside ``[start, end]``."""
    clipped_start = max(span.start, start)
    clipped_end = min(span.end, end)
    if clipped_start < clipped_end:
        return Span(clipped_start, clipped_end)
    return None


def log_covers_gap(
    start: datetime, end: datetime, row_times: list[datetime]
) -> bool:
    """Return whether parsed log timestamps span the whole gap."""
    if not row_times:
        return False
    return min(row_times) <= start and max(row_times) >= end


def intervals_cover_gap(
    start: datetime, end: datetime, person_intervals: dict[str, list[Span]]
) -> bool:
    """Return whether any derived presence interval overlaps the gap."""
    for spans in person_intervals.values():
        for span in spans:
            if clip_span(span, start, end) is not None:
                return True
    return False


def gap_has_stored_intervals(
    gap: dict[str, str], intervals: dict[str, list[dict[str, str]]]
) -> bool:
    """Return whether a stored gap already has overlapping filled intervals."""
    start = from_iso(gap["start"])
    end = from_iso(gap["end"])
    for items in intervals.values():
        for item in items:
            if from_iso(item["start"]) < end and from_iso(item["end"]) > start:
                return True
    return False


def mark_empty_filled_pending(
    gaps: list[dict[str, str]], intervals: dict[str, list[dict[str, str]]]
) -> list[dict[str, str]]:
    """Reset filled gaps that stored nothing, so the next fetch can fill them."""
    updated: list[dict[str, str]] = []
    for gap in gaps:
        item = dict(gap)
        if item.get("status") == STATUS_FILLED and not gap_has_stored_intervals(item, intervals):
            item["status"] = STATUS_PENDING
        updated.append(item)
    return updated


def gap_status(
    gap_start: datetime,
    boot_time: datetime | None,
    gap_end: datetime | None = None,
    row_times: list[datetime] | None = None,
    person_intervals: dict[str, list[Span]] | None = None,
) -> str:
    """Return filled, pending, or unknown for one gap.

    The event log is cleared on boot. A boot after the gap started means the
    log cannot cover it, so the gap stays unknown. Otherwise the gap is filled
    only when this fetch's rows span it, or presence intervals were derived
    for it. Anything else stays pending and is tried again.
    """
    if boot_time is None or boot_time > gap_start:
        return STATUS_UNKNOWN
    if gap_end is not None and (
        log_covers_gap(gap_start, gap_end, row_times or [])
        or intervals_cover_gap(gap_start, gap_end, person_intervals or {})
    ):
        return STATUS_FILLED
    return STATUS_PENDING


def boot_time_from_uptime(now: datetime, uptime_seconds: int | None) -> datetime | None:
    """Return the box boot time from DeviceInfo GetInfo NewUpTime."""
    if uptime_seconds is None:
        return None
    try:
        seconds = int(uptime_seconds)
    except (TypeError, ValueError):
        return None
    if seconds < 0:
        return None
    return now - timedelta(seconds=seconds)


@dataclass(frozen=True)
class RecorderRun:
    """One row from the recorder_runs table, with the real stop time if known."""

    start: datetime
    end: datetime | None
    closed_incorrect: bool
    last_activity: datetime | None = None


def gaps_between_runs(
    runs: list[RecorderRun],
    min_gap: timedelta = RUN_GAP,
) -> list[tuple[datetime, datetime]]:
    """Return downtime between consecutive recorder runs.

    Home Assistant sets ``end`` of an unfinished run to the next run's start
    and marks ``closed_incorrect``. That stamp is not when recording stopped.
    The last stored state or event is. A clean ``end`` is the shutdown time.
    Gaps no longer than ``min_gap`` are restarts and are ignored.
    """
    ordered = sorted(runs, key=lambda run: run.start)
    found: list[tuple[datetime, datetime]] = []
    for previous, nxt in zip(ordered, ordered[1:], strict=False):
        if previous.closed_incorrect or previous.end is None:
            stopped = previous.last_activity or previous.start
        else:
            stopped = previous.end
        if nxt.start - stopped > min_gap:
            found.append((stopped, nxt.start))
    return found


def merge_windows(windows: list[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    """Merge overlapping outage windows."""
    if not windows:
        return []
    ordered = sorted(windows)
    merged = [ordered[0]]
    for start, end in ordered[1:]:
        last_start, last_end = merged[-1]
        if start <= last_end:
            merged[-1] = (last_start, max(last_end, end))
        else:
            merged.append((start, end))
    return merged


def state_stamp(item: object) -> tuple[str, datetime] | None:
    """Read a state and timestamp from a recorder state or a minimal dict."""
    if isinstance(item, dict):
        state = item.get("state")
        stamp = item.get("last_updated", item.get("last_changed"))
    else:
        state = getattr(item, "state", None)
        stamp = getattr(item, "last_updated", None)
    if not isinstance(state, str) or stamp is None:
        return None
    if isinstance(stamp, (int, float)):
        stamp = datetime.fromtimestamp(stamp, timezone.utc)
    elif isinstance(stamp, str):
        stamp = from_iso(stamp)
    elif isinstance(stamp, datetime):
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
    else:
        return None
    return state, stamp


def windows_from_states(
    states: list[object],
    range_start: datetime,
    range_end: datetime,
) -> list[tuple[datetime, datetime]]:
    """Return unavailable/unknown windows inside the queried range.

    A window that is still open at the end of the history is left open: the
    tracker has not recovered, so the gap is not closed yet.
    """
    windows: list[tuple[datetime, datetime]] = []
    open_start: datetime | None = None
    for item in states:
        viewed = state_stamp(item)
        if viewed is None:
            continue
        state, stamp = viewed
        if state in UNAVAILABLE_STATES:
            if open_start is None:
                open_start = max(stamp, range_start)
            continue
        if open_start is not None:
            end = min(stamp, range_end)
            if open_start < end:
                windows.append((open_start, end))
            open_start = None
    return windows


def _gap_key(gap: dict[str, str]) -> tuple[datetime, datetime]:
    return (_second(from_iso(gap["start"])), _second(from_iso(gap["end"])))


def spans_outside_gap(
    items: list[dict[str, str]], start: datetime, end: datetime
) -> list[Span]:
    """Keep stored pieces that lie outside ``[start, end]``."""
    kept: list[Span] = []
    for item in items:
        span_start = from_iso(item["start"])
        span_end = from_iso(item["end"])
        if span_end <= start or span_start >= end:
            kept.append(Span(span_start, span_end))
            continue
        if span_start < start:
            kept.append(Span(span_start, start))
        if span_end > end:
            kept.append(Span(end, span_end))
    return kept


def write_gap_intervals(
    intervals: dict[str, list[dict[str, str]]],
    person_intervals: dict[str, list[Span]],
    start: datetime,
    end: datetime,
    *,
    replace: bool,
) -> None:
    """Clip current presence into one gap.

    ``replace`` drops the stored pieces inside the gap first, so a refill
    can shorten or extend what an earlier fetch wrote. A first fill only
    merges the new pieces with whatever is already stored.
    """
    persons = set(person_intervals)
    if replace:
        persons.update(intervals)
    for person in persons:
        if replace:
            previous = spans_outside_gap(intervals.get(person, []), start, end)
        else:
            previous = [
                Span(from_iso(item["start"]), from_iso(item["end"]))
                for item in intervals.get(person, [])
            ]
        clipped = [
            piece
            for span in person_intervals.get(person, [])
            if (piece := clip_span(span, start, end)) is not None
        ]
        if not clipped and not replace:
            continue
        # Merge only touching pieces. The configured hole size was already
        # applied while building the intervals, before they were clipped.
        merged = merge_spans([*previous, *clipped], timedelta(0))
        if merged:
            intervals[person] = [
                {"start": to_iso(span.start), "end": to_iso(span.end)} for span in merged
            ]
        elif replace:
            intervals.pop(person, None)


def log_still_covers_filled_gap(
    start: datetime,
    end: datetime,
    boot_time: datetime | None,
    row_times: list[datetime],
) -> bool:
    """Return whether a filled gap can be rebuilt from the current log."""
    if boot_time is None or boot_time > start:
        return False
    return log_covers_gap(start, end, row_times)


def apply_backfill(
    *,
    stored_intervals: dict[str, list[dict[str, str]]],
    stored_gaps: list[dict[str, str]],
    person_intervals: dict[str, list[Span]],
    candidate_gaps: list[tuple[datetime, datetime]],
    boot_time: datetime | None,
    now: datetime,
    row_times: list[datetime] | None = None,
    retention: timedelta = RETENTION,
    min_gap: timedelta = MIN_GAP,
) -> tuple[dict[str, list[dict[str, str]]], list[dict[str, str]]]:
    """Clip presence to gaps the log covers, and remember the others.

    A filled gap that still has intervals is rebuilt while the current log
    covers it, so a later fetch can replace intervals computed with a stale
    event order. Once the log no longer spans that gap, the stored intervals
    stay. A filled gap with no intervals, or a pending or unknown gap, is
    evaluated again so an empty log cannot lock the gap shut.
    """
    intervals = {
        person: [dict(item) for item in items] for person, items in stored_intervals.items()
    }
    gaps = [dict(item) for item in stored_gaps]
    times = list(row_times or [])
    indexed = {_gap_key(gap): gap for gap in gaps}
    windows = merge_windows(candidate_gaps)
    seen = {
        (_second(start), _second(end))
        for start, end in windows
        if end - start >= min_gap
    }
    for gap in gaps:
        start = from_iso(gap["start"])
        end = from_iso(gap["end"])
        key = (_second(start), _second(end))
        if key in seen:
            continue
        windows.append((start, end))
        seen.add(key)
    for start, end in windows:
        if end - start < min_gap:
            continue
        key = (_second(start), _second(end))
        existing = indexed.get(key)
        filled_with_data = (
            existing is not None
            and existing.get("status") == STATUS_FILLED
            and gap_has_stored_intervals(existing, intervals)
        )
        if filled_with_data:
            if not log_still_covers_filled_gap(start, end, boot_time, times):
                continue
            write_gap_intervals(
                intervals, person_intervals, start, end, replace=True
            )
            continue
        status = gap_status(
            start,
            boot_time,
            gap_end=end,
            row_times=times,
            person_intervals=person_intervals,
        )
        if existing is None:
            existing = {"start": to_iso(start), "end": to_iso(end), "status": status}
            gaps.append(existing)
            indexed[key] = existing
        else:
            existing["status"] = status
        if status != STATUS_FILLED:
            continue
        write_gap_intervals(intervals, person_intervals, start, end, replace=False)
    cutoff = now - retention
    gaps = [gap for gap in gaps if from_iso(gap["end"]) >= cutoff]
    pruned: dict[str, list[dict[str, str]]] = {}
    for person, items in intervals.items():
        kept = [item for item in items if from_iso(item["end"]) >= cutoff]
        if kept:
            pruned[person] = kept
    return pruned, gaps


def snapshot_between(
    intervals: dict[str, list[dict[str, str]]],
    gaps: list[dict[str, str]],
    start: datetime | None,
    end: datetime | None,
) -> dict[str, object]:
    """Return intervals and gaps overlapping an optional time window."""

    def clip(item_start: datetime, item_end: datetime) -> tuple[datetime, datetime] | None:
        clipped_start = item_start if start is None else max(item_start, start)
        clipped_end = item_end if end is None else min(item_end, end)
        if clipped_start < clipped_end:
            return clipped_start, clipped_end
        return None

    persons: dict[str, list[dict[str, str]]] = {}
    for person, items in intervals.items():
        kept: list[dict[str, str]] = []
        for item in items:
            piece = clip(from_iso(item["start"]), from_iso(item["end"]))
            if piece is None:
                continue
            kept.append({"start": to_iso(piece[0]), "end": to_iso(piece[1])})
        if kept:
            persons[person] = kept
    kept_gaps: list[dict[str, str]] = []
    for gap in gaps:
        piece = clip(from_iso(gap["start"]), from_iso(gap["end"]))
        if piece is None:
            continue
        kept_gaps.append(
            {
                "start": to_iso(piece[0]),
                "end": to_iso(piece[1]),
                "status": gap["status"],
            }
        )
    return {"persons": persons, "gaps": kept_gaps}
