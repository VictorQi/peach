use peach_catalog::roots::{self, Declarations, Existing, Fields, Library, Source};
use pyo3::{
    exceptions::PyValueError,
    prelude::*,
    types::{PyDict, PyList, PyTuple},
};
use std::collections::{HashMap, HashSet};

type Dict<'py> = Bound<'py, PyDict>;
type Factory<'a, 'py> = &'a Bound<'py, PyAny>;
type Legacy = (String, String, String);
type Ownership = Vec<(String, String)>;
type Groups = Vec<(String, String, String)>;

#[pyfunction]
pub fn legacy_roots(
    records: Vec<Legacy>,
    icons: HashSet<String>,
    derive: Factory<'_, '_>,
) -> PyResult<(Ownership, Groups)> {
    let mut by_name = HashMap::new();
    let mut groups: Vec<Vec<usize>> = Vec::new();
    for (index, (_, name, _)) in records.iter().enumerate() {
        let group = *by_name.entry(name).or_insert_with(|| {
            groups.push(Vec::new());
            groups.len() - 1
        });
        groups[group].push(index);
    }
    let mut roots = vec![(String::new(), String::new()); records.len()];
    let mut libraries = Vec::new();
    for group in groups {
        let keys = group
            .iter()
            .map(|i| records[*i].0.as_str())
            .collect::<Vec<_>>();
        let library = derive
            .call1((roots::group_seed(&keys),))?
            .extract::<String>()?;
        let name = &records[group[0]].1;
        let icon = group
            .iter()
            .map(|i| &records[*i].2)
            .find(|s| !s.is_empty())
            .filter(|s| icons.contains(*s))
            .cloned()
            .unwrap_or_default();
        libraries.push((library.clone(), name.clone(), icon));
        for index in group {
            let key = format!("peach:storage-root:{}", records[index].0);
            roots[index] = (derive.call1((key,))?.extract()?, library.clone());
        }
    }
    Ok((roots, libraries))
}

fn issue(key: &str) -> PyErr {
    PyValueError::new_err(format!("errors.mediaIdentity.{key}"))
}

fn fields<'py>(py: Python<'py>, library: &Library) -> PyResult<Dict<'py>> {
    let out = PyDict::new(py);
    out.set_item("name", &library.name)?;
    out.set_item("icon", &library.icon)?;
    if !library.color.is_empty() {
        out.set_item("color", &library.color)?
    }
    if !library.policy.is_empty() {
        out.set_item("policy", &library.policy)?
    }
    if let Some(stages) = &library.stages {
        out.set_item("stages", stages)?
    }
    Ok(out)
}

type Stored = (String, String, String, String, String);
type Edit = (String, String, String, String, bool, String, String, Fields);

#[pyfunction]
pub fn configure_roots<'py>(
    stored: Vec<Stored>,
    known: HashMap<String, Fields>,
    edits: Vec<Edit>,
    new_id: Factory<'_, 'py>,
) -> PyResult<Bound<'py, PyList>> {
    let previous = stored
        .into_iter()
        .map(|(id, library, location, key, actual)| Existing {
            id,
            library,
            location,
            key,
            actual,
        })
        .collect::<Vec<_>>();
    let mut libraries = known;
    let mut declared = Declarations::default();
    let result = PyList::empty(new_id.py());
    for (root_id, key, location, actual, relocate, supplied, name, input) in edits {
        let source = Source {
            root_id,
            key,
            location,
            actual,
            relocate,
        };
        let old = source.matching(&previous).map_err(issue)?;
        let root = match old {
            Some(saved) => saved.id.clone(),
            None => new_id.call0()?.extract()?,
        };
        declared.claim(&root).map_err(issue)?;
        let library = match (supplied.is_empty(), old) {
            (false, _) => supplied,
            (true, Some(saved)) => saved.library.clone(),
            (true, None) => new_id.call0()?.extract()?,
        };
        let current = libraries.entry(library.clone()).or_default();
        let edited = Library::edit(&input, current, &name).map_err(issue)?;
        let row = fields(new_id.py(), &edited)?;
        declared.assign(&library, edited).map_err(issue)?;
        *current = row.extract()?;
        result.append((root, library, row))?;
    }
    Ok(result)
}

#[pyfunction]
pub fn root_positions(rows: Vec<(Vec<String>, Vec<String>, bool)>) -> PyResult<()> {
    roots::validate_positions(&rows).map_err(issue)
}

#[pyfunction]
pub fn root_steps(policy: &str, selection: &str) -> PyResult<Vec<&'static str>> {
    roots::steps(policy, selection).map_err(issue)
}

type Row = (String, String, String, String, String, String);
#[pyfunction]
pub fn project_roots<'py>(py: Python<'py>, rows: Vec<Row>) -> PyResult<Dict<'py>> {
    let mut projection = roots::Projection::default();
    for (location, root, mount, name, icon, cost) in rows {
        projection.add(location, root, mount, name, icon, cost);
    }
    let out = PyDict::new(py);
    let locations = PyDict::new(py);
    let mounts = PyDict::new(py);
    for (key, paths, values) in projection.paths {
        locations.set_item(&key, PyTuple::new(py, paths)?)?;
        if values.iter().any(|v| !v.is_empty()) {
            mounts.set_item(&key, PyTuple::new(py, values)?)?;
        }
    }
    out.set_item("locations", locations)?;
    out.set_item("mounts", mounts)?;
    for (name, pairs) in [
        ("library_names", projection.names),
        ("library_icons", projection.icons),
        ("media_costs", projection.costs),
    ] {
        let values = PyDict::new(py);
        for (key, value) in pairs {
            values.set_item(key, value)?;
        }
        out.set_item(name, values)?;
    }
    Ok(out)
}
