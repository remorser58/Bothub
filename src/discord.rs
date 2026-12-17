//! Pure operations shared by the Discord and Slack transports.
use pyo3::{exceptions::PyValueError, prelude::*, types::PyBytes};

/// XOR a frame directly into its destination Python bytes object.
#[pyfunction]
fn websocket_mask<'py>(
    py: Python<'py>,
    payload: &[u8],
    key: &[u8],
) -> PyResult<Bound<'py, PyBytes>> {
    let mask: &[u8; 4] = key
        .try_into()
        .map_err(|_| PyValueError::new_err("WebSocket mask must be four bytes"))?;
    PyBytes::new_with(py, payload.len(), |out| {
        for (i, (dst, src)) in out.iter_mut().zip(payload).enumerate() {
            *dst = *src ^ mask[i & 3];
        }
        Ok(())
    })
}

/// Character count and UTF-16 length of the longest prefix that fits.
#[pyfunction]
fn utf16_prefix(text: &str, units: usize) -> (usize, usize) {
    let mut remaining = units;
    let count = text
        .chars()
        .take_while(|ch| {
            if let Some(rest) = remaining.checked_sub(ch.len_utf16()) {
                remaining = rest;
                true
            } else {
                false
            }
        })
        .count();
    (count, units.saturating_sub(remaining))
}

/// Register the transport functions on the hub extension.
///
/// # Errors
/// Returns the Python error if the module cannot accept either function.
pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(websocket_mask, m)?)?;
    m.add_function(wrap_pyfunction!(utf16_prefix, m)?)
}
