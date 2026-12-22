"""Daily backstop: diff the PIT YAML against the index's CURRENT official member list.

Why this exists
---------------
The release crawler can only add what it can find and parse. In 2026 it missed
five Nasdaq-100 events, and nothing reported any of them:

* Lumentum-for-CoStar (05-18) -- release missing from the IR archive listing,
  and "CoStar Group, Inc." broke the sentence-scoped parser;
* Moderna-for-WBD (10-09) -- "( Nasdaq : MRNA)" defeated the ticker pattern;
* the HONA spin-off (06-29), the EA take-private (08-04) and the KHC move to
  NYSE (09-14) -- none of which is ever announced as a press release.

Every one of them is visible in a single comparison: what the index provider
says the members are TODAY versus what the YAML says they are today. A
one-for-one swap keeps the count at 101, so a count check cannot see it; a
name-level diff can. This module is that diff. It is deliberately independent
of the crawler -- it shares no parsing with it -- so a blind crawler cannot
also blind the check.

Nasdaq requires exact session membership. S&P retains its weekday tolerance.
"""

from __future__ import annotations

import io
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests
import yaml

ROOT = Path(__file__).resolve().parents[1]
METADATA_DIR = ROOT / "metadata"
STATE_FILE = METADATA_DIR / "live_check_state.json"

PROFILES = {
    "nq100": {
        "index_name": "Nasdaq-100",
        "data_dir": ROOT / "src" / "nasdaq_100_ticker_history",
        "filename": "n100-ticker-changes-{year}.yaml",
        "min_members": 95,
        "max_members": 110,
        # Nasdaq's index site (Global Index Watch): the index team's own member
        # list. Replaced api.nasdaq.com on 2026-12-13, which answers only a
        # client posing as a browser (it times out for an honest one, also from
        # GitHub runners). QQQ's holdings are the independent cross-check.
        "official": "nasdaq_index",
        "advisory": ["invesco_qqq", "upstream_n100tickers"],
    },
    "sp500": {
        "index_name": "S&P 500",
        "data_dir": ROOT / "src" / "sp500_ticker_history",
        "filename": "sp500-ticker-changes-{year}.yaml",
        "min_members": 490,
        "max_members": 520,
        "official": "ssga_spy",
        "advisory": [],
    },
}

# Every source is fetched with an honest identity; none of them needs a browser
# disguise (checked 2026-12-13 from a laptop and from a GitHub-hosted runner).
HONEST_UA = "PITMembershipRefresh/1.0 (live constituent check; https://github.com/shardul0701)"
# A transient failure (timeout, reset, 5xx) is retried; a refusal (401/403/429)
# is not, so a block is reported instead of hammered.
RETRY_DELAYS_SECONDS = (10, 30)


def request_with_retry(method: str, url: str, timeout: int = 45, **kwargs):
    import time

    headers = {"User-Agent": HONEST_UA, **kwargs.pop("headers", {})}
    for delay in (*RETRY_DELAYS_SECONDS, None):
        try:
            resp = requests.request(method, url, headers=headers, timeout=timeout, **kwargs)
            if resp.status_code < 500 or delay is None:
                return resp
        except (requests.ConnectionError, requests.Timeout):
            if delay is None:
                raise
        time.sleep(delay)
    raise AssertionError("unreachable")

TICKER_SHAPE = re.compile(r"^[A-Z][A-Z0-9.\-/ ]{0,11}$")


@dataclass
class SourceResult:
    name: str
    url: str
    role: str  # "official" gates the status; "advisory" is reported only
    reachable: bool = False
    as_of: str | None = None
    count: int = 0
    error: str | None = None
    missing_from_pit: list[str] = field(default_factory=list)
    extra_in_pit: list[str] = field(default_factory=list)
    window: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------- #
# Ticker comparison
# --------------------------------------------------------------------------- #
def load_aliases() -> dict[str, str]:
    path = METADATA_DIR / "ticker_mapping.yaml"
    if not path.exists():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return {str(k).upper(): str(v).upper() for k, v in (data.get("aliases") or {}).items()}


def compare_key(ticker: str, aliases: dict[str, str]) -> str:
    """Share-class punctuation differs by publisher (BRK.B / BRK-B / BRK/B /
    "BRK B"); strip it so only a genuinely different symbol counts."""
    t = str(ticker).strip().upper()
    t = aliases.get(t, t)
    return re.sub(r"[.\-/ ]", "", t)


# --------------------------------------------------------------------------- #
# PIT membership from this repository's YAML
# --------------------------------------------------------------------------- #
def members_from_yaml(data: dict, on: date) -> set[str]:
    members = set(data.get("tickers_on_Jan_1") or [])
    for key, entry in sorted((data.get("changes") or {}).items(), key=lambda kv: str(kv[0])):
        if str(key) > on.isoformat():
            break
        entry = entry or {}
        members -= set(entry.get("difference") or [])
        members |= set(entry.get("union") or [])
    return members


def pit_members(index: str, on: date) -> set[str]:
    prof = PROFILES[index]
    path = prof["data_dir"] / prof["filename"].format(year=on.year)
    if path.exists():
        return members_from_yaml(yaml.safe_load(path.read_text(encoding="utf-8")) or {}, on)
    # The window around Dec 31 reaches into a year whose file rollover_year
    # has not created yet; its membership is last year's final state.
    prev = prof["data_dir"] / prof["filename"].format(year=on.year - 1)
    if not prev.exists():
        raise FileNotFoundError(f"no PIT YAML for {on.year} or {on.year - 1}")
    return members_from_yaml(
        yaml.safe_load(prev.read_text(encoding="utf-8")) or {}, date(on.year - 1, 12, 31)
    )


def weekday_window(as_of: date, back: int = 1, forward: int = 2) -> list[date]:
    def step(d: date, n: int) -> date:
        sign = 1 if n > 0 else -1
        for _ in range(abs(n)):
            d += timedelta(days=sign)
            while d.weekday() >= 5:
                d += timedelta(days=sign)
        return d

    out = [step(as_of, -i) for i in range(back, 0, -1)] + [as_of]
    out += [step(as_of, i) for i in range(1, forward + 1)]
    return out


def persistent_diff(
    members_on, live: set[str], as_of: date, aliases: dict[str, str]
) -> tuple[list[str], list[str], list[str]]:
    """Names that disagree with the YAML on every day of the tolerance window.

    members_on(day) -> set of YAML members that day.
    """
    window = weekday_window(as_of)
    live_keys = {compare_key(t, aliases): t for t in live}
    missing: set[str] | None = None
    extra: set[str] | None = None
    for day in window:
        pit = {compare_key(t, aliases): t for t in members_on(day)}
        day_missing = {live_keys[k] for k in live_keys.keys() - pit.keys()}
        day_extra = {pit[k] for k in pit.keys() - live_keys.keys()}
        missing = day_missing if missing is None else missing & day_missing
        extra = day_extra if extra is None else extra & day_extra
    return sorted(missing or ()), sorted(extra or ()), [d.isoformat() for d in window]


# --------------------------------------------------------------------------- #
# Live sources
# --------------------------------------------------------------------------- #
NASDAQ_INDEX_URL = "https://indexes.nasdaqomx.com/Index/WeightingData"
NASDAQ_LOOKBACK_DAYS = 7


def nasdaq_index_members(rows: list) -> set[str]:
    return {str(r["Symbol"]).strip().upper() for r in rows if r.get("Symbol")}


def fetch_nasdaq_index(today: date | None = None) -> tuple[set[str], date, str]:
    """The Nasdaq-100 as Nasdaq's index team publishes it, for the latest trade
    date that has data. The endpoint answers per trade date and returns an empty
    list for weekends, holidays and a session whose close hasn't happened yet,
    so walk back to the newest non-empty day."""
    day = today or date.today()
    for _ in range(NASDAQ_LOOKBACK_DAYS + 1):
        resp = request_with_retry(
            "POST", NASDAQ_INDEX_URL,
            data={"id": "NDX", "tradeDate": f"{day.isoformat()}T00:00:00.000", "timeOfDay": "EOD"},
        )
        resp.raise_for_status()
        members = nasdaq_index_members((resp.json() or {}).get("aaData") or [])
        if members:
            return members, day, f"{NASDAQ_INDEX_URL} (NDX, EOD {day})"
        day -= timedelta(days=1)
    raise ValueError(f"no Nasdaq-100 weighting data in the last {NASDAQ_LOOKBACK_DAYS} days")


INVESCO_QQQ_URL = (
    "https://dng-api.invesco.com/cache/v1/accounts/en_US/shareclasses/QQQ/holdings/fund"
    "?idType=ticker&productType=ETF"
)


def invesco_equity_tickers(payload: dict) -> set[str]:
    """Stocks and ADRs only: the file also carries the index future, currencies,
    collateral and synthetic cash."""
    out = set()
    for h in payload.get("holdings") or []:
        kind = str(h.get("securityTypeName") or "")
        if h.get("ticker") and (kind == "Common Stock" or kind.startswith("American Depository Receipt")):
            out.add(str(h["ticker"]).strip().upper())
    return out


def fetch_invesco_qqq() -> tuple[set[str], date, str]:
    """QQQ's daily holdings: the Nasdaq-100 as the largest tracker holds it."""
    # Say what we accept: GitHub's runners got 406 Not Acceptable without it
    # (2026-12-22), while the same request from elsewhere returned JSON.
    resp = request_with_retry("GET", INVESCO_QQQ_URL, headers={"Accept": "application/json"})
    resp.raise_for_status()
    payload = json.loads(resp.text)
    stamp = payload.get("effectiveBusinessDate") or payload.get("effectiveDate")
    as_of = date.fromisoformat(str(stamp)[:10]) if stamp else date.today()
    return invesco_equity_tickers(payload), as_of, INVESCO_QQQ_URL


def fetch_upstream_n100tickers() -> tuple[set[str], date, str]:
    """Community cross-check (jmccarrell/n100tickers, this dataset's 2015+
    base). A newer disagreement requires confirmation from Nasdaq."""
    from zoneinfo import ZoneInfo
    as_of = datetime.now(ZoneInfo("America/New_York")).date()
    url = (
        "https://raw.githubusercontent.com/jmccarrell/n100tickers/main/src/"
        f"nasdaq_100_ticker_history/n100-ticker-changes-{as_of.year}.yaml"
    )
    resp = requests.get(url, timeout=30)
    resp.raise_for_status()
    return members_from_yaml(yaml.safe_load(resp.text) or {}, as_of), as_of, url


def fetch_ssga_spy() -> tuple[set[str], date, str]:
    """SPY's daily holdings file: the S&P 500 as State Street holds it today."""
    from openpyxl import load_workbook

    url = (
        "https://www.ssga.com/us/en/intermediary/library-content/products/"
        "fund-data/etfs/us/holdings-daily-us-en-spy.xlsx"
    )
    resp = request_with_retry("GET", url, timeout=60)
    resp.raise_for_status()
    sheet = load_workbook(io.BytesIO(resp.content), read_only=True, data_only=True).active
    rows = [list(r) for r in sheet.iter_rows(values_only=True)]
    as_of = None
    header = None
    for i, row in enumerate(rows):
        for cell in row:
            m = re.search(r"As of\s+(\d{1,2}-[A-Za-z]{3}-\d{4})", str(cell or ""))
            if m and as_of is None:
                as_of = datetime.strptime(m.group(1), "%d-%b-%Y").date()
        if row and str(row[0] or "").strip() == "Name":
            header = i
            break
    if header is None:
        raise ValueError("SPY holdings: no 'Name' header row")
    cols = [str(c or "").strip() for c in rows[header]]
    t_col, n_col = cols.index("Ticker"), cols.index("Name")
    tickers = set()
    for row in rows[header + 1 :]:
        if len(row) <= t_col or row[t_col] is None:
            continue
        ticker = str(row[t_col]).strip().upper()
        name = str(row[n_col] or "").upper()
        if not TICKER_SHAPE.match(ticker) or "CASH" in ticker or "CASH" in name:
            continue
        tickers.add(ticker)
    return tickers, as_of or date.today(), url


SOURCES = {
    "nasdaq_index": fetch_nasdaq_index,
    "invesco_qqq": fetch_invesco_qqq,
    "upstream_n100tickers": fetch_upstream_n100tickers,
    "ssga_spy": fetch_ssga_spy,
}


# --------------------------------------------------------------------------- #
# Run
# --------------------------------------------------------------------------- #
# Nasdaq publishes a session's closing (EOD) NDX weights only after that
# session's close: during the session the endpoint returns an empty list for the
# day (verified 2026-12-22 12:57 ET), and the 2026-12-21 list was out by 22:56 ET.
# Until this long after a session's close, the previous session's list is still
# the newest one that can exist, so it still counts as current.
NDX_EOD_PUBLICATION_LAG = timedelta(hours=8)


def _nasdaq_sessions(now: datetime):
    from zoneinfo import ZoneInfo
    import pandas_market_calendars as calendars
    day = now.astimezone(ZoneInfo("America/New_York")).date()
    return calendars.get_calendar("NASDAQ").schedule(day - timedelta(days=14), day)


def current_session(now: datetime) -> date:
    """The latest session that has opened (what "today" means for membership)."""
    sessions = _nasdaq_sessions(now)
    return sessions.index[sessions.market_open <= now][-1].date()


def required_session(now: datetime) -> date:
    """The oldest Nasdaq roster date that still counts as current.

    It is the latest session whose closing weights should be published by now,
    i.e. whose close was at least NDX_EOD_PUBLICATION_LAG ago. A newer roster
    (the current session's, once Nasdaq has published it) is accepted too.

    Requiring the current session from the opening bell (PR #13) failed every
    run made during the day, because that session's list doesn't exist until
    after its close, and GitHub starts the 11:17 UTC cron hours late.
    """
    sessions = _nasdaq_sessions(now)
    return sessions.index[sessions.market_close + NDX_EOD_PUBLICATION_LAG <= now][-1].date()


def coverage_problem(sources: list[dict], now: datetime) -> str:
    off = (sources or [{}])[0]
    if not off.get("reachable") or not off.get("as_of"):
        return "No dated Nasdaq roster available"
    as_of = date.fromisoformat(off["as_of"])
    expected = required_session(now)
    if as_of < expected:
        return (f"Nasdaq roster dated {as_of}, required session {expected} or later "
                f"(its closing weights should be published by now)")
    for src in sources[1:]:
        if (src.get("reachable") and (src.get("as_of") or "") > off["as_of"]
                and (src.get("missing_from_pit") or src.get("extra_in_pit"))):
            return f"Newer {src['name']} roster disagrees as of {src['as_of']}"
    return ""


def run_check(index: str) -> dict:
    prof = PROFILES[index]
    aliases = load_aliases()
    results: list[SourceResult] = []
    plan = [(prof["official"], "official")] + [(n, "advisory") for n in prof["advisory"]]
    for name, role in plan:
        res = SourceResult(name=name, url="", role=role)
        try:
            live, as_of, url = SOURCES[name]()
            res.url, res.as_of, res.count = url, as_of.isoformat(), len(live)
            if not prof["min_members"] <= len(live) <= prof["max_members"]:
                raise ValueError(
                    f"{len(live)} members is outside the plausible "
                    f"{prof['min_members']}-{prof['max_members']} range -- the "
                    f"source format probably changed"
                )
            if index == "nq100":
                pit = {compare_key(t, aliases): t for t in pit_members(index, as_of)}
                actual = {compare_key(t, aliases): t for t in live}
                res.missing_from_pit = sorted(actual[k] for k in actual.keys() - pit.keys())
                res.extra_in_pit = sorted(pit[k] for k in pit.keys() - actual.keys())
                res.window = [as_of.isoformat()]
            else:
                res.missing_from_pit, res.extra_in_pit, res.window = persistent_diff(
                    lambda day: pit_members(index, day), live, as_of, aliases
                )
            res.reachable = True
        except Exception as exc:  # recorded, never swallowed: see status below
            res.error = f"{type(exc).__name__}: {exc}"[:300]
        results.append(res)

    official = results[0]
    if not official.reachable:
        status = "source_error"
    elif official.missing_from_pit or official.extra_in_pit:
        status = "mismatch"
    else:
        status = "pass"
    now = datetime.now(timezone.utc)
    sources = [asdict(r) for r in results]
    problem = coverage_problem(sources, now) if index == "nq100" else ""
    if problem and status == "pass":
        status = "unverified"
    today = current_session(now) if index == "nq100" else date.today()
    state = {
        "index_name": prof["index_name"],
        "checked_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "status": status,
        "pit_count_today": len(pit_members(index, today)),
        "official_source": official.name,
        "sources": sources,
        "coverage_problem": problem,
    }
    METADATA_DIR.mkdir(parents=True, exist_ok=True)
    previous = load_state()
    if status == "pass":
        state["last_pass_at"] = state["checked_at"]
    else:
        state["last_pass_at"] = (previous or {}).get("last_pass_at")
    STATE_FILE.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    return state


def load_state() -> dict | None:
    if not STATE_FILE.exists():
        return None
    return json.loads(STATE_FILE.read_text(encoding="utf-8"))


# A single unreachable fetch is usually the provider, not us; a name-level
# disagreement never is. Mismatches alert immediately; an unreachable official
# source alerts once it has gone this long without a passing check.
SOURCE_ERROR_GRACE_DAYS = 3


def needs_attention(state: dict, now: datetime | None = None) -> bool:
    if state.get("coverage_problem") or state["status"] in ("mismatch", "unverified"):
        return True
    if state["status"] != "source_error":
        return False
    last = state.get("last_pass_at")
    if not last:
        return True
    now = now or datetime.now(timezone.utc)
    return (now - datetime.fromisoformat(last)).days >= SOURCE_ERROR_GRACE_DAYS


def render_issue(state: dict) -> tuple[str, str]:
    """Title and Markdown body for the live-check alert."""
    name = state["index_name"]
    off = state["sources"][0]
    if state["status"] == "mismatch":
        title = f"[live-check] {name} PIT disagrees with the official current member list"
    else:
        title = f"[live-check] {name} official member list could not be checked"
    lines = [
        f"**Status:** `{state['status']}` · checked {state['checked_at']} · "
        f"PIT members today: {state['pit_count_today']}",
        "",
        f"Official source `{off['name']}` ({off['url'] or 'n/a'}) as of "
        f"{off['as_of'] or 'n/a'}, {off['count']} members.",
        "",
    ]
    if state.get("coverage_problem"):
        lines += [state["coverage_problem"], ""]
    if state["status"] == "unverified":
        lines += ["Confirm the session with Nasdaq before changing the roster."]
    if off["error"]:
        lines += [f"Fetch error: `{off['error']}`", ""]
    if off["missing_from_pit"] or off["extra_in_pit"]:
        lines += [
            "| | Tickers |",
            "|---|---|",
            f"| In the official list, **missing from the YAML** | "
            f"{', '.join(off['missing_from_pit']) or '-'} |",
            f"| In the YAML, **not in the official list** | "
            f"{', '.join(off['extra_in_pit']) or '-'} |",
            "",
            (f"Exact membership comparison for {off['as_of']}." if len(off["window"]) == 1
             else f"Persistent differences over {off['window'][0]} .. {off['window'][-1]}."),
            "",
        ]
    for adv in state["sources"][1:]:
        if adv["reachable"]:
            lines.append(
                f"Advisory `{adv['name']}` (as of {adv['as_of']}): missing from YAML "
                f"{adv['missing_from_pit'] or '-'}, extra in YAML {adv['extra_in_pit'] or '-'}."
            )
        else:
            lines.append(f"Advisory `{adv['name']}` unreachable: `{adv['error']}`.")
    if state["status"] == "unverified":
        return title, "\n".join(lines)
    lines += [
        "",
        "**To fix:** add a dated change entry for each name to the yearly YAML. "
        "Use `source_url` when an official release exists; spin-offs, take-privates "
        "and exchange transfers have none, so record `evidence_url` + `evidence_note` "
        "instead. The issue closes itself on the first run that passes.",
    ]
    return title, "\n".join(lines)
