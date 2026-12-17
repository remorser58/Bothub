//! Stable job identity across Python-only and native deployments.
use pyo3::{
    prelude::*,
    types::{PyString, PyTuple},
};
use sha2::{Digest, Sha256};

const HEX: &[u8; 16] = b"0123456789abcdef";

fn quoted(out: &mut Vec<u8>, value: &str) {
    out.push(b'"');
    if value
        .bytes()
        .all(|c| (32..=126).contains(&c) && !matches!(c, b'"' | b'\\'))
    {
        out.extend_from_slice(value.as_bytes());
        out.push(b'"');
        return;
    }
    out.reserve(value.len().saturating_mul(2));
    // JSON ensure_ascii escapes DEL and encodes supplementary characters as
    // surrogate pairs. Do not use serde_json's UTF-8 representation here.
    for code in value.encode_utf16() {
        match code {
            8 => out.extend_from_slice(b"\\b"),
            9 => out.extend_from_slice(b"\\t"),
            10 => out.extend_from_slice(b"\\n"),
            12 => out.extend_from_slice(b"\\f"),
            13 => out.extend_from_slice(b"\\r"),
            34 => out.extend_from_slice(b"\\\""),
            92 => out.extend_from_slice(b"\\\\"),
            32..=126 => out.push(code.to_le_bytes()[0]),
            _ => {
                let hex = |shift: u32| HEX[usize::from((code >> shift) & 15u16)];
                out.extend_from_slice(&[b'\\', b'u', hex(12), hex(8), hex(4), hex(0)]);
            }
        }
    }
    out.push(b'"');
}

#[pyfunction]
#[pyo3(signature=(fields, thread, share))]
fn fingerprint(fields: &Bound<'_, PyTuple>, thread: Option<&str>, share: bool) -> PyResult<String> {
    let mut data = Vec::with_capacity(256);
    data.push(b'[');
    for (i, field) in fields.iter().enumerate() {
        if i != 0 {
            data.push(b',');
        }
        if let Ok(s) = field.cast::<PyString>() {
            quoted(&mut data, &s.to_cow()?);
        } else {
            data.extend_from_slice(field.extract::<u32>()?.to_string().as_bytes());
        }
    }
    if let Some(id) = thread {
        data.push(b',');
        quoted(&mut data, id);
        data.extend_from_slice(if share { b",true" } else { b",false" });
    }
    data.push(b']');
    let mut encoded = String::with_capacity(64);
    for byte in Sha256::digest(data) {
        encoded.push(char::from(HEX[usize::from(byte >> 4)]));
        encoded.push(char::from(HEX[usize::from(byte & 15)]));
    }
    Ok(encoded)
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(fingerprint, m)?)
}
