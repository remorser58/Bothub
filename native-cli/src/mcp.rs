//! Newline-delimited JSON-RPC. Metadata calls work without a server or a key.
use std::borrow::Cow;
use std::collections::HashMap;
use std::io::{self, BufRead, Read};

use serde_json::value::RawValue;
use serde_json::{Value, json};

use crate::api;
use crate::config::Client;
use crate::contract::{Error, LIMIT, Result, VERSIONS};
use crate::{json, schema};

// Keep the serialized ID. In particular a JSON-RPC integer can be wider
// than u64 and must never be rounded or treated as a floating-point ID.
fn identifier(id: &Value, raw: &[u8]) -> Result<String> {
    if id.is_string() || id.is_i64() || id.is_u64() {
        return Ok(id.to_string());
    }
    if id.is_f64() {
        let fields: HashMap<String, &RawValue> =
            serde_json::from_slice(raw).map_err(|_| Error::Invalid)?;
        let number = fields.get("id").ok_or(Error::Invalid)?.get();
        if !number.contains(['.', 'e', 'E']) {
            return Ok(if number == "-0" { "0" } else { number }.to_owned());
        }
    }
    Ok("null".into())
}

fn error(id: &str, code: i32, message: &str) -> String {
    let body = json!({"code":code, "message":message});
    format!(r#"{{"jsonrpc":"2.0","id":{id},"error":{body}}}"#)
}

fn initialize(params: &Value, room: Option<&str>) -> Result<Value> {
    let raw = if room.is_some() {
        include_str!(concat!(env!("OUT_DIR"), "/init-room.json"))
    } else {
        include_str!(concat!(env!("OUT_DIR"), "/init.json"))
    };
    let mut result: Value = serde_json::from_str(raw).map_err(|_| Error::Local)?;
    if let Some(version) = params["protocolVersion"]
        .as_str()
        .filter(|v| VERSIONS.contains(v))
    {
        result["protocolVersion"] = version.into();
    }
    if let Some(id) = room {
        let instructions = result["instructions"].as_str().ok_or(Error::Local)?;
        result["instructions"] = instructions.replace("{room}", id).into();
    }
    Ok(result)
}

fn tools(peer: bool, room: bool) -> &'static str {
    match (peer, room) {
        (false, false) => include_str!(concat!(env!("OUT_DIR"), "/owner.json")),
        (false, true) => include_str!(concat!(env!("OUT_DIR"), "/owner-room.json")),
        (true, false) => include_str!(concat!(env!("OUT_DIR"), "/peer.json")),
        (true, true) => include_str!(concat!(env!("OUT_DIR"), "/peer-room.json")),
    }
}

fn tool_call(client: &Client, mut params: Value, room: Option<&str>) -> Result<Value> {
    let mut args = params
        .get_mut("arguments")
        .map_or_else(|| json!({}), Value::take);
    let name = params["name"].as_str().unwrap_or_default();
    if let (Some(id), "hub_thread_post", Some(fields)) = (room, name, args.as_object_mut())
        && !fields.contains_key("thread")
    {
        fields.shift_insert(0, "thread".into(), id.into());
    }
    let (is_error, text) = match api::call(client, name, args) {
        Ok(reply) => (false, reply.text),
        Err(Error::Problem(status, code)) => (true, Error::tool_error(status, &code).to_string()),
        Err(error) => return Err(error),
    };
    Ok(json!({"isError":is_error, "content":[{"type":"text", "text":text}]}))
}

fn rpc(client: &Client, raw: &[u8], room: Option<&str>) -> Result<Option<String>> {
    let mut request = json::object(raw)?;
    let has_id = request.get("id").is_some();
    let id = identifier(&request["id"], raw)?;
    if request["jsonrpc"] != "2.0" || !request["method"].is_string() {
        return Ok(Some(error(&id, -32600, "Invalid request")));
    }
    if !has_id {
        return Ok(None);
    }
    let params = request
        .get_mut("params")
        .map_or_else(|| json!({}), Value::take);
    if id == "null" || !params.is_object() {
        return Ok(Some(error(&id, -32600, "Invalid request")));
    }
    let result = match request["method"].as_str() {
        Some("initialize") => Cow::Owned(initialize(&params, room)?.to_string()),
        Some("tools/list") => Cow::Borrowed(tools(client.is_peer(), room.is_some())),
        Some("ping") => Cow::Borrowed("{}"),
        Some("tools/call") => Cow::Owned(tool_call(client, params, room)?.to_string()),
        _ => return Ok(Some(error(&id, -32601, "Unknown method"))),
    };
    Ok(Some(format!(
        r#"{{"jsonrpc":"2.0","id":{id},"result":{result}}}"#
    )))
}

pub fn serve(client: &Client, room: Option<&str>) -> Result<()> {
    if let Some(id) = room {
        schema::thread(id)?;
    }
    let mut input = io::stdin().lock();
    let mut output = io::stdout().lock();
    let mut raw = Vec::new();
    let cap = u64::try_from(LIMIT + 1).map_err(|_| Error::Invalid)?;
    loop {
        raw.clear();
        let count = input.by_ref().take(cap).read_until(b'\n', &mut raw)?;
        if count == 0 {
            return Ok(());
        }
        let reply = if count > LIMIT {
            if !raw.ends_with(b"\n") {
                input.skip_until(b'\n')?;
            }
            Err(Error::Invalid)
        } else {
            rpc(client, &raw, room)
        };
        let answer = match reply {
            Ok(None) => continue,
            Ok(Some(response)) => response,
            Err(Error::Invalid) => error("null", -32700, "Parse error"),
            Err(Error::Local) => error("null", -32603, "Local configuration"),
            Err(fatal) => return Err(fatal),
        };
        json::write_ascii(&mut output, &answer)?;
    }
}
