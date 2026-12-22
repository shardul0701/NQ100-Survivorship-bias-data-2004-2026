from datetime import date, datetime, timezone
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import live_check as live
import fetch_official_nq100_announcements as fetch

FRI = date(2026, 12, 18)
MON = date(2026, 12, 21)
NOW = datetime(2026, 12, 21, 20, 14, tzinfo=timezone.utc)


def test_reconstitution_boundary():
    old = live.pit_members("nq100", FRI)
    assert live.pit_members("nq100", date(2026, 12, 20)) == old
    new = live.pit_members("nq100", MON)
    assert len(old) == len(new) == 101
    assert new - old == {"ANT", "GM", "HLT", "KMB", "MDLN"}
    assert old - new == {"ALNY", "CRWV", "DXCM", "MCHP", "ODFL"}


def test_session_open_weekend_and_holiday():
    assert live.required_session(NOW.replace(hour=14, minute=29)) == FRI
    assert live.required_session(NOW.replace(hour=14, minute=30)) == MON
    assert live.required_session(NOW.replace(day=20)) == FRI
    assert live.required_session(NOW.replace(day=25)) == date(2026, 12, 24)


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


def test_fallback_rejects_previous_session(monkeypatch):
    monkeypatch.setattr(fetch, "fetch_nasdaq_index",
                        lambda day: (live.pit_members("nq100", FRI), FRI, "fixture"))
    with pytest.raises(ValueError, match="Expected"):
        fetch.dated_fallback(NOW)


def test_release_gate_rejects_old_green_report(monkeypatch, tmp_path):
    import json
    from gate_freshness import gate
    monkeypatch.setattr(live, "required_session", lambda now: MON)
    path = tmp_path / "report.json"
    for day, result in [(None, 1), (str(FRI), 1), (str(MON), 0)]:
        path.write_text(json.dumps(dict(index_name="Nasdaq-100", confidence_level="high",
                                        live_check_status="pass", official_roster_as_of=day)))
        assert gate(path) == result
