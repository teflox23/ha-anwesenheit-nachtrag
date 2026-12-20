"""Interval building, merging, and gap clipping."""

from datetime import datetime, timedelta, timezone

from custom_components.anwesenheit_nachtrag.parser import MacEvent, parse_rows
from custom_components.anwesenheit_nachtrag.presence import (
    RecorderRun,
    apply_backfill,
    boot_time_from_uptime,
    build_person_intervals,
    gap_status,
    gaps_between_runs,
    intervals_for_mac,
    mark_empty_filled_pending,
    windows_from_states,
)

MAC_A = "02:00:00:00:00:01"
MAC_B = "02:00:00:00:00:02"
UTC = timezone.utc


def at(hour: int, minute: int = 0) -> datetime:
    """Return a UTC timestamp on the sample day."""
    return datetime(2026, 12, 10, hour, minute, tzinfo=UTC)


def on(hour: int, minute: int = 0) -> datetime:
    """Return a UTC timestamp on a neutral sample day."""
    return datetime(2020, 1, 1, hour, minute, tzinfo=UTC)


def event(mac: str, kind: str, stamp: datetime) -> MacEvent:
    """Build one log event."""
    return MacEvent(mac, kind, stamp)


def test_missing_disconnect_runs_until_log_end() -> None:
    """An open connect lasts until the log is read."""
    spans = build_person_intervals(
        [event(MAC_A, "connect", at(10))],
        {MAC_A},
        at(12),
        timedelta(minutes=3),
    )
    assert len(spans) == 1
    assert spans[0].start == at(10)
    assert spans[0].end == at(12)


def test_merge_short_gap_across_macs_and_keep_a_long_one() -> None:
    """Holes up to the configured minutes become one interval."""
    short = build_person_intervals(
        [
            event(MAC_A, "connect", at(10)),
            event(MAC_A, "disconnect", at(10, 10)),
            event(MAC_B, "connect", at(10, 12)),
            event(MAC_B, "disconnect", at(10, 30)),
        ],
        {MAC_A, MAC_B},
        at(12),
        timedelta(minutes=3),
    )
    assert len(short) == 1
    assert short[0].start == at(10)
    assert short[0].end == at(10, 30)

    long = build_person_intervals(
        [
            event(MAC_A, "connect", at(10)),
            event(MAC_A, "disconnect", at(10, 10)),
            event(MAC_A, "connect", at(10, 20)),
            event(MAC_A, "disconnect", at(10, 30)),
        ],
        {MAC_A},
        at(12),
        timedelta(minutes=3),
    )
    assert len(long) == 2


def test_leading_disconnect_does_not_invent_a_start() -> None:
    """A disconnect without a connect has no known start."""
    spans = build_person_intervals(
        [event(MAC_A, "disconnect", at(10))],
        {MAC_A},
        at(12),
        timedelta(minutes=3),
    )
    assert spans == []


def _log_row(time: str, msg: str, date: str = "10.12.26") -> dict[str, str]:
    return {"id": "1", "group": "wlan", "date": date, "time": time, "msg": msg}


def test_same_second_band_switch_keeps_the_device_connected() -> None:
    """Newest-first disconnect+connect in one second is a band switch."""
    events = parse_rows(
        [
            _log_row(
                "12:00:00",
                f"WLAN-Gerät angemeldet (5 GHz), phone, MAC-Adresse: {MAC_A}.",
            ),
            _log_row(
                "12:00:00",
                f"WLAN-Gerät wurde abgemeldet (2,4 GHz), phone, MAC-Adresse: {MAC_A}.",
            ),
            _log_row(
                "08:00:00",
                f"WLAN-Gerät angemeldet (2,4 GHz), phone, MAC-Adresse: {MAC_A}.",
            ),
        ],
        UTC,
    )
    spans = intervals_for_mac(events, at(18))
    assert len(spans) == 2
    merged = build_person_intervals(events, {MAC_A}, at(18), timedelta(minutes=3))
    assert len(merged) == 1
    assert merged[0].start == at(8)
    assert merged[0].end == at(18)


def test_same_second_connect_then_disconnect_does_not_stay_present() -> None:
    """A visit that ends in the same second does not leave the device home."""
    events = parse_rows(
        [
            _log_row(
                "10:00:00",
                f"WLAN-Gerät wurde abgemeldet, phone, MAC-Adresse: {MAC_A}.",
            ),
            _log_row(
                "10:00:00",
                f"WLAN-Gerät angemeldet, phone, MAC-Adresse: {MAC_A}.",
            ),
        ],
        UTC,
    )
    assert build_person_intervals(events, {MAC_A}, at(12), timedelta(minutes=3)) == []


def test_same_second_reconnect_on_another_band_stays_connected() -> None:
    """Disconnect then connect in the same second keeps an open session."""
    events = parse_rows(
        [
            _log_row(
                "18:00:00",
                f"WLAN-Gerät wurde abgemeldet, phone, MAC-Adresse: {MAC_A}.",
            ),
            _log_row(
                "12:00:00",
                f"WLAN-Gerät angemeldet (5 GHz), phone, MAC-Adresse: {MAC_A}.",
            ),
            _log_row(
                "12:00:00",
                f"WLAN-Gerät wurde abgemeldet (2,4 GHz), phone, MAC-Adresse: {MAC_A}.",
            ),
            _log_row(
                "08:00:00",
                f"WLAN-Gerät angemeldet (2,4 GHz), phone, MAC-Adresse: {MAC_A}.",
            ),
        ],
        UTC,
    )
    spans = build_person_intervals(events, {MAC_A}, at(20), timedelta(minutes=3))
    assert len(spans) == 1
    assert spans[0].start == at(8)
    assert spans[0].end == at(18)


def test_reboot_marks_the_gap_unknown_and_drops_intervals() -> None:
    """A boot after the gap started means the log was cleared."""
    gap_start, gap_end = at(8), at(10)
    boot = boot_time_from_uptime(at(10), 30 * 60)
    assert boot == at(9, 30)
    assert gap_status(gap_start, boot) == "unknown"
    intervals, gaps = apply_backfill(
        stored_intervals={},
        stored_gaps=[],
        person_intervals={
            "person.alice": build_person_intervals(
                [event(MAC_A, "connect", at(8, 30))],
                {MAC_A},
                at(10),
                timedelta(minutes=3),
            )
        },
        candidate_gaps=[(gap_start, gap_end)],
        boot_time=boot,
        now=at(10),
    )
    assert intervals == {}
    assert gaps == [
        {
            "start": "2026-12-10T08:00:00+00:00",
            "end": "2026-12-10T10:00:00+00:00",
            "status": "unknown",
        }
    ]


def test_covered_gap_is_clipped_and_a_later_reboot_is_still_unknown() -> None:
    """Only the overlap with a covered gap is kept."""
    spans = build_person_intervals(
        [
            event(MAC_A, "connect", at(7)),
            event(MAC_A, "disconnect", at(9, 15)),
        ],
        {MAC_A},
        at(12),
        timedelta(minutes=3),
    )
    boot = boot_time_from_uptime(at(12), 10 * 24 * 3600)
    assert gap_status(at(8), boot, gap_end=at(9)) == "pending"
    assert gap_status(at(8), boot, gap_end=at(9), row_times=[at(7), at(10)]) == "filled"
    intervals, gaps = apply_backfill(
        stored_intervals={},
        stored_gaps=[],
        person_intervals={"person.alice": spans},
        candidate_gaps=[(at(8), at(9))],
        boot_time=boot,
        now=at(12),
    )
    assert gaps[0]["status"] == "filled"
    assert intervals["person.alice"] == [
        {
            "start": "2026-12-10T08:00:00+00:00",
            "end": "2026-12-10T09:00:00+00:00",
        }
    ]
    # A reboot after the outage still cleared the log.
    assert gap_status(at(8), at(11)) == "unknown"


def test_unclean_run_without_heartbeat_is_a_gap() -> None:
    """An unfinished run ends at its last activity, not at the next start."""
    restarted = at(18)
    runs = [
        RecorderRun(
            start=at(6),
            end=restarted,
            closed_incorrect=True,
            last_activity=at(8),
        ),
        RecorderRun(start=restarted, end=None, closed_incorrect=False),
    ]
    assert gaps_between_runs(runs) == [(at(8), restarted)]


def test_clean_restart_is_not_a_gap() -> None:
    """A short clean shutdown is a restart."""
    stopped = at(12)
    restarted = stopped + timedelta(seconds=90)
    runs = [
        RecorderRun(start=at(8), end=stopped, closed_incorrect=False),
        RecorderRun(start=restarted, end=None, closed_incorrect=False),
    ]
    assert gaps_between_runs(runs) == []


def test_long_clean_shutdown_is_a_gap() -> None:
    """A clean stop hours earlier is still downtime."""
    stopped = at(8)
    restarted = at(18)
    runs = [
        RecorderRun(start=at(6), end=stopped, closed_incorrect=False),
        RecorderRun(start=restarted, end=None, closed_incorrect=False),
    ]
    assert gaps_between_runs(runs) == [(stopped, restarted)]


def test_empty_log_stays_pending_until_a_later_fetch_fills_it() -> None:
    """No log rows do not lock a gap as filled, and a later fetch can fill it."""
    spans = build_person_intervals(
        [event(MAC_A, "connect", on(8, 30))],
        {MAC_A},
        on(12),
        timedelta(minutes=3),
    )
    boot = boot_time_from_uptime(on(12), 10 * 24 * 3600)
    _empty, gaps = apply_backfill(
        stored_intervals={},
        stored_gaps=[],
        person_intervals={},
        candidate_gaps=[(on(8), on(10))],
        boot_time=boot,
        now=on(12),
        row_times=[],
    )
    assert gaps[0]["status"] == "pending"
    assert _empty == {}
    intervals, gaps = apply_backfill(
        stored_intervals={},
        stored_gaps=gaps,
        person_intervals={"person.alice": spans},
        candidate_gaps=[(on(8), on(10))],
        boot_time=boot,
        now=on(12),
        row_times=[on(7), on(11)],
    )
    assert gaps[0]["status"] == "filled"
    assert intervals["person.alice"][0]["start"] == "2020-01-01T08:30:00+00:00"


def on_day(day: int, hour: int, minute: int = 0) -> datetime:
    """Return a UTC timestamp on a January sample day."""
    return datetime(2020, 1, day, hour, minute, tzinfo=UTC)


def test_refill_covered_filled_gap_keeps_aged_out_history() -> None:
    """A covered filled gap is rebuilt; an older gap the log lost is kept."""
    old_gap = {
        "start": "2020-01-01T08:00:00+00:00",
        "end": "2020-01-01T10:00:00+00:00",
        "status": "filled",
    }
    recent_gap = {
        "start": "2020-01-02T08:00:00+00:00",
        "end": "2020-01-02T10:00:00+00:00",
        "status": "filled",
    }
    stored = {
        "person.alice": [
            {
                "start": "2020-01-01T08:15:00+00:00",
                "end": "2020-01-01T09:00:00+00:00",
            },
            {
                "start": "2020-01-02T08:15:00+00:00",
                "end": "2020-01-02T08:30:00+00:00",
            },
        ]
    }
    spans = build_person_intervals(
        [
            event(MAC_A, "connect", on_day(2, 8, 15)),
            event(MAC_A, "disconnect", on_day(2, 8, 30)),
            event(MAC_A, "connect", on_day(2, 8, 30)),
            event(MAC_A, "disconnect", on_day(2, 11)),
        ],
        {MAC_A},
        on_day(2, 12),
        timedelta(minutes=3),
    )
    intervals, gaps = apply_backfill(
        stored_intervals=stored,
        stored_gaps=[old_gap, recent_gap],
        person_intervals={"person.alice": spans},
        candidate_gaps=[],
        boot_time=boot_time_from_uptime(on_day(2, 12), 10 * 24 * 3600),
        now=on_day(2, 12),
        row_times=[on_day(2, 7), on_day(2, 11, 30)],
    )
    assert {gap["start"]: gap["status"] for gap in gaps} == {
        old_gap["start"]: "filled",
        recent_gap["start"]: "filled",
    }
    assert intervals["person.alice"] == [
        {
            "start": "2020-01-01T08:15:00+00:00",
            "end": "2020-01-01T09:00:00+00:00",
        },
        {
            "start": "2020-01-02T08:15:00+00:00",
            "end": "2020-01-02T10:00:00+00:00",
        },
    ]


def test_stored_empty_filled_gap_is_refilled() -> None:
    """A filled gap with no intervals is not skipped."""
    stored = mark_empty_filled_pending(
        [
            {
                "start": "2020-01-01T08:00:00+00:00",
                "end": "2020-01-01T10:00:00+00:00",
                "status": "filled",
            }
        ],
        {},
    )
    assert stored[0]["status"] == "pending"
    spans = build_person_intervals(
        [event(MAC_A, "connect", on(8, 15)), event(MAC_A, "disconnect", on(9))],
        {MAC_A},
        on(12),
        timedelta(minutes=3),
    )
    intervals, gaps = apply_backfill(
        stored_intervals={},
        stored_gaps=[
            {
                "start": "2020-01-01T08:00:00+00:00",
                "end": "2020-01-01T10:00:00+00:00",
                "status": "filled",
            }
        ],
        person_intervals={"person.alice": spans},
        candidate_gaps=[(on(8), on(10))],
        boot_time=boot_time_from_uptime(on(12), 10 * 24 * 3600),
        now=on(12),
        row_times=[on(8, 15), on(9)],
    )
    assert gaps[0]["status"] == "filled"
    assert intervals["person.alice"]


def test_unavailable_windows_and_retention() -> None:
    """Unavailable stretches close at the next real state and old data is dropped."""

    class State:
        def __init__(self, state: str, last_updated: datetime) -> None:
            self.state = state
            self.last_updated = last_updated

    windows = windows_from_states(
        [
            State("home", at(7)),
            State("unavailable", at(8)),
            State("unknown", at(8, 30)),
            State("home", at(9)),
            State("unavailable", at(11)),
        ],
        at(7),
        at(12),
    )
    assert windows == [(at(8), at(9))]

    intervals, gaps = apply_backfill(
        stored_intervals={
            "person.bob": [
                {
                    "start": "2026-09-01T00:00:00+00:00",
                    "end": "2026-09-01T01:00:00+00:00",
                }
            ]
        },
        stored_gaps=[
            {
                "start": "2026-09-01T00:00:00+00:00",
                "end": "2026-09-01T02:00:00+00:00",
                "status": "filled",
            }
        ],
        person_intervals={},
        candidate_gaps=[],
        boot_time=at(0),
        now=at(12),
    )
    assert intervals == {}
    assert gaps == []
