use peach_catalog::{
    self as catalog, Page,
    filters::{Args, Filter, Value, Vocabulary},
};
use pyo3::{IntoPyObjectExt, exceptions::PyValueError, prelude::*, types::PyList};

#[pyclass(frozen, module = "_peach_native")]
pub struct CatalogPage(Page);

#[pymethods]
impl CatalogPage {
    #[new]
    fn new(
        sort: &str,
        direction: &str,
        seed: &str,
        day: i64,
        limit: i64,
        offset: i64,
        count: bool,
    ) -> PyResult<Self> {
        let order = catalog::order(sort, direction, seed, day).map_err(PyValueError::new_err)?;
        Ok(Self(Page::new(order, limit, offset, count)))
    }
    #[getter]
    fn order(&self) -> &str {
        &self.0.order
    }
    #[getter]
    fn limit(&self) -> i64 {
        self.0.limit
    }
    #[getter]
    fn offset(&self) -> i64 {
        self.0.offset
    }
    #[getter]
    fn fetch(&self) -> i64 {
        self.0.fetch()
    }

    fn rows<'py>(
        &self,
        connection: &Bound<'py, PyAny>,
        region: &str,
        predicates: Vec<String>,
        params: &Bound<'py, PyList>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let sql = self.0.select(region, &predicates);
        let bindings = params.call_method0("copy")?;
        bindings.call_method1("append", (self.0.fetch(),))?;
        bindings.call_method1("append", (self.0.offset,))?;
        connection
            .call_method1("execute", (sql, bindings))?
            .call_method0("fetchall")
    }

    #[staticmethod]
    fn aggregate<'py>(
        connection: &Bound<'py, PyAny>,
        work_key: &str,
        predicates: Vec<String>,
        params: &Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyAny>> {
        connection
            .call_method1("execute", (catalog::totals(work_key, &predicates), params))?
            .call_method0("fetchone")
    }
}

#[pyfunction]
pub fn catalog_choices(raw: &str) -> PyResult<Vec<&str>> {
    catalog::filters::choices(raw).map_err(PyValueError::new_err)
}

#[pyfunction]
pub fn catalog_content(
    py: Python<'_>,
    args: Args,
    regions: Vec<String>,
    fts: bool,
    vocab: (&str, &str, &str, &str),
) -> PyResult<(Vec<String>, Vec<Py<PyAny>>)> {
    let vocabulary = Vocabulary {
        region: vocab.0,
        year: vocab.1,
        jav: vocab.2,
        portrait: vocab.3,
    };
    let filter = Filter::build(&args, vocabulary, regions, fts).map_err(PyValueError::new_err)?;
    let params = filter
        .bindings
        .into_iter()
        .map(|v| match v {
            Value::Text(s) => s.into_py_any(py),
            Value::Seconds(f) => f.into_py_any(py),
        })
        .collect::<PyResult<_>>()?;
    Ok((filter.clauses, params))
}

use peach_catalog::folders::{self, Tree};
use pyo3::types::PyDict;
use std::collections::HashMap;

#[pyfunction]
pub fn folder_scope(
    py: Python<'_>,
    location: &str,
    path: &str,
    recursive: bool,
) -> PyResult<(&'static str, Py<PyList>)> {
    let prefix = format!("{}\\", path.trim_end_matches('\\'));
    let length = prefix.chars().count();
    let params = PyList::empty(py);
    params.append(location)?;
    params.append(length)?;
    params.append(prefix)?;
    if !recursive {
        params.append(length + 1)?;
    }
    Ok((folders::scope(recursive), params.unbind()))
}

type Root = (String, String, String, Vec<String>);

#[pyfunction]
pub fn folder_index<'py>(
    connection: &Bound<'py, PyAny>,
    roots: Vec<Root>,
    parent: &Bound<'py, PyAny>,
    identity: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyDict>> {
    let mut index = Tree::default();
    for (id, location, path, parts) in roots {
        index.declare(id, &location, &path, parts);
    }
    let mut cache: HashMap<_, Vec<usize>> = HashMap::new();
    let rows = connection.call_method1("execute", (folders::ASSETS,))?;
    for row in rows.try_iter()? {
        let row = row?;
        let location = row
            .get_item(0)?
            .extract::<Option<String>>()?
            .unwrap_or_default();
        let path = row.get_item(1)?.extract::<String>()?;
        let video = row.get_item(2)?.extract::<Option<String>>()?.as_deref() == Some("video");
        let group = folders::prefix(&path).map(|p| (location.clone(), p.to_owned()));
        if let Some(found) = group.as_ref().and_then(|k| cache.get(k)) {
            index.count(found, video);
            continue;
        }
        let parts = parent.call1((&path,))?.extract::<Vec<String>>()?;
        let chain = index.chain(&location, &parts, |location, path| {
            identity.call1((location, path))?.extract()
        })?;
        index.count(&chain, video);
        if let Some(key) = group {
            if cache.len() == 8192 {
                cache.clear();
            }
            cache.insert(key, chain);
        }
    }
    let out = PyDict::new(connection.py());
    for node in &index.nodes {
        let row = PyDict::new(connection.py());
        row.set_item("id", &node.id)?;
        row.set_item("location", &node.location)?;
        row.set_item("path", &node.path)?;
        row.set_item("parent", node.parent.map(|p| &index.nodes[p].id))?;
        row.set_item("root", &index.nodes[node.root].id)?;
        row.set_item("files", node.files)?;
        row.set_item("videos", node.videos)?;
        row.set_item("has_children", node.children)?;
        out.set_item(&node.id, row)?;
    }
    Ok(out)
}

#[pyfunction]
pub fn library_groups<'py>(
    catalog: &Bound<'py, PyDict>,
    stored: &Bound<'py, PyDict>,
    icons: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyList>> {
    let py = catalog.py();
    let mut groups = Vec::new();
    let mut order = HashMap::new();
    for (id, entry) in stored.iter() {
        let key = entry.get_item("library_id")?.extract::<String>()?;
        let pos = *order.entry(key.clone()).or_insert_with(|| {
            groups.push((key, PyList::empty(py), std::collections::HashSet::new()));
            groups.len() - 1
        });
        let (_, roots, locations) = &mut groups[pos];
        locations.insert(entry.get_item("location")?.extract::<String>()?);
        let root = entry.cast::<PyDict>()?.copy()?;
        root.set_item("root_id", id)?;
        roots.append(root)?;
    }
    let result = PyList::empty(py);
    for (key, roots, locations) in groups {
        let record = catalog.as_any().get_item(&key)?;
        let row = PyDict::new(py);
        row.set_item("id", key)?;
        row.set_item("name", record.get_item("name")?)?;
        row.set_item("roots", roots)?;
        let icon = record.call_method1("get", ("icon",))?;
        if icons.contains(&icon)? {
            row.set_item("icon", icon)?;
        } else if locations.len() == 1 {
            row.set_item("icon", locations.iter().next())?;
        } else {
            row.set_item("icon", "database")?;
        }
        row.set_item("color", record.call_method1("get", ("color", ""))?)?;
        let policy = record.call_method1("get", ("policy",))?;
        if policy.is_truthy()? {
            row.set_item("policy", policy)?;
        } else {
            row.set_item("policy", "auto")?;
        }
        result.append(row)?;
    }
    Ok(result)
}

#[pyfunction]
pub fn library_index<'py>(
    libraries: &Bound<'py, PyList>,
    metered: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyList>> {
    let py = libraries.py();
    let result = PyList::empty(py);
    for item in libraries.iter() {
        let row = PyDict::new(py);
        for key in ["id", "name", "icon", "color", "policy", "stages"] {
            row.set_item(key, item.get_item(key)?)?;
        }
        let roots = PyList::empty(py);
        let mut paid = false;
        for root in item.get_item("roots")?.try_iter()? {
            let root = root?;
            let public = PyDict::new(py);
            let location = root.get_item("location")?;
            public.set_item("root_id", root.get_item("root_id")?)?;
            public.set_item("location", &location)?;
            roots.append(public)?;
            paid = paid
                || metered
                    .call1((location, root.get_item("root")?))?
                    .is_truthy()?;
        }
        row.set_item("folders", roots.len())?;
        row.set_item("roots", roots)?;
        row.set_item("metered", paid)?;
        result.append(row)?;
    }
    Ok(result)
}
