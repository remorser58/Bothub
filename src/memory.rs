//! Precompiled scans for dispatch prompts and memory text.
use pyo3::{exceptions::PyValueError, prelude::*};
use regex::Regex;

#[pyclass(frozen, module = "_bothub")]
struct MemoryText {
    secret_start: Regex,
    token: Regex,
}

#[pymethods]
impl MemoryText {
    #[new]
    fn new(prefixes: &str, token: &str) -> PyResult<Self> {
        let compile =
            |pattern| Regex::new(pattern).map_err(|e| PyValueError::new_err(e.to_string()));
        Ok(Self {
            secret_start: compile(prefixes)?,
            token: compile(token)?,
        })
    }

    // Only reject texts without any credential prefix. Python owns the precise
    // Unicode boundaries, case folding, and order of the substitutions.
    fn may_contain_secret(&self, text: &str) -> bool {
        self.secret_start.is_match(text)
    }

    fn fts_query(&self, query: &str, limit: usize) -> String {
        let mut expression = String::new();
        for token in self.token.find_iter(query).take(limit) {
            if !expression.is_empty() {
                expression.push_str(" OR ");
            }
            expression.push('"');
            expression.push_str(token.as_str());
            expression.push('"');
        }
        expression
    }
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<MemoryText>()
}
