//! Map checked tool arguments to the same endpoint and body as bothub.call.
use std::borrow::Cow;

use percent_encoding::{AsciiSet, NON_ALPHANUMERIC, utf8_percent_encode};
use serde_json::{Value, json};

use crate::config::Client;
use crate::contract::{Error, Result};
use crate::http::{Reply, Request};
use crate::schema;

const QUOTE: &AsciiSet = &NON_ALPHANUMERIC
    .remove(b'_')
    .remove(b'-')
    .remove(b'.')
    .remove(b'~')
    .remove(b'/');

// bothub.call uses str() even for non-string values supplied over stdio.
// Inside a Python list or dict, strings appear quoted in that representation.
fn quoted(s: &str) -> String {
    let quote = if s.contains('\'') && !s.contains('"') {
        '"'
    } else {
        '\''
    };
    let mut out = String::from(quote);
    for c in s.chars() {
        if let Ok(byte @ (0..=31 | 127..=160)) = u8::try_from(c) {
            out.extend(std::ascii::escape_default(byte).map(char::from));
        } else {
            if c == quote || c == '\\' {
                out.push('\\');
            }
            out.push(c);
        }
    }
    out.push(quote);
    out
}

fn nested(value: &Value) -> String {
    match value {
        Value::String(s) => quoted(s),
        _ => query_text(value).into_owned(),
    }
}

fn query_text(value: &Value) -> Cow<'_, str> {
    match value {
        Value::String(s) => Cow::Borrowed(s),
        Value::Null => Cow::Borrowed("None"),
        Value::Bool(true) => Cow::Borrowed("True"),
        Value::Bool(false) => Cow::Borrowed("False"),
        Value::Number(_) => Cow::Owned(value.to_string()),
        Value::Array(a) => Cow::Owned(format!(
            "[{}]",
            a.iter().map(nested).collect::<Vec<_>>().join(", ")
        )),
        Value::Object(o) => {
            let entries = o
                .iter()
                .map(|(k, v)| format!("{}: {}", quoted(k), nested(v)))
                .collect::<Vec<_>>();
            Cow::Owned(format!("{{{}}}", entries.join(", ")))
        }
    }
}

fn integer(s: &str) -> Result<i64> {
    let s = s.trim();
    let digits = s.strip_prefix(['+', '-']).unwrap_or(s);
    if digits
        .split('_')
        .any(|part| part.is_empty() || !part.bytes().all(|b| b.is_ascii_digit()))
    {
        return Err(Error::Invalid);
    }
    s.replace('_', "").parse().map_err(|_| Error::Invalid)
}

fn recall(args: &Value) -> Result<Request> {
    let bot = args.get("bot").map_or(Cow::Borrowed("owner"), query_text);
    let query = query_text(&args["query"]);
    let bot = utf8_percent_encode(&bot, QUOTE);
    let query = utf8_percent_encode(&query, QUOTE);
    let limit = match args.get("limit") {
        None => 8,
        Some(Value::String(s)) => integer(s)?,
        Some(Value::Bool(b)) => i64::from(*b),
        Some(Value::Number(n)) if n.is_f64() => n
            .as_f64()
            .ok_or(Error::Invalid)?
            .trunc()
            .to_string()
            .parse()
            .map_err(|_| Error::Invalid)?,
        Some(value) => value.as_i64().ok_or(Error::Local)?,
    };
    let shared = u8::from(match args.get("include_shared") {
        None => true,
        Some(Value::Null) => false,
        Some(Value::Bool(b)) => *b,
        Some(Value::Number(n)) => n.as_f64() != Some(0.0),
        Some(Value::String(s)) => !s.is_empty(),
        Some(Value::Array(a)) => !a.is_empty(),
        Some(Value::Object(o)) => !o.is_empty(),
    });
    Ok(Request::get(
        format!("/v1/memories?bot={bot}&q={query}&limit={limit}&shared={shared}"),
        0,
    ))
}

fn remove(body: &mut Value, key: &str) -> Result<Value> {
    body.as_object_mut()
        .and_then(|obj| obj.shift_remove(key))
        .ok_or(Error::MissingField)
}

fn owner(name: &str, mut args: Value, wait: u64) -> Result<Request> {
    let after = args["after"].as_u64().unwrap_or(0);
    let request = match name {
        "hub_status" => Request::get("/v1/quota", 0),
        "hub_jobs" => {
            let active = u8::from(args["active"] == true);
            Request::get(format!("/v1/jobs?active={active}&after={after}"), 0)
        }
        "hub_usage" => {
            let days = args["days"].as_u64().unwrap_or(7);
            Request::get(format!("/v1/usage?days={days}"), 0)
        }
        "hub_delegate" => {
            let key = remove(&mut args, "key")?;
            Request::post("/v1/jobs", args, 0).with_key(key)
        }
        "hub_memory_retain" => Request::post("/v1/memories", args, 0),
        "hub_memory_recall" => recall(&args)?,
        "hub_memory_edit" => Request::post("/v1/memories/edit", args, 0),
        "hub_thread_open" => Request::post("/v1/threads", args, 0),
        "hub_thread_post" | "hub_thread_delete" | "hub_thread_brief" => {
            let thread = remove(&mut args, "thread")?;
            let id = thread.as_str().ok_or(Error::Invalid)?;
            let action = if name == "hub_thread_post" {
                "posts"
            } else {
                name.trim_start_matches("hub_thread_")
            };
            Request::post(format!("/v1/threads/{id}/{action}"), args, 0)
        }
        "hub_thread_read" => {
            let path = if args["inbox"] == true {
                String::from("/v1/inbox")
            } else if let Some(thread) = args["thread"].as_str() {
                format!("/v1/threads/{thread}")
            } else {
                return Ok(Request::get(format!("/v1/threads?after={after}"), 0));
            };
            Request::get(format!("{path}?after={after}&wait={wait}"), wait)
        }
        "hub_result" | "hub_runs" | "hub_cancel" | "hub_work_receive" | "hub_work_report"
        | "hub_work_reserve" => {
            // Only peers can perform work operations. The owner client can
            // read a supplied job ID, as in the original job lookup path.
            let id = args["id"].as_str().ok_or(Error::MissingField)?;
            let path = format!("/v1/jobs/{id}");
            match name {
                "hub_cancel" => Request::post(format!("{path}/cancel"), json!({}), 0),
                "hub_runs" => Request::get(format!("{path}/runs?after={after}"), 0),
                _ => Request::get(format!("{path}?wait={wait}"), wait),
            }
        }
        _ => return Err(schema::INVALID_ARGUMENTS),
    };
    Ok(request)
}

pub fn call(client: &Client, name: &str, args: Value) -> Result<Reply> {
    schema::check(name, &args)?;
    let wait = args["wait"].as_u64().unwrap_or(0);
    let request = if client.is_peer() {
        Request::post(format!("/peer/{name}"), args, wait)
    } else {
        owner(name, args, wait)?
    };
    request.send(client.credentials()?)
}
