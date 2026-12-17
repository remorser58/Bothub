//! Decode one JSON value directly into Python, without an intermediate value tree.
use pyo3::{
    IntoPyObjectExt,
    exceptions::PyValueError,
    prelude::*,
    types::{PyDict, PyList, PyString},
};
use serde::de::{DeserializeSeed, Deserializer, Error, MapAccess, SeqAccess, Visitor};
use std::fmt;

#[derive(Clone, Copy)]
struct Decode<'py>(Python<'py>);

impl<'py, 'de> DeserializeSeed<'de> for Decode<'py> {
    type Value = Bound<'py, PyAny>;
    fn deserialize<D: Deserializer<'de>>(self, d: D) -> Result<Self::Value, D::Error> {
        d.deserialize_any(self)
    }
}

impl<'de, 'py> Visitor<'de> for Decode<'py> {
    type Value = Bound<'py, PyAny>;
    fn expecting(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("a JSON value")
    }
    fn visit_unit<E: Error>(self) -> Result<Self::Value, E> {
        Ok(self.0.None().into_bound(self.0))
    }
    fn visit_bool<E: Error>(self, value: bool) -> Result<Self::Value, E> {
        value.into_bound_py_any(self.0).map_err(E::custom)
    }
    fn visit_str<E: Error>(self, value: &str) -> Result<Self::Value, E> {
        Ok(PyString::new(self.0, value).into_any())
    }
    fn visit_i64<E: Error>(self, value: i64) -> Result<Self::Value, E> {
        value.into_bound_py_any(self.0).map_err(E::custom)
    }
    fn visit_u64<E: Error>(self, value: u64) -> Result<Self::Value, E> {
        value.into_bound_py_any(self.0).map_err(E::custom)
    }
    // serde_json can turn large integers into floats. Leave those, deep inputs
    // and floating point syntax to the stdlib parser rather than lose precision.
    fn visit_seq<A: SeqAccess<'de>>(self, mut a: A) -> Result<Self::Value, A::Error> {
        let list = PyList::empty(self.0);
        while let Some(value) = a.next_element_seed(self)? {
            list.append(value).map_err(A::Error::custom)?;
        }
        Ok(list.into_any())
    }
    fn visit_map<A: MapAccess<'de>>(self, mut a: A) -> Result<Self::Value, A::Error> {
        let dict = PyDict::new(self.0);
        let mut count = 0usize;
        while let Some(key) = a.next_key_seed(self)? {
            dict.set_item(key, a.next_value_seed(self)?)
                .map_err(A::Error::custom)?;
            count += 1;
        }
        if count != dict.len() {
            return Err(A::Error::custom("duplicate JSON field"));
        }
        Ok(dict.into_any())
    }
}

#[pyfunction]
fn decode<'py>(py: Python<'py>, raw: &[u8]) -> PyResult<Bound<'py, PyAny>> {
    let mut parser = serde_json::Deserializer::from_slice(raw);
    let data = Decode(py)
        .deserialize(&mut parser)
        .and_then(|data| parser.end().map(|()| data));
    data.map_err(|_| PyValueError::new_err("Requires full JSON validation"))
}

/// Count the UTF-8 bytes of a JSON string including quotes, for nested MCP page limits.
#[pyfunction]
fn quoted_size(text: &str) -> usize {
    text.bytes().fold(2, |size, byte| {
        size + match byte {
            b'"' | b'\\' | 8 | 9 | 10 | 12 | 13 => 2,
            0..=31 => 6,
            _ => 1,
        }
    })
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(decode, m)?)?;
    m.add_function(wrap_pyfunction!(quoted_size, m)?)
}
