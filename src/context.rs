//! Compose the newest thread context within the UTF-8 wire budget.
use pyo3::{prelude::*, types::PyString};
use std::fmt::Write;

// Match json.dumps(ensure_ascii=False) for strings. The hub's byte budget
// includes whitespace, so compacting this record would change which posts fit.
fn string(out: &mut String, text: &str) -> PyResult<()> {
    let quoted = serde_json::to_string(text)
        .map_err(|e| pyo3::exceptions::PyValueError::new_err(e.to_string()))?;
    out.push_str(&quoted);
    Ok(())
}

fn line(row: &Bound<'_, PyAny>, limit: usize) -> PyResult<String> {
    let seq: i64 = row.get_item("seq")?.extract()?;
    let mut out = format!("{{\"seq\": {seq}, \"from\": ");
    string(&mut out, &row.get_item("author")?.extract::<String>()?)?;
    let kind: String = row.get_item("kind")?.extract()?;
    out.push_str(", \"kind\": ");
    string(&mut out, &kind)?;
    let recipient = row.get_item("recipient")?.extract::<Option<String>>()?;
    let target = if kind == "request" {
        row.get_item("model")?.extract()?
    } else {
        recipient
    };
    if let Some(name) = target {
        out.push_str(", \"to\": ");
        string(&mut out, &name)?;
    }
    if let Some(reply) = row.get_item("reply_to")?.extract::<Option<i64>>()? {
        write!(out, ", \"reply_to\": {reply}")
            .map_err(|e| pyo3::exceptions::PyValueError::new_err(e.to_string()))?;
    }
    if let Some(job) = row.get_item("job")?.extract::<Option<String>>()? {
        out.push_str(", \"job\": ");
        string(&mut out, &job)?;
    }
    out.push_str(", \"text\": ");
    let body = row.get_item("body")?;
    let text = body.cast::<PyString>()?.to_cow()?;
    if text.len() > limit {
        let mut end = limit;
        while !text.is_char_boundary(end) {
            end -= 1;
        }
        string(
            &mut out,
            &format!("{} [+{} bytes]", &text[..end], text.len() - limit),
        )?;
    } else {
        string(&mut out, &text)?;
    }
    out.push('}');
    Ok(out)
}

#[pyfunction]
fn context_lines(
    rows: &Bound<'_, PyAny>,
    mut remaining: usize,
    limit: usize,
) -> PyResult<Vec<String>> {
    let mut lines = Vec::new();
    for row in rows.try_iter()? {
        let text = line(&row?, limit)?;
        let Some(left) = remaining.checked_sub(text.len() + 1) else {
            break;
        };
        remaining = left;
        lines.push(text);
    }
    Ok(lines)
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(context_lines, m)?)
}
