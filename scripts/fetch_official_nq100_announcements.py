#!/usr/bin/env python3
"""Fetch and parse official Nasdaq-100 membership announcements."""

import json
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from refresh_lib import METADATA_DIR, fetch_official_candidates
from live_check import fetch_nasdaq_index, required_session, pit_members


def dated_fallback(now):
    """Collect dated evidence for review. Never infer announcement dates."""
    session = required_session(now)
    # Start from today (New York) and take the newest published list; it must be
    # at least the required session.
    members, day, url = fetch_nasdaq_index(now.astimezone(ZoneInfo("America/New_York")).date())
    if day < session or not 95 <= len(members) <= 110:
        raise ValueError(f"Expected {session} or later NDX roster, got {day} ({len(members)} names)")
    pit = pit_members("nq100", day)
    return dict(source=url, as_of=str(day), count=len(members),
                missing_from_pit=sorted(members - pit), extra_in_pit=sorted(pit - members))


if __name__ == "__main__":
    rows = fetch_official_candidates("nq100")
    path = METADATA_DIR / "nq100_fetch_state.json"
    state = json.loads(path.read_text(encoding="utf-8"))
    if not state["successful"]:
        print("::warning::Announcement fetch failed. Checking Nasdaq's dated NDX weights.")
        try:
            state["ndx_fallback"] = dated_fallback(datetime.now(timezone.utc))
        except Exception as exc:
            state["ndx_fallback"] = {"error": str(exc)[:300]}
        print(state["ndx_fallback"])
        path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {len(rows)} Nasdaq-100 candidate change(s).")
