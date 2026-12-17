//! Per-invocation identity and per-request credential checks.
use std::env;
use std::fs::{self, File, Metadata};
use std::io::Read;
use std::os::unix::fs::MetadataExt;
use std::path::{Component, Path, PathBuf};

use rustix::fs::{Mode, OFlags, open, openat};
use rustix::process::getuid;

use crate::contract::{Error, PRODUCTS, RESERVED, Result};

pub struct Client {
    home: PathBuf,
    peer: Option<String>,
}

pub struct Credentials {
    pub port: u16,
    pub token: String,
}

pub fn needs_python() -> bool {
    // Let pathlib resolve named user homes and int() handle non-ASCII port spellings.
    env::var_os("BOTHUB_HOME").is_some_and(|s| {
        let name = s.as_encoded_bytes();
        name.starts_with(b"~") && name != b"~" && !name.starts_with(b"~/")
    }) || ["BOTHUB_PORT", "BOTHUB_PEER_PORT"].iter().any(|key| {
        env::var_os(key).is_some_and(|v| {
            !v.as_encoded_bytes().is_ascii() || v.as_encoded_bytes().contains(&b'_')
        })
    })
}

fn port(key: &str, default: u16) -> Result<u16> {
    let Some(value) = env::var_os(key) else {
        return Ok(default);
    };
    value
        .to_str()
        .and_then(|s| s.trim().parse::<u16>().ok())
        .filter(|&v| v != 0)
        .ok_or(Error::bad("invalid_ports"))
}

fn valid_peer(name: &str) -> bool {
    PRODUCTS.contains(&name)
        || (name != "owner"
            && !RESERVED.contains(&name)
            && name.len() <= 32
            && name.as_bytes().first().is_some_and(u8::is_ascii_lowercase)
            && name
                .bytes()
                .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || matches!(c, b'_' | b'-')))
}

fn private(meta: &Metadata, directory: bool) -> Result<()> {
    let kind = if directory {
        meta.is_dir()
    } else {
        meta.is_file() && meta.nlink() == 1 && meta.len() <= 4096
    };
    let group_or_other = meta.mode() & 0o077;
    if kind && meta.uid() == getuid().as_raw() && group_or_other == 0 {
        Ok(())
    } else {
        Err(Error::Invalid)
    }
}

impl Client {
    pub fn new(peer: Option<String>) -> Result<Self> {
        if peer.as_deref().is_some_and(|name| !valid_peer(name)) {
            return Err(Error::bad("invalid_peer"));
        }
        let raw = env::var_os("BOTHUB_HOME")
            .filter(|s| !s.is_empty())
            .unwrap_or_else(|| "~/.bothub".into());
        let path = Path::new(&raw);
        let home = if let Ok(relative) = path.strip_prefix("~") {
            env::home_dir().ok_or(Error::Local)?.join(relative)
        } else {
            path.to_path_buf()
        };
        let home = std::path::absolute(home)?.components().collect();
        Ok(Self { home, peer })
    }

    pub const fn is_peer(&self) -> bool {
        self.peer.is_some()
    }

    fn key_file(&self) -> String {
        match self.peer.as_deref() {
            None => "owner.key".into(),
            Some("modu") if self.home.join("peer-modu.key").symlink_metadata().is_ok() => {
                "peer-modu.key".into()
            }
            Some(name) if PRODUCTS.contains(&name) => format!("{name}.key"),
            Some(name) => format!("peer-{name}.key"),
        }
    }

    pub fn credentials(&self) -> Result<Credentials> {
        let owner = port("BOTHUB_PORT", 8091)?;
        let peer = port("BOTHUB_PEER_PORT", 8092)?;
        if owner == peer {
            return Err(Error::bad("invalid_ports"));
        }
        let port = if self.is_peer() { peer } else { owner };
        if self.home.components().any(|c| c == Component::ParentDir) {
            return Err(Error::Invalid);
        }
        private(&fs::symlink_metadata(&self.home)?, true)?;
        let flags = OFlags::RDONLY | OFlags::CLOEXEC | OFlags::NONBLOCK | OFlags::NOFOLLOW;
        let directory = File::from(
            open(&self.home, flags | OFlags::DIRECTORY, Mode::empty()).map_err(|_| Error::Local)?,
        );
        private(&directory.metadata()?, true)?;
        let name = self.key_file();
        private(&fs::symlink_metadata(self.home.join(&name))?, false)?;
        let file = File::from(
            openat(directory, name.as_str(), flags, Mode::empty()).map_err(|_| Error::Local)?,
        );
        private(&file.metadata()?, false)?;
        let mut bytes = Vec::with_capacity(64);
        file.take(4097).read_to_end(&mut bytes)?;
        while matches!(bytes.last(), Some(b'\r' | b'\n')) {
            bytes.pop();
        }
        if !(1..=4096).contains(&bytes.len()) || !bytes.iter().all(u8::is_ascii_graphic) {
            return Err(Error::Invalid);
        }
        if bytes.len() != 43
            || !bytes
                .iter()
                .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'_' | b'-'))
        {
            return Err(Error::bad("unsafe_token"));
        }
        let token = String::from_utf8(bytes).map_err(|_| Error::Invalid)?;
        Ok(Credentials { port, token })
    }
}
