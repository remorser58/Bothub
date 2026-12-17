//! Gateway capability checks and the subsequent generation share one TCP connection.
use super::request;
use pyo3::{exceptions::PyConnectionError, prelude::*, types::PyBytes};
use std::{
    collections::HashMap,
    net::{Ipv4Addr, SocketAddr, TcpStream},
    time::Duration,
};

#[pyclass]
pub(super) struct Gateway {
    port: u16,
    socket: Option<TcpStream>,
}

type Receipt<'py> = (u16, Vec<(String, String)>, Bound<'py, PyBytes>);

#[pymethods]
impl Gateway {
    #[new]
    fn new(py: Python<'_>, port: u16, timeout: u32) -> PyResult<Self> {
        let addr = SocketAddr::from((Ipv4Addr::LOCALHOST, port));
        let socket =
            py.detach(|| TcpStream::connect_timeout(&addr, Duration::from_secs(timeout.into())))?;
        Ok(Self {
            port,
            socket: Some(socket),
        })
    }

    #[getter]
    fn connected(&self) -> bool {
        self.socket.is_some()
    }

    fn close(&mut self) {
        self.socket = None;
    }

    #[pyo3(signature=(path,headers,timeout,body=None))]
    fn exchange<'py>(
        &mut self,
        py: Python<'py>,
        path: &str,
        mut headers: HashMap<String, String>,
        timeout: u32,
        body: Option<&[u8]>,
    ) -> PyResult<Receipt<'py>> {
        headers.insert("Host".to_owned(), format!("127.0.0.1:{}", self.port));
        let operation = request(self.port, path, headers, timeout, body)?;
        let socket = self
            .socket
            .take()
            .ok_or_else(|| PyConnectionError::new_err("Gateway disconnected"))?;
        let (response, next) = py.detach(|| operation.transact(socket, Duration::ZERO))?;
        self.socket = next;
        Ok((
            response.code,
            response.evidence,
            PyBytes::new(py, &response.body),
        ))
    }
}
