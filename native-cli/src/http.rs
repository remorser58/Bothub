//! Each operation has exactly one authenticated HTTP exchange. Never follow
//! redirects or pass loopback requests through an environment proxy.
use std::io::Read;
use std::sync::LazyLock;
use std::time::Duration;

use serde_json::Value;
use ureq::{Agent, http};

use crate::config::Credentials;
use crate::contract::{Error, LIMIT, Result};
use crate::json;

// One sequential stream per process. Retire it before the server's two-second
// idle timeout. Authenticate every request even on a reused connection.
static AGENT: LazyLock<Agent> = LazyLock::new(|| {
    Agent::config_builder()
        .proxy(None)
        .max_redirects(0)
        .max_idle_connections(1)
        .max_idle_connections_per_host(1)
        .max_idle_age(Duration::from_secs(1))
        .http_status_as_error(false)
        .build()
        .into()
});

fn exchange(
    request: http::Result<http::Request<impl ureq::AsSendBody>>,
    timeout: Option<Duration>,
) -> Result<http::Response<ureq::Body>> {
    let request = AGENT
        .configure_request(request.map_err(|_| Error::UNCONFIRMED)?)
        .timeout_connect(timeout)
        .timeout_global(timeout)
        .timeout_per_read(timeout)
        .timeout_per_write(timeout)
        .build();
    AGENT.run(request).map_err(|_| Error::UNCONFIRMED)
}

pub struct Request {
    path: String,
    body: Option<Value>,
    wait: u64,
    key: Option<Value>,
}

// web.Handler.send already emits the compact UTF-8 spelling used by MCP.
// Keep those bytes alongside the validated fields for lossless JSON numbers.
pub struct Reply {
    pub fields: Value,
    pub text: String,
}

impl Request {
    pub fn get(path: impl Into<String>, wait: u64) -> Self {
        Self {
            path: path.into(),
            body: None,
            wait,
            key: None,
        }
    }

    pub fn post(path: impl Into<String>, body: Value, wait: u64) -> Self {
        Self {
            path: path.into(),
            body: Some(body),
            wait,
            key: None,
        }
    }

    pub fn with_key(mut self, key: Value) -> Self {
        self.key = Some(key);
        self
    }

    pub fn send(self, credentials: Credentials) -> Result<Reply> {
        let Credentials { port, token } = credentials;
        let timeout = Some(Duration::from_secs(self.wait.saturating_add(12)));
        let mut request = http::Request::builder()
            .uri(format!("http://127.0.0.1:{port}{}", self.path))
            .header("Host", format!("127.0.0.1:{port}"))
            .header("Content-Type", "application/json")
            .header("Authorization", format!("Bearer {token}"));
        if let Some(key) = self.key {
            let valid = key.as_str().filter(|key| {
                (1..=96).contains(&key.len())
                    && key.bytes().all(|c| {
                        c.is_ascii_alphanumeric() || matches!(c, b'.' | b'_' | b':' | b'-')
                    })
            });
            request = request.header(
                "Idempotency-Key",
                valid.ok_or(Error::bad("invalid_idempotency_key"))?,
            );
        }
        let mut response = if let Some(body) = self.body {
            let bytes = json::request_body(&body)?;
            exchange(request.method("POST").body(bytes), timeout)?
        } else {
            exchange(request.body(()), timeout)?
        };
        let status = response.status().as_u16();
        let mut raw = Vec::new();
        response
            .body_mut()
            .as_reader()
            .take(u64::try_from(LIMIT + 1).map_err(|_| Error::Invalid)?)
            .read_to_end(&mut raw)
            .map_err(|_| Error::UNCONFIRMED)?;
        if raw.len() > LIMIT || raw.windows(token.len()).any(|w| w == token.as_bytes()) {
            return Err(Error::BAD_RESPONSE);
        }
        let value = json::object(&raw).map_err(|_| Error::UNCONFIRMED)?;
        if matches!(status, 200 | 201) {
            let text = String::from_utf8(raw).map_err(|_| Error::UNCONFIRMED)?;
            return Ok(Reply {
                fields: value,
                text,
            });
        }
        if value.get("error").is_some_and(|e| !e.is_object()) {
            return Err(Error::UNCONFIRMED);
        }
        let code = value["error"]["code"]
            .as_str()
            .filter(|code| {
                (1..=80).contains(&code.len())
                    && code
                        .bytes()
                        .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == b'_')
            })
            .unwrap_or("upstream_error");
        Err(Error::Problem(status, code.to_owned().into()))
    }
}
