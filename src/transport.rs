//! Blocking loopback HTTP for the authenticated sibling APIs. A socket belongs to
//! exactly one in-flight request. Never pool a partial or ambiguous response.
use pyo3::{
    exceptions::{PyConnectionRefusedError, PyOSError, PyValueError},
    prelude::*,
    types::PyBytes,
};
use std::{
    collections::HashMap,
    io::{self, BufReader, Write},
    net::{Ipv4Addr, SocketAddr, TcpStream},
    sync::{LazyLock, Mutex},
    time::{Duration, Instant},
};

mod gateway;
mod response;

type Idle = HashMap<u16, Vec<TcpStream>>;
static IDLE: LazyLock<Mutex<Idle>> = LazyLock::new(Mutex::default);

fn take(port: u16) -> Option<TcpStream> {
    loop {
        let socket = {
            let mut idle = IDLE
                .lock()
                .unwrap_or_else(std::sync::PoisonError::into_inner);
            let bucket = idle.get_mut(&port)?;
            let socket = bucket.pop()?;
            if bucket.is_empty() {
                idle.remove(&port);
            }
            socket
        };
        // EOF or unsolicited bytes make this connection unsafe to reuse.
        if socket.set_nonblocking(true).is_ok()
            && matches!(socket.peek(&mut [0]), Err(e) if e.kind() == io::ErrorKind::WouldBlock)
            && socket.set_nonblocking(false).is_ok()
        {
            return Some(socket);
        }
    }
}

fn recycle(port: u16, socket: TcpStream) {
    let mut idle = IDLE
        .lock()
        .unwrap_or_else(std::sync::PoisonError::into_inner);
    if idle.len() >= 32 && !idle.contains_key(&port) {
        return;
    }
    let bucket = idle.entry(port).or_default();
    if bucket.len() < 8 {
        bucket.push(socket);
    }
}

#[pyfunction]
fn close_idle() {
    IDLE.lock()
        .unwrap_or_else(std::sync::PoisonError::into_inner)
        .clear();
}

struct TimedSocket {
    socket: TcpStream,
    until: Instant,
    inactivity: Duration,
}

impl TimedSocket {
    fn remaining(&self) -> io::Result<Duration> {
        let left = self.until.saturating_duration_since(Instant::now());
        if left.is_zero() {
            return Err(io::ErrorKind::TimedOut.into());
        }
        Ok(left.min(self.inactivity))
    }

    fn send(&mut self, mut data: &[u8]) -> io::Result<()> {
        while !data.is_empty() {
            self.socket.set_write_timeout(Some(self.remaining()?))?;
            let written = self.socket.write(data)?;
            if written == 0 {
                return Err(io::ErrorKind::WriteZero.into());
            }
            data = &data[written..];
        }
        Ok(())
    }
}

impl io::Read for TimedSocket {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        self.socket.set_read_timeout(Some(self.remaining()?))?;
        self.socket.read(buf)
    }
}

struct Request {
    port: u16,
    timeout: Duration,
    wire: Vec<u8>,
    read_only: bool,
}

impl Request {
    fn transact(
        &self,
        socket: TcpStream,
        grace: Duration,
    ) -> io::Result<(response::Reply, Option<TcpStream>)> {
        let mut timed = TimedSocket {
            socket,
            until: Instant::now() + self.timeout + grace,
            inactivity: self.timeout,
        };
        timed.send(&self.wire)?;
        let mut reader = BufReader::new(timed);
        let reply = response::receive(&mut reader)?;
        let socket =
            (reply.persistent && reader.buffer().is_empty()).then(|| reader.into_inner().socket);
        Ok((reply, socket))
    }

    fn exchange(&self, socket: TcpStream) -> io::Result<(u16, Vec<u8>)> {
        let (reply, reusable) = self.transact(socket, Duration::from_secs(2))?;
        if let Some(socket) = reusable {
            recycle(self.port, socket);
        }
        Ok((reply.code, reply.body))
    }

    fn run(&self) -> PyResult<(u16, Vec<u8>)> {
        if let Some(socket) = take(self.port) {
            match self.exchange(socket) {
                Ok(value) => return Ok(value),
                Err(e)
                    if self.read_only
                        && matches!(
                            e.kind(),
                            io::ErrorKind::ConnectionReset
                                | io::ErrorKind::BrokenPipe
                                | io::ErrorKind::UnexpectedEof
                        ) => {}
                Err(e) => return Err(PyOSError::new_err(e.to_string())),
            }
        }
        let addr = SocketAddr::from((Ipv4Addr::LOCALHOST, self.port));
        // Only a failure *before* sending any bytes is a preflight failure.
        let socket = TcpStream::connect_timeout(&addr, self.timeout)
            .map_err(|e| PyConnectionRefusedError::new_err(e.to_string()))?;
        self.exchange(socket)
            .map_err(|e| PyOSError::new_err(e.to_string()))
    }
}

fn request(
    port: u16,
    path: &str,
    headers: HashMap<String, String>,
    timeout: u32,
    body: Option<&[u8]>,
) -> PyResult<Request> {
    if !path.starts_with('/')
        || !path.bytes().all(|b| b.is_ascii_graphic())
        || timeout == 0
        || port == 0
    {
        return Err(PyValueError::new_err("Invalid local request"));
    }
    let method = if body.is_some() { "POST" } else { "GET" };
    let mut wire = Vec::with_capacity(384 + body.map_or(0, <[u8]>::len));
    write!(
        wire,
        "{method} {path} HTTP/1.1\r\nAccept-Encoding: identity\r\n"
    )?;
    for (name, value) in headers {
        if !name.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-')
            || name.is_empty()
            || !value.bytes().all(|b| b.is_ascii_graphic() || b == b' ')
        {
            return Err(PyValueError::new_err("Invalid local header"));
        }
        write!(wire, "{name}: {value}\r\n")?;
    }
    if let Some(payload) = body {
        write!(wire, "Content-Length: {}\r\n", payload.len())?;
    }
    wire.extend_from_slice(b"\r\n");
    wire.extend_from_slice(body.unwrap_or_default());
    Ok(Request {
        port,
        timeout: Duration::from_secs(timeout.into()),
        wire,
        read_only: body.is_none(),
    })
}

#[pyfunction]
#[pyo3(signature = (port, path, headers, timeout, body=None))]
fn exchange<'py>(
    py: Python<'py>,
    port: u16,
    path: &str,
    headers: HashMap<String, String>,
    timeout: u32,
    body: Option<&[u8]>,
) -> PyResult<(u16, Bound<'py, PyBytes>)> {
    let local = request(port, path, headers, timeout, body)?;
    let (code, bytes) = py.detach(|| local.run())?;
    Ok((code, PyBytes::new(py, &bytes)))
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<gateway::Gateway>()?;
    m.add_function(wrap_pyfunction!(exchange, m)?)?;
    m.add_function(wrap_pyfunction!(close_idle, m)?)
}
