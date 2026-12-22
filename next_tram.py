"""Compare fixed-time departures in two GTFS Schedule ZIP files."""

import argparse
import csv
from dataclasses import dataclass
from datetime import date, datetime
import io
import json
from pathlib import Path
import re
import sys
import tempfile
from zipfile import BadZipFile, ZipFile

import duckdb

WEEKDAYS = ('monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday')


class FeedError(ValueError):
    """A feed cannot produce a trustworthy comparison."""


def rows(feed, name, columns):
    if feed.namelist().count(name) != 1:
        raise FeedError(f'{name}: expected exactly one file at the ZIP root')
    with feed.open(name) as binary, io.TextIOWrapper(binary, encoding='utf-8-sig', newline='') as text:
        reader = csv.DictReader(text, strict=True)
        fields = reader.fieldnames or []
        missing = set(columns) - set(fields)
        if missing or len(fields) != len(set(fields)):
            raise FeedError(f'{name}: missing columns {sorted(missing)} or duplicate header')
        for row in reader:
            where = f'{name}:{reader.line_num}'
            if None in row or None in row.values():
                raise FeedError(f'{where}: field count does not match header')
            yield where, row


def required(row, key, where):
    if not row[key].strip():
        raise FeedError(f'{where}: empty {key}')
    return row[key]


def gtfs_date(value, where):
    if re.fullmatch(r'[0-9]{8}', value):
        try:
            return datetime.strptime(value, '%Y%m%d').date()
        except ValueError:
            pass
    raise FeedError(f'{where}: invalid GTFS date {value!r}')


def service_seconds(value, where):
    match = re.fullmatch(r'([0-9]{1,6}):([0-5][0-9]):([0-5][0-9])', value)
    if not match:
        raise FeedError(f'{where}: invalid departure_time {value!r}')
    hours, minutes, seconds = map(int, match.groups())
    return hours * 3600 + minutes * 60 + seconds


def time_label(seconds):
    if seconds is None:
        return None
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f'{hours:02}:{minutes:02}:{seconds:02}'


def active_services(feed, day, names):
    if 'calendar.txt' not in names and 'calendar_dates.txt' not in names:
        raise FeedError('expected calendar.txt or calendar_dates.txt')
    if 'feed_info.txt' in names:
        for where, row in rows(feed, 'feed_info.txt', ()):
            start, end = row.get('feed_start_date'), row.get('feed_end_date')
            if ((start and day < gtfs_date(start, where)) or
                    (end and day > gtfs_date(end, where))):
                raise FeedError(f'{where}: {day} is outside this snapshot’s published date range')
    active, seen, coverage = set(), set(), []
    if 'calendar.txt' in names:
        for where, row in rows(feed, 'calendar.txt', ('service_id', 'start_date', 'end_date', *WEEKDAYS)):
            service = required(row, 'service_id', where)
            start, end = (gtfs_date(row[k], where) for k in ('start_date', 'end_date'))
            if service in seen or start > end or any(row[k] not in ('0', '1') for k in WEEKDAYS):
                raise FeedError(f'{where}: duplicate service, invalid weekday flag or inverted date range')
            seen.add(service)
            coverage.extend((start, end))
            if start <= day <= end and row[WEEKDAYS[day.weekday()]] == '1':
                active.add(service)
    if 'calendar_dates.txt' in names:
        seen.clear()
        for where, row in rows(feed, 'calendar_dates.txt', ('service_id', 'date', 'exception_type')):
            service = required(row, 'service_id', where)
            when, kind = gtfs_date(row['date'], where), row['exception_type']
            if (service, when) in seen or kind not in ('1', '2'):
                raise FeedError(f'{where}: duplicate service exception or invalid exception_type')
            seen.add((service, when))
            coverage.append(when)
            if when == day:
                (active.add if kind == '1' else active.discard)(service)
    if not coverage or not min(coverage) <= day <= max(coverage):
        raise FeedError(f'{day} is outside the feed calendar’s date range')
    return active


@dataclass(frozen=True)
class Route:
    label: str


def departures(path, day, route_id):
    """Return route labels and each active trip’s first stop departure."""
    try:
        with ZipFile(path) as feed:
            names = set(feed.namelist())
            active = active_services(feed, day, names)
            routes, trips, first = {}, {}, {}
            for where, row in rows(feed, 'routes.txt', ('route_id', 'route_short_name', 'route_long_name')):
                key = required(row, 'route_id', where)
                if key in routes:
                    raise FeedError(f'{where}: duplicate route_id {key!r}')
                routes[key] = Route(row['route_short_name'].strip() or row['route_long_name'].strip() or key)
            for where, row in rows(feed, 'trips.txt', ('route_id', 'service_id', 'trip_id')):
                if row['service_id'] not in active or (route_id and row['route_id'] != route_id):
                    continue
                key = required(row, 'trip_id', where)
                if key in trips or row['route_id'] not in routes:
                    raise FeedError(f'{where}: duplicate active trip or unknown route_id')
                trips[key] = row['route_id']
            if 'frequencies.txt' in names:
                for where, row in rows(feed, 'frequencies.txt', ('trip_id',)):
                    if row['trip_id'] in trips:
                        raise FeedError(f'{where}: frequency-based trips are not supported; select a fixed-time route')
            if not trips:
                return routes, []
            sequences = set()
            for where, row in rows(feed, 'stop_times.txt', ('trip_id', 'stop_sequence', 'departure_time')):
                trip = row['trip_id']
                if trip not in trips:
                    continue
                if not re.fullmatch(r'[0-9]{1,12}', row['stop_sequence']):
                    raise FeedError(f'{where}: invalid stop_sequence')
                seq = int(row['stop_sequence'])
                if (trip, seq) in sequences:
                    raise FeedError(f'{where}: duplicate stop_sequence for trip {trip!r}')
                sequences.add((trip, seq))
                raw = row['departure_time']
                seconds = service_seconds(raw, where) if raw else None
                if trip not in first or seq < first[trip][0]:
                    first[trip] = seq, seconds, where
            result = []
            for trip, route in trips.items():
                if trip not in first:
                    raise FeedError(f'stop_times.txt: missing active trip {trip!r}')
                _, seconds, where = first[trip]
                if seconds is None:
                    raise FeedError(f'{where}: origin has no departure_time')
                result.append((route, seconds))
            return routes, result
    except (FeedError, BadZipFile, csv.Error, UnicodeError, OSError, RuntimeError, NotImplementedError) as exc:
        raise FeedError(f'{path}: {exc}') from exc


SUMMARY_SQL = """
WITH stats AS (
    SELECT snapshot, route_id, count(*) AS trips,
           min(service_second) AS first_trip, max(service_second) AS last_trip,
           count(*) FILTER (WHERE service_second >= 86400) AS after_midnight
      FROM read_csv(?, header=true, columns={
          'snapshot': 'VARCHAR', 'route_id': 'VARCHAR', 'service_second': 'BIGINT'
      })
     GROUP BY snapshot, route_id
), previous AS (SELECT * FROM stats WHERE snapshot = 'before'),
   current AS (SELECT * FROM stats WHERE snapshot = 'after')
SELECT coalesce(p.route_id, c.route_id) AS route_id,
       coalesce(p.trips, 0) AS before_trips, coalesce(c.trips, 0) AS after_trips,
       coalesce(c.trips, 0) - coalesce(p.trips, 0) AS trip_delta,
       p.first_trip, c.first_trip, p.last_trip, c.last_trip,
       coalesce(p.after_midnight, 0), coalesce(c.after_midnight, 0)
  FROM previous p FULL OUTER JOIN current c USING (route_id)
 ORDER BY abs(trip_delta) DESC, route_id
"""


def compare(before, before_date, after, after_date, route_id=None):
    old_routes, prior = departures(before, before_date, route_id)
    new_routes, later = departures(after, after_date, route_id)
    if route_id and route_id not in old_routes and route_id not in new_routes:
        raise FeedError(f'route_id {route_id!r} is not present in either snapshot')
    if not (prior or later):
        return []
    with tempfile.TemporaryDirectory(prefix='next-tram-') as directory:
        stage = Path(directory) / 'departures.csv'
        with stage.open('w', encoding='utf-8', newline='') as out:
            writer = csv.writer(out)
            writer.writerow(('snapshot', 'route_id', 'service_second'))
            for name, schedule in (('before', prior), ('after', later)):
                writer.writerows((name, route, seconds) for route, seconds in schedule)
        with duckdb.connect() as db:
            result = db.execute(SUMMARY_SQL, [str(stage)]).fetchall()
    return [dict(route_id=key, route=(new_routes.get(key) or old_routes[key]).label,
                 before_trips=bt, after_trips=at, trip_delta=delta,
                 before_first=time_label(bf), after_first=time_label(af),
                 before_last=time_label(bl), after_last=time_label(al),
                 before_after_midnight=bm, after_after_midnight=am)
            for key, bt, at, delta, bf, af, bl, al, bm, am in result]


def cli_date(value):
    if re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    raise argparse.ArgumentTypeError('expected a date in YYYY-MM-DD form')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('before', type=Path, help='older GTFS ZIP')
    parser.add_argument('after', type=Path, help='newer GTFS ZIP')
    parser.add_argument('--before-date', required=True, type=cli_date)
    parser.add_argument('--after-date', required=True, type=cli_date)
    parser.add_argument('--route', help='exact route_id, e.g. Green-B')
    parser.add_argument('--json', action='store_true', help='emit JSON instead of a table')
    args = parser.parse_args(argv)
    try:
        result = compare(args.before, args.before_date, args.after, args.after_date, args.route)
    except FeedError as exc:
        parser.exit(2, f'next-tram: {exc}\n')
    if args.json:
        print(json.dumps({'before_date': args.before_date.isoformat(),
                          'after_date': args.after_date.isoformat(), 'routes': result}, indent=2))
        return
    print(f'Scheduled departures: {args.before_date} → {args.after_date}')
    if not result:
        print('No scheduled trips match on either service day.')
        return
    headings = ('Route ID', 'Before', 'After', 'Δ', 'First before / after', 'Last before / after', '24h+ before / after')
    lines = [headings] + [(
        row['route_id'], str(row['before_trips']), str(row['after_trips']), f"{row['trip_delta']:+}",
        f"{row['before_first'] or '-'} / {row['after_first'] or '-'}",
        f"{row['before_last'] or '-'} / {row['after_last'] or '-'}",
        f"{row['before_after_midnight']} / {row['after_after_midnight']}") for row in result]
    widths = [max(map(len, column)) for column in zip(*lines)]
    for line in lines:
        print('  '.join(cell.ljust(width) for cell, width in zip(line, widths)).rstrip())


if __name__ == '__main__':
    main()
