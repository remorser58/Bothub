//! Wire constants and error responses shared with core.py and protocol.py.
use std::borrow::Cow;
use std::io::{self, Write};
use std::sync::LazyLock;

use serde_json::{Value, json};

include!(concat!(env!("OUT_DIR"), "/constants.rs"));

static HINTS: LazyLock<serde_json::Result<Value>> = LazyLock::new(|| {
    serde_json::from_slice(include_bytes!(concat!(env!("OUT_DIR"), "/hints.json")))
});

pub type Result<T, E = Error> = std::result::Result<T, E>;

pub enum Error {
    Invalid,
    Local,
    MissingField,
    Problem(u16, Cow<'static, str>),
}

impl From<io::Error> for Error {
    fn from(_: io::Error) -> Self {
        Self::Local
    }
}

impl Error {
    pub const fn bad(code: &'static str) -> Self {
        Self::Problem(400, Cow::Borrowed(code))
    }

    pub const UNCONFIRMED: Self =
        Self::Problem(503, Cow::Borrowed("connection_or_reply_unconfirmed"));
    pub const BAD_RESPONSE: Self = Self::Problem(502, Cow::Borrowed("bad_response"));

    fn message(code: &str) -> &str {
        let Ok(hints) = HINTS.as_ref() else {
            return code;
        };
        hints[code].as_str().unwrap_or(code)
    }

    pub fn tool_error(status: u16, code: &str) -> Value {
        json!({"error": {"code": code, "type": error_type(status), "message": Self::message(code)}})
    }

    pub fn report(&self) -> io::Result<()> {
        let code = match self {
            Self::Invalid | Self::Local | Self::MissingField => {
                "invalid_or_unavailable_local_config"
            }
            Self::Problem(_, code) => code.as_ref(),
        };
        let hint = Self::message(code);
        let mut output = io::stderr().lock();
        write!(output, "{{\"error\": {}", json!(code))?;
        if hint != code {
            write!(output, ", \"message\": {}", json!(hint))?;
        }
        writeln!(output, "}}")
    }
}
