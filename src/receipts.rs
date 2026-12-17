//! Local receipt waits keyed by job, independent of the thread/inbox streams.
//! The registry counts active readers. The last reader removes its entry on
//! drop, even if Python raises before the wait or the peer goes away.
use pyo3::{exceptions::PyValueError, prelude::*};
use std::{
    collections::HashMap,
    sync::{Arc, Condvar, Mutex},
    time::Duration,
};

#[derive(Default)]
struct Change {
    revision: Mutex<u64>,
    signal: Condvar,
}

impl Change {
    fn publish(&self) {
        let mut revision = self
            .revision
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner);
        *revision = revision.wrapping_add(1);
        self.signal.notify_all();
    }
}

type Index = Arc<Mutex<HashMap<String, (usize, Arc<Change>)>>>;

#[pyclass(frozen)]
#[derive(Default)]
struct Receipts {
    readers: Index,
}

#[pymethods]
impl Receipts {
    #[new]
    fn new() -> Self {
        Self::default()
    }

    fn watch(&self, job: &str) -> Watch {
        let mut readers = self
            .readers
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner);
        let (count, change) = readers.entry(job.to_owned()).or_default();
        *count += 1;
        let seen = *change
            .revision
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner);
        Watch {
            index: Arc::clone(&self.readers),
            job: job.to_owned(),
            change: Arc::clone(change),
            seen,
        }
    }

    #[pyo3(signature = (job=None))]
    fn publish(&self, job: Option<&str>) {
        let readers = self
            .readers
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner);
        if let Some(key) = job {
            if let Some((_, change)) = readers.get(key) {
                change.publish();
            }
        } else {
            for (_, change) in readers.values() {
                change.publish();
            }
        }
    }
}

#[pyclass]
struct Watch {
    index: Index,
    job: String,
    change: Arc<Change>,
    seen: u64,
}

#[pymethods]
impl Watch {
    /// Subscribe before reading SQLite. A commit in the gap advances the
    /// revision, so the wait returns immediately without holding the GIL.
    fn wait(&mut self, py: Python<'_>, seconds: f64) -> PyResult<()> {
        let duration = Duration::try_from_secs_f64(seconds)
            .map_err(|_| PyValueError::new_err("invalid wait"))?;
        let state = &self.change;
        self.seen = py.detach(|| {
            let revision = state
                .revision
                .lock()
                .unwrap_or_else(std::sync::PoisonError::into_inner);
            let (revision, _) = state
                .signal
                .wait_timeout_while(revision, duration, |current| *current == self.seen)
                .unwrap_or_else(std::sync::PoisonError::into_inner);
            *revision
        });
        Ok(())
    }
}

impl Drop for Watch {
    fn drop(&mut self) {
        let mut readers = self
            .index
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner);
        if let Some((count, _)) = readers.get_mut(&self.job) {
            *count -= 1;
            if *count == 0 {
                readers.remove(&self.job);
            }
        }
    }
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<Receipts>()
}
