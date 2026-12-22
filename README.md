# Nasdaq-100 Point-in-Time Universe Files, 2004-2026

### Session verification

Weekday refreshes run at 11:17 and 23:17 UTC. If the IR archive refuses discovery,
the job stops requesting archive pages and checks Nasdaq Global Index Watch NDX
closing membership. This fallback can verify effective membership but cannot
discover future announcements. Review differences before editing the YAML.

Check `metadata/data_freshness.json` for `official_roster_as_of` and
`announcement_fetch_success`. A passing roster may have `live_check_only`
verification. Nasdaq publishes a session's closing list only after its close,
so until 8 hours after a session's close the preceding session's list still
counts as current; after that, that session's list (or a newer one) is required.
A check therefore never accepts a list older than the newest one Nasdaq could
have published, and runs made during the trading day don't block.
A newer conflicting advisory list also blocks confirmation. Run
`python scripts/gate_freshness.py` before using cached reports.

This repository provides yearly YAML files for a point-in-time Nasdaq-100 universe used in backtesting.

The purpose is to avoid survivorship bias by letting a backtest ask:

> Which tickers were in the Nasdaq-100 on the signal date?

Instead of using today's Nasdaq-100 constituents for every historical date.

## Folder structure

```text
src/nasdaq_100_ticker_history/
  n100-ticker-changes-2004.yaml
  n100-ticker-changes-2005.yaml
  ...
  n100-ticker-changes-2026.yaml

scripts/
  build_universe.py
  validate_yaml.py
  audit_membership.py

source_notes.json
licenses/
  jmccarrell_n100tickers_LICENSE
```

## Data quality levels

### 2015-2026

The 2015-2026 YAML files are copied from [`jmccarrell/n100tickers`](https://github.com/jmccarrell/n100tickers), which describes itself as an API for current and limited historical Nasdaq-100 ticker membership. The upstream README says accurate coverage is provided from Jan. 1, 2015 through at least Apr. 29, 2026.

### 2004-2014

The 2004-2014 YAML files are reconstructed historical backfill files. They were built by rolling membership backward from the upstream Jan. 1, 2015 anchor and applying public historical add/remove events.

Treat this section as **research-grade**, not paid-vendor-grade. Before using it for serious strategy claims, audit each event against primary Nasdaq announcements, SEC/company releases, or a licensed constituent-history database.

## YAML format

Each file follows the same general structure as the upstream repo:

```yaml
---
year: 2015
tickers_on_Jan_1:
  - AAPL
  - MSFT
changes:
  '2015-03-23':
    difference:
      - EQIX
    union:
      - WBA
```

- `tickers_on_Jan_1` is the point-in-time ticker list on January 1 of that year.
- `changes` are effective-date changes during that year.
- `difference` means tickers removed from the universe.
- `union` means tickers added to the universe.

## How to validate the files

Install dependencies:

```bash
pip install -r requirements.txt
```

Run validation:

```bash
python scripts/validate_yaml.py
```

This checks:

- each file parses as YAML
- required fields exist
- ticker lists have no duplicates
- applying year `Y` changes produces year `Y+1` Jan. 1 membership

## Official-source refresh

The repository includes a fail-closed daily (weekday) refresh that checks official Nasdaq
sources, compares the YAML with Nasdaq's live constituent list, raises GitHub issues when they
disagree, retains raw snapshots and audit reports, and opens a pull request for manual review:

```bash
python scripts/fetch_official_nq100_announcements.py
python scripts/update_membership_yaml.py --index nq100 --dry-run
python scripts/validate_membership.py --index nq100
python scripts/audit_membership_update.py
python scripts/check_live_constituents.py --index nq100
python scripts/check_freshness.py --index nq100
```

See `MERGE_OR_REFRESH_SPEC.md` for the source registry, confidence rules, correction mode,
validation behavior, the live check, alerts, year rollover, and pull-request workflow.

## How to get the universe for a date

Example:

```bash
python scripts/build_universe.py --date 2018-06-01
```

Save to CSV:

```bash
python scripts/build_universe.py --date 2018-06-01 --output universe_2018_06_01.csv
```

Use in Python:

```python
from scripts.build_universe import tickers_as_of

universe = tickers_as_of("2018-06-01")
```

## Important ticker-normalization notes

The open-source upstream files use modern/current ticker conventions in some places. Examples:

- `BKNG` is used for historical Booking/Priceline exposure, even though the ticker was historically `PCLN` before the rename.
- `MNST/HANS` requires care around the Hansen Natural to Monster Beverage rename.
- `KFT/MDLZ/KRFT` needs care around the Kraft/Mondelez split and ticker changes.

See `source_notes.json` for more details.

## Suggested usage in a backtest

Do this:

```python
universe = tickers_as_of(signal_date)
```

Avoid this:

```python
universe = current_nasdaq_100
```

The second version has survivorship bias because it lets the strategy trade companies that may not have been in the index at that historical time.

## Attribution

2015-2026 canonical files are sourced from [`jmccarrell/n100tickers`](https://github.com/jmccarrell/n100tickers), which is MIT licensed. The upstream license is included under `licenses/jmccarrell_n100tickers_LICENSE`.

2004-2014 backfilled files are reconstructed and should be independently verified.
