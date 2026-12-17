//! Object-only JSON with unique fields at every depth, matching `providers._read_json`.
use std::fmt;
use std::io::{self, Write};

use serde::Serialize;
use serde::de::{self, Deserialize, Deserializer, MapAccess, SeqAccess, Visitor};
use serde_json::ser::Formatter;
use serde_json::{Map, Number, Value};

use crate::contract::{Error, Result};

struct Unique(Value);
struct Decoder;

impl<'de> Deserialize<'de> for Unique {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        deserializer.deserialize_any(Decoder).map(Self)
    }
}

impl<'de> Visitor<'de> for Decoder {
    type Value = Value;

    fn expecting(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("JSON with unique fields")
    }

    fn visit_unit<E>(self) -> Result<Value, E> {
        Ok(Value::Null)
    }

    fn visit_bool<E>(self, v: bool) -> Result<Value, E> {
        Ok(v.into())
    }

    fn visit_i64<E>(self, v: i64) -> Result<Value, E> {
        Ok(v.into())
    }

    fn visit_u64<E>(self, v: u64) -> Result<Value, E> {
        Ok(v.into())
    }

    fn visit_f64<E: de::Error>(self, v: f64) -> Result<Value, E> {
        Number::from_f64(v)
            .map(Value::Number)
            .ok_or_else(|| E::custom("non-finite number"))
    }

    fn visit_str<E>(self, v: &str) -> Result<Value, E> {
        Ok(v.into())
    }

    fn visit_seq<A: SeqAccess<'de>>(self, mut seq: A) -> Result<Value, A::Error> {
        let mut array = Vec::new();
        while let Some(Unique(v)) = seq.next_element()? {
            array.push(v);
        }
        Ok(Value::Array(array))
    }

    fn visit_map<A: MapAccess<'de>>(self, mut map: A) -> Result<Value, A::Error> {
        let mut fields = Map::new();
        while let Some((key, Unique(value))) = map.next_entry()? {
            if fields.insert(key, value).is_some() {
                return Err(de::Error::custom("duplicate field"));
            }
        }
        Ok(Value::Object(fields))
    }
}

pub fn object(raw: &[u8]) -> Result<Value> {
    let Unique(value) = serde_json::from_slice(raw).map_err(|_| Error::Invalid)?;
    if value.is_object() {
        Ok(value)
    } else {
        Err(Error::Invalid)
    }
}

// Keep json.dumps' default separators. The server applies a byte limit to
// the request before parsing it.
struct Spaced;

impl Formatter for Spaced {
    fn begin_array_value<W: ?Sized + Write>(&mut self, out: &mut W, first: bool) -> io::Result<()> {
        if first { Ok(()) } else { out.write_all(b", ") }
    }

    fn begin_object_key<W: ?Sized + Write>(&mut self, out: &mut W, first: bool) -> io::Result<()> {
        self.begin_array_value(out, first)
    }

    fn begin_object_value<W: ?Sized + Write>(&mut self, out: &mut W) -> io::Result<()> {
        out.write_all(b": ")
    }
}

pub fn request_body(value: &Value) -> Result<Vec<u8>> {
    let mut bytes = Vec::new();
    let mut serializer = serde_json::Serializer::with_formatter(&mut bytes, Spaced);
    value
        .serialize(&mut serializer)
        .map_err(|_| Error::UNCONFIRMED)?;
    Ok(bytes)
}

// The hub serializes UTF-8 without whitespace. Indent the already validated
// document without rendering a decimal or large integer through an f64.
pub fn write_pretty(output: &mut impl Write, text: &str) -> io::Result<()> {
    let mut pretty = String::with_capacity(text.len());
    let mut depth = 0usize;
    let mut previous = None;
    let mut quoted = false;
    let mut escaped = false;
    for c in text.chars() {
        if quoted {
            pretty.push(c);
            quoted = escaped || c != '"';
            escaped = !escaped && c == '\\';
            continue;
        }
        if c.is_ascii_whitespace() {
            continue;
        }
        let close = matches!(c, '}' | ']');
        let opened = matches!(previous, Some('{' | '['));
        if close {
            depth = depth.saturating_sub(1);
        }
        if close != opened || previous == Some(',') {
            pretty.push('\n');
            pretty.extend(std::iter::repeat_n("  ", depth));
        }
        pretty.push(c);
        if matches!(c, '{' | '[') {
            depth = depth.saturating_add(1);
        } else if c == ':' {
            pretty.push(' ');
        }
        quoted = c == '"';
        previous = Some(c);
    }
    output.write_all(pretty.as_bytes())
}

pub fn write_ascii(output: &mut impl Write, line: &str) -> io::Result<()> {
    let mut start = 0;
    for (index, c) in line.char_indices() {
        if c >= '\u{7f}' {
            output.write_all(&line.as_bytes()[start..index])?;
            for unit in c.encode_utf16(&mut [0; 2]) {
                write!(output, "\\u{unit:04x}")?;
            }
            start = index + c.len_utf8();
        }
    }
    output.write_all(&line.as_bytes()[start..])?;
    output.write_all(b"\n")?;
    output.flush()
}
