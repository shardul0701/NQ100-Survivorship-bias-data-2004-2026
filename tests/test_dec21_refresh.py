from datetime import date, datetime, timezone
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import live_check as live
import fetch_official_nq100_announcements as fetch

FRI = date(2026, 12, 18)
MON = date(2026, 12, 21)
TUE = date(2026, 12, 22)
NOW = datetime(2026, 12, 21, 20, 14, tzinfo=timezone.utc)      # Mon 15:14 ET, mid-session
FAILED_RUN = datetime(2026, 12, 22, 17, 57, 47, tzinfo=timezone.utc)  # Tue 12:57 ET, run 51129611363


def test_reconstitution_boundary():
    old = live.pit_members("nq100", FRI)
    assert live.pit_members("nq100", date(2026, 12, 20)) == old
    new = live.pit_members("nq100", MON)
    assert len(old) == len(new) == 101
    assert new - old == {"ANT", "GM", "HLT", "KMB", "MDLN"}
    assert old - new == {"ALNY", "CRWV", "DXCM", "MCHP", "ODFL"}


def test_current_session_opens_at_the_bell():
    assert live.current_session(NOW.replace(hour=14, minute=29)) == FRI
    assert live.current_session(NOW.replace(hour=14, minute=30)) == MON
    assert live.current_session(NOW.replace(day=20)) == FRI


@pytest.mark.parametrize("when,expected", [
    (datetime(2026, 12, 21, 14, 29, tzinfo=timezone.utc), FRI),  # Mon before the open
    (NOW, FRI),                                                  # Mon mid-session: no Mon list yet
    (datetime(2026, 12, 21, 23, 17, tzinfo=timezone.utc), FRI),  # Mon evening cron
    (datetime(2026, 12, 22, 4, 59, tzinfo=timezone.utc), FRI),   # Mon 23:59 ET
    (datetime(2026, 12, 22, 5, 0, tzinfo=timezone.utc), MON),    # Tue 00:00 ET: Mon close + 8 h
    (FAILED_RUN, MON),                                           # the run that failed on PR #13's rule
    (datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc), FRI),   # weekend
    (datetime(2026, 12, 25, 15, 0, tzinfo=timezone.utc), date(2026, 12, 24)),  # holiday after an early close
])
def test_required_session_waits_for_closing_weights(when, expected):
    assert live.required_session(when) == expected


def test_a_newer_roster_is_accepted_and_an_older_one_is_not():
    off = lambda day: [dict(reachable=True, as_of=str(day))]
    assert live.coverage_problem(off(MON), FAILED_RUN) == ""
    assert live.coverage_problem(off(TUE), FAILED_RUN) == ""
    assert "required session 2026-12-21" in live.coverage_problem(off(FRI), FAILED_RUN)
    assert live.coverage_problem(off(MON), NOW) == ""   # Mon's list published early: fine


def test_advisory_cannot_write_or_certify_membership():
    src = [dict(reachable=True, as_of=str(FRI)),
           dict(reachable=True, name="community", as_of=str(MON), missing_from_pit=["ANT"])]
    assert "Newer" in live.coverage_problem(src, NOW.replace(hour=11))


@pytest.mark.parametrize("day,book,status", [
    (FRI, FRI, "unverified"), (MON, FRI, "mismatch"), (MON, MON, "pass")])
def test_same_count_is_insufficient(tmp_path, monkeypatch, day, book, status):
    monkeypatch.setattr(live, "STATE_FILE", tmp_path / "live.json")
    monkeypatch.setattr(live, "required_session", lambda now: MON)
    for name in live.SOURCES:
        monkeypatch.setitem(live.SOURCES, name,
                            lambda: (live.pit_members("nq100", book), day, "fixture"))
    state = live.run_check("nq100")
    assert state["status"] == status
    assert live.needs_attention(state) == (status != "pass")
    assert bool(state["last_pass_at"]) == (status == "pass")


def test_fallback_rejects_a_roster_older_than_required(monkeypatch):
    monkeypatch.setattr(fetch, "fetch_nasdaq_index",
                        lambda day: (live.pit_members("nq100", FRI), FRI, "fixture"))
    with pytest.raises(ValueError, match="Expected"):
        fetch.dated_fallback(FAILED_RUN)


def test_fallback_accepts_the_previous_session_during_the_day(monkeypatch):
    asked = []
    monkeypatch.setattr(fetch, "fetch_nasdaq_index",
                        lambda day: (asked.append(day), (live.pit_members("nq100", MON), MON, "fixture"))[1])
    out = fetch.dated_fallback(FAILED_RUN)
    assert asked == [TUE] and out["as_of"] == str(MON)
    assert out["missing_from_pit"] == out["extra_in_pit"] == []


def test_failed_run_51129611363_now_passes(tmp_path, monkeypatch):
    """Tue 12:57 ET, Nasdaq's newest list is Monday's and matches the YAML."""
    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return FAILED_RUN.astimezone(tz) if tz else FAILED_RUN.replace(tzinfo=None)
    monkeypatch.setattr(live, "datetime", Frozen)
    monkeypatch.setattr(live, "STATE_FILE", tmp_path / "live.json")
    for name in live.SOURCES:
        monkeypatch.setitem(live.SOURCES, name,
                            lambda: (live.pit_members("nq100", MON), MON, "fixture"))
    state = live.run_check("nq100")
    assert state["status"] == "pass" and state["coverage_problem"] == ""
    assert state["pit_count_today"] == 101


def test_release_gate_rejects_old_green_report(monkeypatch, tmp_path):
    import json
    from gate_freshness import gate
    monkeypatch.setattr(live, "required_session", lambda now: MON)
    path = tmp_path / "report.json"
    for day, result in [(None, 1), (str(FRI), 1), (str(MON), 0), (str(TUE), 0)]:
        path.write_text(json.dumps(dict(index_name="Nasdaq-100", confidence_level="high",
                                        live_check_status="pass", official_roster_as_of=day)))
        assert gate(path) == result
