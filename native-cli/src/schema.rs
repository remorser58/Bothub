//! Enforce protocol.check at the client boundary. The server still owns route,
//! grant, billing and job policy.
use std::sync::LazyLock;

use serde_json::Value;

use crate::contract::{Error, Result};

static TOOLS: LazyLock<serde_json::Result<Value>> = LazyLock::new(|| {
    serde_json::from_slice(include_bytes!(concat!(env!("OUT_DIR"), "/tools.json")))
});

pub const INVALID_ARGUMENTS: Error = Error::bad("invalid_tool_arguments");

pub fn thread(id: &str) -> Result<()> {
    let valid = id.len() == 36
        && id.bytes().enumerate().all(|(i, c)| match i {
            8 | 13 | 18 | 23 => c == b'-',
            _ => matches!(c, b'0'..=b'9' | b'a'..=b'f'),
        });
    if valid {
        Ok(())
    } else {
        Err(Error::bad("invalid_thread"))
    }
}

fn number(args: &Value, field: &str, default: u64, code: &'static str) -> Result<u64> {
    match args.get(field) {
        Some(v) => v.as_u64().ok_or(Error::bad(code)),
        None => Ok(default),
    }
}

pub fn check(name: &str, args: &Value) -> Result<()> {
    let schemas = TOOLS.as_ref().map_err(|_| Error::Local)?;
    let schema = schemas.get(name).ok_or(INVALID_ARGUMENTS)?;
    let fields = args.as_object().ok_or(INVALID_ARGUMENTS)?;
    let required = schema["required"].as_array().ok_or(Error::Local)?;
    let allowed = schema["properties"].as_object().ok_or(Error::Local)?;
    if !required
        .iter()
        .all(|key| key.as_str().is_some_and(|k| fields.contains_key(k)))
        || !fields.keys().all(|key| allowed.contains_key(key))
    {
        return Err(INVALID_ARGUMENTS);
    }
    if let Some(id) = args.get("id") {
        let valid = id.as_str().is_some_and(|s| {
            s.len() == 36
                && s.bytes()
                    .all(|c| matches!(c, b'0'..=b'9' | b'a'..=b'f' | b'-'))
        });
        if !valid {
            return Err(Error::bad("invalid_id"));
        }
    }
    if number(args, "wait", 0, "invalid_wait")? > 25 {
        return Err(Error::bad("invalid_wait"));
    }
    number(args, "after", 0, "invalid_after")?;
    if args.get("active").is_some_and(|v| !v.is_boolean()) {
        return Err(INVALID_ARGUMENTS);
    }
    if !(1..=90).contains(&number(args, "days", 7, "invalid_days")?) {
        return Err(Error::bad("invalid_days"));
    }
    if let Some(room) = args.get("thread") {
        thread(room.as_str().ok_or(Error::bad("invalid_thread"))?)?;
    }
    if !(1..=64).contains(&number(args, "max_hops", 1, "invalid_max_hops")?) {
        return Err(Error::bad("invalid_max_hops"));
    }
    if name == "hub_thread_brief" && args.get("text").is_some_and(|v| !v.is_string()) {
        return Err(Error::bad("invalid_brief"));
    }
    if name == "hub_thread_post"
        && ["to", "key", "reply_to"]
            .iter()
            .any(|k| args.get(k).is_some_and(Value::is_null))
    {
        return Err(Error::bad("invalid_post_fields"));
    }
    if let Some(inbox) = args.get("inbox")
        && (!inbox.is_boolean() || (inbox == true && fields.contains_key("thread")))
    {
        return Err(Error::bad("invalid_read"));
    }
    Ok(())
}
