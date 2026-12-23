use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyAny, PyIterator, PyList, PyString};
use std::collections::{HashMap, HashSet};

fn digits(value: &[u8], min: usize, max: usize) -> Option<u64> {
    if !(min..=max).contains(&value.len()) || !value.iter().all(u8::is_ascii_digit) {
        return None;
    }
    Some(
        value
            .iter()
            .fold(0, |acc, digit| acc * 10 + u64::from(digit - b'0')),
    )
}

fn service_seconds(value: &str) -> Option<u64> {
    let (hours, mm_ss) = value.split_once(':')?;
    let (minutes, seconds) = mm_ss.split_once(':')?;
    let h = digits(hours.as_bytes(), 1, 6)?;
    let m = digits(minutes.as_bytes(), 2, 2)?;
    let s = digits(seconds.as_bytes(), 2, 2)?;
    (m < 60 && s < 60).then_some(h * 3600 + m * 60 + s)
}

#[derive(Clone, Copy)]
struct Origin {
    sequence: u64,
    seconds: Option<u64>,
    line: usize,
}

fn row_error(reader: &Bound<'_, PyAny>, message: &str) -> PyErr {
    match reader
        .getattr("line_num")
        .and_then(|line| line.extract::<usize>())
    {
        Ok(line) => PyValueError::new_err(format!("stop_times.txt:{line}: {message}")),
        Err(error) => error,
    }
}

// The Python reader owns UTF-8, quoting and newline rules for both engines.
// The native loop only validates selected rows and finds the first stop per trip.
#[pyfunction]
fn scan_stop_times(
    reader: &Bound<'_, PyAny>,
    trips: Vec<String>,
    width: usize,
    columns: (usize, usize, usize),
) -> PyResult<Vec<u64>> {
    let mut origins: Vec<Option<Origin>> = vec![None; trips.len()];
    let mut seen = HashSet::new();
    let (trip_col, sequence_col, time_col) = columns;
    let active: HashMap<&str, usize> = trips
        .iter()
        .enumerate()
        .map(|(i, trip)| (trip.as_str(), i))
        .collect();
    for row in PyIterator::from_object(reader)? {
        let row = row?;
        let fields = row.cast::<PyList>()?;
        if fields.is_empty() {
            continue;
        }
        if fields.len() != width {
            return Err(row_error(reader, "field count does not match header"));
        }
        let trip = fields.get_item(trip_col)?;
        let trip = trip.cast::<PyString>()?.to_str()?;
        let Some(&id) = active.get(trip) else {
            continue;
        };
        let sequence = fields.get_item(sequence_col)?;
        let sequence = sequence.cast::<PyString>()?.to_str()?;
        let sequence = digits(sequence.as_bytes(), 1, 12)
            .ok_or_else(|| row_error(reader, "invalid stop_sequence"))?;
        if !seen.insert((id, sequence)) {
            return Err(row_error(
                reader,
                &format!("duplicate stop_sequence for trip {trip:?}"),
            ));
        }
        let raw = fields.get_item(time_col)?;
        let raw = raw.cast::<PyString>()?.to_str()?;
        let seconds = if raw.is_empty() {
            None
        } else {
            Some(
                service_seconds(raw)
                    .ok_or_else(|| row_error(reader, &format!("invalid departure_time {raw:?}")))?,
            )
        };
        if origins[id].is_none_or(|origin| sequence < origin.sequence) {
            origins[id] = Some(Origin {
                sequence,
                seconds,
                line: if seconds.is_none() {
                    reader.getattr("line_num")?.extract()?
                } else {
                    0
                },
            });
        }
    }
    trips
        .iter()
        .zip(origins)
        .map(|(trip, origin)| {
            let origin = origin.ok_or_else(|| {
                PyValueError::new_err(format!("stop_times.txt: missing active trip {trip:?}"))
            })?;
            origin.seconds.ok_or_else(|| {
                PyValueError::new_err(format!(
                    "stop_times.txt:{}: origin has no departure_time",
                    origin.line
                ))
            })
        })
        .collect()
}

#[pymodule]
fn next_tram_native(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(scan_stop_times, module)?)
}
