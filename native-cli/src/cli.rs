//! Only commands parsed here are eligible for native dispatch.
use std::io::{self, Read, Write};
use std::time::{Duration, Instant};

use clap::builder::PossibleValuesParser;
use clap::{Args, Parser, Subcommand};
use serde_json::{Value, json};

use crate::api::call;
use crate::config::Client;
use crate::contract::{Error, FINAL, GRANTS, PROMPT_BYTES, ROLES, Result};
use crate::http::Reply;
use crate::mcp;

#[derive(Parser)]
pub struct Cli {
    #[arg(long)]
    pub as_peer: Option<String>,
    #[command(subcommand)]
    pub command: Action,
}

#[derive(Subcommand)]
pub enum Action {
    Status,
    Inbox {
        #[arg(long, default_value_t = 0)]
        after: i64,
        #[arg(long, default_value_t = 0)]
        wait: i64,
        #[arg(long)]
        follow: bool,
    },
    Jobs {
        #[arg(long)]
        active: bool,
        #[arg(long, default_value_t = 0)]
        after: i64,
    },
    Get {
        id: String,
        #[arg(long, default_value_t = 0)]
        wait: i64,
    },
    Cancel {
        id: String,
    },
    Runs {
        id: String,
        #[arg(long, default_value_t = 0)]
        after: i64,
    },
    Usage {
        #[arg(long, default_value_t = 7)]
        days: i64,
    },
    Submit(Delegation),
    Ask {
        #[command(flatten)]
        task: Delegation,
        #[arg(long, default_value_t = 90)]
        wait: i64,
    },
    Mcp {
        #[arg(long)]
        room: Option<String>,
    },
}

#[derive(Args)]
pub struct Delegation {
    model: String,
    prompt: String,
    #[arg(long)]
    key: String,
    #[arg(long)]
    account: Option<String>,
    #[arg(long, default_value = "worker", value_parser = PossibleValuesParser::new(ROLES.iter().copied()))]
    role: String,
    #[arg(long, default_value_t = 3600)]
    ttl_seconds: i64,
    #[arg(long, default_value = "none", value_parser = PossibleValuesParser::new(GRANTS.iter().copied()))]
    workspace: String,
    #[arg(long)]
    thread: Option<String>,
    #[arg(long)]
    no_share: bool,
}

impl Action {
    pub fn run(self, client: &Client) -> Result<Option<Reply>> {
        let response = match self {
            Self::Status => call(client, "hub_status", json!({})),
            Self::Inbox {
                after,
                wait,
                follow,
            } => return inbox(client, after, wait, follow),
            Self::Jobs { active, after } => {
                call(client, "hub_jobs", json!({"active":active, "after":after}))
            }
            Self::Get { id, wait } => call(client, "hub_result", json!({"id":id, "wait":wait})),
            Self::Cancel { id } => call(client, "hub_cancel", json!({"id":id})),
            Self::Runs { id, after } => call(client, "hub_runs", json!({"id":id, "after":after})),
            Self::Usage { days } => call(client, "hub_usage", json!({"days":days})),
            Self::Submit(task) => task.delegate(client, 0),
            Self::Ask { task, wait } => task.delegate(client, wait),
            Self::Mcp { room } => {
                mcp::serve(client, room.as_deref())?;
                return Ok(None);
            }
        };
        response.map(Some)
    }
}

fn inbox(client: &Client, mut after: i64, wait: i64, follow: bool) -> Result<Option<Reply>> {
    let wait = if follow && wait == 0 { 25 } else { wait };
    let mut out = io::stdout().lock();
    loop {
        let batch = call(
            client,
            "hub_thread_read",
            json!({"after":after,"wait":wait,"inbox":true}),
        )?;
        if !follow {
            return Ok(Some(batch));
        }
        for note in batch.fields["posts"]
            .as_array()
            .ok_or(Error::BAD_RESPONSE)?
        {
            out.write_all(&crate::json::request_body(note)?)?;
            out.write_all(b"\n")?;
            out.flush()?;
        }
        after = batch.fields["next_after"]
            .as_i64()
            .ok_or(Error::BAD_RESPONSE)?;
    }
}

impl Delegation {
    fn arguments(self) -> Result<Value> {
        let prompt = if self.prompt == "-" {
            let mut text = Vec::new();
            io::stdin()
                .lock()
                .take(PROMPT_BYTES + 1)
                .read_to_end(&mut text)?;
            String::from_utf8(text).map_err(|_| Error::bad("invalid_text"))?
        } else {
            self.prompt
        };
        let mut task = json!({
            "model": self.model.to_lowercase(), "prompt": prompt, "key": self.key,
            "role": self.role, "ttl_seconds": self.ttl_seconds, "workspace": self.workspace
        });
        if let Some(id) = self.thread {
            task["thread"] = id.into();
            task["share"] = (!self.no_share).into();
        } else if self.no_share {
            return Err(Error::bad("invalid_share"));
        }
        if let Some(account) = self.account {
            task["account"] = account.into();
        }
        Ok(task)
    }

    fn delegate(self, client: &Client, wait: i64) -> Result<Reply> {
        let seconds = u64::try_from(wait)
            .ok()
            .filter(|&s| s <= 3600)
            .ok_or(Error::bad("invalid_wait"))?;
        let mut job = call(client, "hub_delegate", self.arguments()?)?;
        if seconds == 0 {
            return Ok(job);
        }
        let deadline = Instant::now() + Duration::from_secs(seconds);
        loop {
            let state = job.fields["state"].as_str().ok_or(Error::Invalid)?;
            if FINAL.contains(&state) {
                break;
            }
            let left = deadline.saturating_duration_since(Instant::now());
            let next = left
                .saturating_add(Duration::from_millis(999))
                .as_secs()
                .min(25);
            if next == 0 {
                break;
            }
            let id = job.fields.get("id").ok_or(Error::Invalid)?;
            job = call(client, "hub_result", json!({"id":id, "wait":next}))?;
        }
        Ok(job)
    }
}
