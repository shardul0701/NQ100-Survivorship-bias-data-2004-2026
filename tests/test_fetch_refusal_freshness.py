"""A refused official-source fetch is not stale data, until it outlasts the grace period.

From 2026-10-08 ir.nasdaq.com answered HTTP 403 to every request from the Actions
runner. Every run stayed green, because this repo had no stale gate, while the
freshness report blamed the crawler's markup. The same refusal hit the S&P 500
repo on 2026-12-01; this is the same fix (shardul0701/SP500-Survivorship-bias-data-2004-2026@5cf8cf1).
"""
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import sys

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import refresh_lib as R


def _iso(days_ago: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).replace(microsecond=0).isoformat()


@pytest.fixture
def meta(tmp_path, monkeypatch):
    import live_check
    monkeypatch.setattr(live_check, "required_session", lambda now: date(2026, 12, 21))
    monkeypatch.setattr(R, "METADATA_DIR", tmp_path)
    monkeypatch.setattr(R, "AUDIT_DIR", tmp_path)
    monkeypatch.setattr(R, "latest_yaml_change", lambda index: date.today().isoformat())
    return tmp_path


def _write(meta, fetch_state, live_status="pass"):
    (meta / "nq100_fetch_state.json").write_text(json.dumps(fetch_state), encoding="utf-8")
    (meta / "live_check_state.json").write_text(json.dumps(
        {"status": live_status, "checked_at": _iso(0), "last_pass_at": _iso(0),
         "sources": [{"reachable": True, "as_of": "2026-12-21"}]}),
        encoding="utf-8")


def _refused_run(last_ok):
    return {"fetched_at": _iso(0), "successful": False, "successful_fetches": 0,
            "failed_fetches": 3, "blocked_fetches": 3, "discovery_sources": 1,
            "crawled_urls": 0, "errors": ["403"] * 3, "last_successful_fetch_at": last_ok}


def test_dec21_stale_green_metadata_blocked(meta):
    _write(meta, _refused_run(_iso(18)))
    path = meta / "live_check_state.json"
    state = json.loads(path.read_text())
    state["sources"][0]["as_of"] = "2026-12-18"
    path.write_text(json.dumps(state))
    assert R.check_freshness("nq100")["confidence_level"] == "stale_or_incomplete"


def test_refused_fetch_with_fallback_error_blocks(meta):
    _write(meta, dict(_refused_run(_iso(18)), ndx_fallback={"error": "missing EOD"}))
    assert R.check_freshness("nq100")["confidence_level"] == "stale_or_incomplete"


def test_one_refused_run_within_grace_is_a_note_not_stale(meta):
    last_ok = _iso(3.2)                                   # 2026-11-27 -> 2026-12-01
    _write(meta, _refused_run(last_ok))
    out = R.check_freshness("nq100")
    assert out["confidence_level"] == "high"
    assert out["warnings"] == []
    assert out["latest_successful_fetch"] == last_ok
    assert any("refused every request this run (HTTP 401/403/429 on 3 of 3)" in n for n in out["notes"])


def test_a_standing_refusal_with_a_passing_live_check_is_high_but_live_check_only(meta):
    # 2026-12-13: ir.nasdaq.com refuses an honest client from a residential
    # connection too, so a refusal past the grace is a standing condition.
    _write(meta, _refused_run(_iso(R.FETCH_GRACE_DAYS + 5)))
    out = R.check_freshness("nq100")
    assert out["confidence_level"] == "high"
    assert out["warnings"] == []
    assert out["verification"] == "live_check_only"
    assert any("standing condition" in n for n in out["notes"])


def test_without_the_standing_flag_a_refusal_past_the_grace_is_still_stale(meta, monkeypatch):
    original = R.profile
    monkeypatch.setattr(R, "profile", lambda index: {
        k: v for k, v in original(index).items() if k != "refusal_is_standing"})
    _write(meta, _refused_run(_iso(R.FETCH_GRACE_DAYS + 0.5)))
    out = R.check_freshness("nq100")
    assert out["confidence_level"] == "stale_or_incomplete"
    assert any(w.startswith("no successful official-source fetch since") for w in out["warnings"])


def test_a_failure_that_is_not_a_refusal_is_still_stale(meta):
    state = {**_refused_run(_iso(R.FETCH_GRACE_DAYS + 0.5)), "blocked_fetches": 1}
    _write(meta, state)
    out = R.check_freshness("nq100")
    assert out["confidence_level"] == "stale_or_incomplete"
    assert out["verification"] == "official_and_live_check"


def test_a_successful_fetch_reports_official_verification(meta):
    _write(meta, {"fetched_at": _iso(0), "successful": True, "successful_fetches": 3,
                  "discovery_sources": 1, "crawled_urls": 9, "errors": []})
    assert R.check_freshness("nq100")["verification"] == "official_and_live_check"


def test_no_grace_when_the_live_check_does_not_pass(meta):
    _write(meta, _refused_run(_iso(1)), live_status="mismatch")
    out = R.check_freshness("nq100")
    assert out["confidence_level"] == "stale_or_incomplete"
    assert any("no successful official-source fetch since" in w for w in out["warnings"])


def test_refused_run_is_not_blamed_on_markup(meta):
    _write(meta, _refused_run(None))
    out = R.check_freshness("nq100")
    assert not any("markup" in w for w in out["warnings"])
    assert any("last successful official fetch never" in n for n in out["notes"])


def test_a_blind_crawler_is_still_reported(meta):
    # Pages fetched fine, but discovery found nothing beyond the seeds: the
    # original reason for the markup warning, which must survive this change.
    _write(meta, {"fetched_at": _iso(0), "successful": True, "successful_fetches": 4,
                  "failed_fetches": 0, "blocked_fetches": 0, "discovery_sources": 1,
                  "crawled_urls": 0, "errors": []})
    out = R.check_freshness("nq100")
    assert any("not matching the archive's markup" in w for w in out["warnings"])


def test_old_format_state_still_reads(meta):
    # A state written before this change has no last_successful_fetch_at.
    _write(meta, {"fetched_at": _iso(1), "successful": True, "successful_fetches": 3,
                  "discovery_sources": 1, "crawled_urls": 9, "errors": []})
    out = R.check_freshness("nq100")
    assert out["confidence_level"] == "high"
    assert out["latest_successful_fetch"] is not None


def test_fetch_records_refusals_and_carries_the_last_success(tmp_path, monkeypatch):
    registry = R.METADATA_DIR / "source_registry.yaml"
    (tmp_path / "source_registry.yaml").write_bytes(registry.read_bytes())
    monkeypatch.setattr(R, "METADATA_DIR", tmp_path)
    monkeypatch.setattr(R, "AUDIT_DIR", tmp_path)
    original = R.profile
    monkeypatch.setattr(R, "profile", lambda index: {**original(index), "candidate_file": tmp_path / "c.csv"})
    previous = "2026-11-27T20:17:03+00:00"
    (tmp_path / "nq100_fetch_state.json").write_text(json.dumps(
        {"fetched_at": previous, "successful": True, "successful_fetches": 3}), encoding="utf-8")

    def refuse(session, url):
        response = requests.Response()
        response.status_code = 403
        response.url = url
        raise requests.HTTPError(f"403 Client Error: Forbidden for url: {url}", response=response)
    monkeypatch.setattr(R, "fetch_url", refuse)
    R.fetch_official_candidates("nq100")
    state = json.loads((tmp_path / "nq100_fetch_state.json").read_text(encoding="utf-8"))
    assert state["successful"] is False
    assert state["failed_fetches"] == state["blocked_fetches"] > 0
    assert state["last_successful_fetch_at"] == previous
