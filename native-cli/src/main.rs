//! One-shot client and stdio transport for the local Bot Hub.
mod api;
mod cli;
mod config;
mod contract;
mod http;
mod json;
mod mcp;
mod schema;

use std::env;
use std::ffi::OsString;
use std::io::{self, Write};
use std::os::unix::process::CommandExt;
use std::path::PathBuf;
use std::process::{Command, ExitCode};
use std::sync::Arc;
use std::sync::atomic::AtomicBool;

use clap::Parser;
use signal_hook::consts::{SIGINT, SIGTERM};

use cli::Cli;
use contract::{FINAL, Result};

fn script() -> io::Result<PathBuf> {
    if let Some(root) = env::var_os("BOTHUB_ROOT").filter(|root| !root.is_empty()) {
        return Ok(PathBuf::from(root).join("bothub.py"));
    }
    let executable = env::current_exe()?;
    let target = executable.ancestors().nth(2);
    let root = target
        .filter(|dir| dir.ends_with("target"))
        .and_then(std::path::Path::parent)
        .ok_or_else(|| io::Error::other("set BOTHUB_ROOT for relocated clients"))?;
    Ok(root.join("bothub.py"))
}

fn interpreter() -> OsString {
    if let Some(python) = env::var_os("BOTHUB_PYTHON").filter(|s| !s.is_empty()) {
        return python;
    }
    // A launcher with no PATH gets Apple's Python 3.9 from execvp.
    #[cfg(target_os = "macos")]
    if env::var_os("PATH").is_none_or(|s| s.is_empty()) {
        for path in ["/opt/homebrew/bin/python3", "/usr/local/bin/python3"] {
            if std::path::Path::new(path).is_file() {
                return path.into();
            }
        }
    }
    "python3".into()
}

// Only preflight can reach this branch. Once stdin or a request is consumed,
// a failed operation always belongs to this client, even with no acknowledgement.
fn python() -> Result<ExitCode> {
    Err(Command::new(interpreter())
        .arg("-B")
        .arg(script()?)
        .args(env::args_os().skip(1))
        .env("BOTHUB_NATIVE_CLI", "0")
        .exec()
        .into())
}

fn display(reply: &http::Reply) -> Result<ExitCode> {
    let value = &reply.fields;
    let mut output = io::stdout().lock();
    json::write_pretty(&mut output, &reply.text)?;
    writeln!(output)?;
    if value["discord_checks_ok"] == false || value["slack_checks_ok"] == false {
        return Ok(ExitCode::FAILURE);
    }
    let state = value["state"].as_str().unwrap_or_default();
    Ok(match value["verification"].as_str() {
        Some("pending") => 3.into(),
        Some("mismatch") => 2.into(),
        _ if state != "completed" && FINAL.contains(&state) => 2.into(),
        _ => ExitCode::SUCCESS,
    })
}

fn run() -> Result<ExitCode> {
    let Ok(args) = Cli::try_parse() else {
        return python();
    };
    if config::needs_python() {
        return python();
    }
    for signal in [SIGINT, SIGTERM] {
        signal_hook::flag::register_conditional_shutdown(
            signal,
            0,
            Arc::new(AtomicBool::new(true)),
        )?;
    }
    let client = config::Client::new(args.as_peer)?;
    match args.command.run(&client)? {
        Some(response) => display(&response),
        None => Ok(ExitCode::SUCCESS),
    }
}

fn main() -> io::Result<ExitCode> {
    match run() {
        Ok(code) => Ok(code),
        Err(error) => {
            error.report()?;
            Ok(ExitCode::FAILURE)
        }
    }
}
