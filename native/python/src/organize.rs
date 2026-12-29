use peach_organize::{self as organize, Action, Candidate, Evidence, File, Ledger, Step};
use pyo3::{exceptions::PyValueError, prelude::*};
use std::collections::HashMap;

type Template = (String, String, Vec<String>, &'static str, String);
type Input = (i64, String, String, String, String, String, bool, bool);
type Output = (i64, String, String, &'static str, &'static str);

#[pyfunction]
pub fn organize_template(
    template: &str,
    directory: bool,
    fields: HashMap<String, String>,
) -> Template {
    match organize::render(template, directory, &fields) {
        Ok(value) => (
            value.template,
            value.text,
            value.missing.into_iter().collect(),
            "",
            String::new(),
        ),
        Err(error) => (String::new(), String::new(), Vec::new(), error.0, error.1),
    }
}

#[pyfunction]
pub fn organize_plan(
    py: Python<'_>,
    rows: Vec<Input>,
    claimed: HashMap<String, i64>,
    max_path: usize,
) -> PyResult<Vec<Output>> {
    py.detach(move || {
        let files = rows
            .into_iter()
            .map(
                |(id, source, folded, state, path, key, same_drive, same_directory)| {
                    let candidate = match state.as_str() {
                        "outside" => Candidate::Outside,
                        "offline" => Candidate::Offline,
                        "missing" => Candidate::Missing,
                        "target" => Candidate::Target {
                            path,
                            folded: key,
                            same_drive,
                            same_directory,
                        },
                        _ => return Err(PyValueError::new_err("invalid organization candidate")),
                    };
                    Ok(File {
                        id,
                        source,
                        folded,
                        candidate,
                    })
                },
            )
            .collect::<PyResult<Vec<_>>>()?;
        Ok(organize::plan(files, claimed, max_path)
            .into_iter()
            .map(|row| {
                let (action, reason) = match row.action {
                    Action::Unchanged => ("unchanged", ""),
                    Action::Move => ("move", ""),
                    Action::Rename => ("rename", ""),
                    Action::Skip(reason) => ("skip", reason),
                };
                (row.id, row.source, row.target, action, reason)
            })
            .collect())
    })
}

fn evidence(value: &str) -> PyResult<Evidence> {
    match value {
        "missing" => Ok(Evidence::Missing),
        "same" => Ok(Evidence::Same),
        "other" => Ok(Evidence::Other),
        "unstamped" => Ok(Evidence::Unstamped),
        _ => Err(PyValueError::new_err("invalid organization evidence")),
    }
}

#[pyfunction]
pub fn organize_settle(
    position: &str,
    pending: bool,
    source: &str,
    target: &str,
) -> PyResult<&'static str> {
    let ledger = match position {
        "source" => Ledger::Source,
        "target" => Ledger::Target,
        "changed" => Ledger::Changed,
        _ => return Err(PyValueError::new_err("invalid organization position")),
    };
    Ok(
        match organize::settle(ledger, pending, evidence(source)?, evidence(target)?) {
            Step::RecordIntent => "record",
            Step::Rename => "rename",
            Step::Commit => "commit",
            Step::Complete => "complete",
            Step::Missing => "missing",
            Step::Changed => "changed",
            Step::Unverified => "unverified",
        },
    )
}

#[pyfunction]
pub fn organize_update(
    db: &Bound<'_, PyAny>,
    id: i64,
    source: &str,
    target: &str,
    name: &str,
) -> PyResult<i64> {
    db.call_method1("execute", (organize::UPDATE, (target, name, id, source)))?
        .getattr("rowcount")?
        .extract()
}
