# Next Tram

https://github.com/user-attachments/assets/6077c005-735a-45e7-9404-1ae8932c3cf3

[Watch the 8 second promo](promo/promo.mp4)

Compare planned service in two versions of a GTFS timetable. Next Tram reports how
many trips start on each route, when the first and last trips start, and how many
start after midnight. It is a schedule diff, not a live arrivals or delays tool.

## What this proves

![Next Tram timetable diff](docs/screenshot.png)

Data engineering with real transit feeds: streaming GTFS parsing, service-day logic and DuckDB aggregation.

## Try it with two published timetables

Requires Python 3.10+ and `curl`. The two ZIPs together are roughly 30 MB.

```sh
python -m venv .venv
. .venv/bin/activate       # Windows PowerShell: .venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
curl -fL https://cdn.mbtace.com/archive/20241012.zip -o before.zip
curl -fL https://cdn.mbtace.com/archive/20241018.zip -o after.zip
python next_tram.py before.zip after.zip --before-date 2024-10-12 --after-date 2024-10-19
```

These are two Saturday service days from the [MBTA's official archive](https://github.com/mbta/gtfs-documentation/blob/master/reference/gtfs-archive.md).
For example, `Green-D` goes from 238 to 272 scheduled trip starts. The
Brookline Hills–Riverside shuttle goes from 0 to 289, with 12 starts at or after
midnight on the later service day. `25:25:00` means 1:25 a.m. on the following
calendar day, still part of that service day.

Pass `--route Green-D` for a single exact route ID or `--json` for machine-readable
output. The tool takes local ZIP files and does not make network requests. The
MBTA data is not bundled; see the [MBTA developer page](https://www.mbta.com/developers/gtfs)
for its terms.

## How it works

1. Python streams the ZIP member CSVs without extracting them. Calendar rows and
   `calendar_dates.txt` exceptions select the service IDs for each date. The
   smallest `stop_sequence` gives each active trip's origin departure, even when
   the input rows are out of order.
2. Times become integer seconds since the start of the service day, without
   wrapping at 24 hours. DuckDB aggregates the staged trips and full-joins the
   route totals, so routes with no trips on one side still appear. IDs remain
   text, including leading zeroes.

Counts pool both directions and all origins for a route. This tool assumes
`route_id` stays meaningful between snapshots from the same publisher. It does
not infer renamed routes or explain why service changed. It rejects active
frequency-based trips rather than counting their templates as actual departures.
It checks the subset of fields it uses; it is not a full GTFS validator. See the
[GTFS Schedule reference](https://gtfs.org/documentation/schedule/reference/).

## Optional Rust acceleration

Python is the default and does not need a Rust compiler. The optional Rust
extension validates stop times and selects each active trip's first stop. Both
engines use the same Python ZIP and strict CSV reader. Calendar selection,
DuckDB aggregation and the command's output are unchanged.

With the same virtual environment active and a stable Rust toolchain installed:

```sh
python -m pip install maturin
python -m maturin develop --release --locked --manifest-path rust/Cargo.toml
python next_tram.py before.zip after.zip --before-date 2024-10-12 --after-date 2024-10-19 --engine rust
```

Omit `--engine rust` to use Python. On one Linux x86-64 CPython 3.10 machine, the
median of three runs on the MBTA ZIPs above was 8.62 s for the original CLI,
3.70 s for the current Python engine, and 2.59 s with the Rust extension.
All three produced identical JSON for 154 routes. This is a local benchmark,
not a speed guarantee for every feed.

## Tests

```sh
python -m pytest -q
```

Tests build small ZIP fixtures locally for calendar exceptions, added and removed
service, after-midnight departures, stop ordering, malformed input, and JSON
output. They do not need live feeds. With the optional extension installed,
pytest also runs both scanners against the same edge cases and checks that the
CLI emits identical JSON.

## Architecture

```mermaid
flowchart TD
    A["Two local GTFS ZIPs and their service dates"] --> B["next_tram.py: stream CSVs and resolve active services"]
    B --> C["Pick the first stop departure for each trip: Python or opt-in Rust"]
    C --> D["DuckDB: aggregate and join route totals"]
    D --> E["Terminal table or JSON"]
```

## Local setup

```mermaid
flowchart TD
    A["Python 3.10+ in a virtual environment"] --> B["Install requirements.txt"]
    C["Download two GTFS ZIPs"] --> D["Run next_tram.py with both ZIPs and dates"]
    B --> D
    B --> E["python -m pytest -q"]
```
