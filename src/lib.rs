//! Native request processing. SQLite and authorization remain owned by the hub.
use pyo3::prelude::*;

mod context;
mod discord;
mod fingerprint;
mod memory;
mod receipts;
mod transport;
mod wire;

#[pymodule]
fn _bothub(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add("API_VERSION", 1)?;
    context::register(module)?;
    fingerprint::register(module)?;
    discord::register(module)?;
    memory::register(module)?;
    receipts::register(module)?;
    transport::register(module)?;
    wire::register(module)
}
