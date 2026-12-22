#!/usr/bin/env python3
"""Fail a release when the generated freshness report is absent or unhealthy."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path


REPORT = Path(__file__).resolve().parents[1] / "metadata" / "data_freshness.json"


def gate(report: Path = REPORT) -> int:
    try:
        state = json.loads(report.read_text(encoding="utf-8"))
        if not isinstance(state, dict):
            raise ValueError("freshness report must be a JSON object")
    except (OSError, ValueError) as exc:
        print(f"::error::Freshness is unknown: {report}: {exc}")
        return 1
    if state.get("confidence_level") != "high":
        print(f"::error::Freshness is {state.get('confidence_level', 'unknown')}; release blocked.")
        for warning in state.get("warnings") or []:
            print(f"::error::{warning}")
        return 1
    if state.get("index_name") == "Nasdaq-100":
        from live_check import required_session
        expected = required_session(datetime.now(timezone.utc)).isoformat()
        if (state.get("official_roster_as_of") or "") < expected or state.get("live_check_status") != "pass":
            print(f"::error::No verified Nasdaq roster for {expected} or later")
            return 1
    print("Freshness gate passed: high confidence.")
    return 0


if __name__ == "__main__":
    raise SystemExit(gate())
