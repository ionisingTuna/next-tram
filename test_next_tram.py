import csv
from datetime import date
import io
import json
from zipfile import ZipFile

import pytest

from next_tram import FeedError, compare, main, service_seconds

DAY = date(2026, 1, 3)  # Saturday


def feed(tmp_path, name, *, stop_time='25:10:00', bad=None, date_only=False):
    path = tmp_path / f'{name}.zip'
    tables = {
        'routes.txt': [('route_id', 'route_short_name', 'route_long_name'),
                       ('001', 'Blue', ''), ('002', '', 'Shuttle'), ('003', '', 'Same-day Bus')],
        'trips.txt': [('route_id', 'service_id', 'trip_id'),
                      ('001', 'regular', 'blue1'), ('001', 'regular', 'blue2'),
                      ('002', 'replacement', 'shuttle'), ('003', 'regular', 'bus')],
        'calendar.txt': [('service_id', 'monday', 'tuesday', 'wednesday', 'thursday', 'friday',
                          'saturday', 'sunday', 'start_date', 'end_date'),
                         ('regular', '0', '0', '0', '0', '0', '1', '0', '20260101', '20260131')],
        'calendar_dates.txt': [('service_id', 'date', 'exception_type')],
        'stop_times.txt': [('trip_id', 'stop_sequence', 'departure_time'),
                           ('blue1', 90, '22:30:00'), ('blue1', 1, '22:00:00'),
                           ('blue2', 1, stop_time), ('shuttle', 1, '24:55:00'), ('bus', 1, '12:10:00')],
    }
    if name == 'after':
        tables['calendar_dates.txt'] += [('regular', '20260103', '2'), ('replacement', '20260103', '1')]
    if date_only:
        del tables['calendar.txt']
        tables['calendar_dates.txt'] += [('regular', '20260103', '1')]
    if bad == 'missing':
        del tables['stop_times.txt']
    if bad == 'short':
        tables['stop_times.txt'].append(('blue1', 5))
    if bad == 'duplicate':
        tables['stop_times.txt'].append(('blue1', 1, '26:00:00'))
    if bad == 'frequencies':
        tables['frequencies.txt'] = [('trip_id',), ('blue1',)]
    if bad == 'coverage':
        tables['feed_info.txt'] = [('feed_start_date', 'feed_end_date'), ('20260201', '20260228')]
    with ZipFile(path, 'w') as archive:
        for file, records in tables.items():
            text = io.StringIO(newline='')
            csv.writer(text).writerows(records)
            archive.writestr(file, text.getvalue())
    return path


def test_calendar_exceptions_removed_and_added_routes(tmp_path):
    rows = compare(feed(tmp_path, 'before'), DAY, feed(tmp_path, 'after'), DAY)
    assert [r['route_id'] for r in rows] == ['001', '002', '003']
    blue, shuttle, bus = rows
    assert blue == {'route_id': '001', 'route': 'Blue', 'before_trips': 2, 'after_trips': 0,
                    'trip_delta': -2, 'before_first': '22:00:00', 'after_first': None,
                    'before_last': '25:10:00', 'after_last': None,
                    'before_after_midnight': 1, 'after_after_midnight': 0}
    assert shuttle['trip_delta'] == 1 and shuttle['after_after_midnight'] == 1
    assert bus['trip_delta'] == -1


def test_calendar_dates_only_and_same_route_delta(tmp_path):
    a = feed(tmp_path, 'before', date_only=True, stop_time='23:30:00')
    b = feed(tmp_path, 'later', date_only=True, stop_time='24:00:00')
    result, = compare(a, DAY, b, DAY, '001')
    assert result['trip_delta'] == 0
    assert result['after_last'] == '24:00:00'
    assert result['after_after_midnight'] == 1


@pytest.mark.parametrize('value,expected', [('9:05:07', 32707), ('25:17:03', 91023), ('24:00:00', 86400)])
def test_service_day_time(value, expected):
    assert service_seconds(value, 'fixture') == expected


@pytest.mark.parametrize('value', ['24:60:00', '-1:59:59', '3:5:00', '24:00 AM', ''])
def test_invalid_clock(value):
    with pytest.raises(FeedError, match='invalid departure_time'):
        service_seconds(value, 'fixture')


@pytest.mark.parametrize('bad,message', [('missing', 'root'), ('short', 'field count'),
                                         ('duplicate', 'duplicate stop_sequence'),
                                         ('frequencies', 'frequency-based'),
                                         ('coverage', 'published date range')])
def test_bad_feeds_fail_with_context(tmp_path, bad, message):
    a = feed(tmp_path, 'before', bad=bad)
    with pytest.raises(FeedError, match=message) as error:
        compare(a, DAY, feed(tmp_path, 'after'), DAY)
    assert 'before.zip' in str(error.value)


def test_cli_outputs_json_and_errors(tmp_path, capsys):
    a = feed(tmp_path, 'before')
    b = feed(tmp_path, 'after')
    args = [str(a), str(b), '--before-date', str(DAY), '--after-date', str(DAY), '--json']
    main(args + ['--route', '002'])
    assert json.loads(capsys.readouterr().out)['routes'][0]['after_trips'] == 1
    with pytest.raises(SystemExit) as error:
        main(args + ['--route', 'unknown'])
    assert error.value.code == 2
    assert 'not present' in capsys.readouterr().err


@pytest.fixture(params=['python', 'rust'])
def scanner(request):
    if request.param == 'rust':
        return pytest.importorskip('next_tram_native').scan_stop_times
    from next_tram import scan_stop_times_python
    return scan_stop_times_python


@pytest.mark.parametrize(('rows', 'expected'), [
    ('27:01:00,"ré,\ntrip",0009\n\n24:00:00,"ré,\ntrip",0001\n,"ré,\ntrip",2\n', [86400]),
    ('08:00:00,"ré,\ntrip",1\n08:10:00,"ré,\ntrip",0001\n', 'duplicate stop_sequence'),
    ('24:60:00,"ré,\ntrip",1\n', 'invalid departure_time'),
    ('08:00:00,"ré,\ntrip",١\n', 'invalid stop_sequence'),
    ('08:00:00,"ré,\ntrip",1000000000000\n', 'invalid stop_sequence'),
    (',"ré,\ntrip",1\n', 'stop_times.txt:3: origin has no departure_time'),
    ('garbage,inactive,a\n', 'missing active trip'),
    ('garbage,inactive\n', 'stop_times.txt:2: field count'),
    ('08:00:00,"unterminated,1\n', 'unexpected end of data'),
])
def test_stop_time_scanner(scanner, rows, expected):
    reader = csv.reader(io.StringIO('departure_time,trip_id,stop_sequence\n' + rows), strict=True)
    next(reader)
    if isinstance(expected, list):
        assert scanner(reader, ['ré,\ntrip'], 3, (1, 2, 0)) == expected
    else:
        with pytest.raises((ValueError, csv.Error), match=expected):
            scanner(reader, ['ré,\ntrip'], 3, (1, 2, 0))


def test_rust_cli_parity(tmp_path, capsys):
    pytest.importorskip('next_tram_native')
    args = [str(feed(tmp_path, 'before')), str(feed(tmp_path, 'after')), '--before-date', str(DAY),
            '--after-date', str(DAY), '--json']
    main(args)
    python_result = capsys.readouterr().out
    main(args + ['--engine', 'rust'])
    assert capsys.readouterr().out == python_result
