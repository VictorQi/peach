#![forbid(unsafe_code)]
use peach_read::reader::{Layout, Reader, Stamp};
use peach_read::{Form, RangeError, parse};
use pyo3::exceptions::{PyIndexError, PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use pyo3::pybacked::PyBackedBytes;
use std::path::PathBuf;
use std::sync::{Mutex, MutexGuard};

type Splice = (PyBackedBytes, u64, u64, PyBackedBytes);
type FileIdentity = (u64, i128, u64, u64);

enum State {
    Open(Reader<PyBackedBytes>),
    Closed,
}

impl State {
    fn reader(&mut self) -> PyResult<&mut Reader<PyBackedBytes>> {
        match self {
            Self::Open(reader) => Ok(reader),
            Self::Closed => Err(PyValueError::new_err("closed playback handle")),
        }
    }
}

#[pyclass(frozen, name = "Reader", module = "_peach_native")]
struct StreamFile(Mutex<State>);

impl StreamFile {
    fn lock(&self) -> PyResult<MutexGuard<'_, State>> {
        self.0
            .lock()
            .map_err(|_| PyRuntimeError::new_err("playback handle unavailable"))
    }
}

#[pymethods]
impl StreamFile {
    #[new]
    fn open(
        py: Python<'_>,
        root: PathBuf,
        relative: PathBuf,
        identity: FileIdentity,
        splice: Option<Splice>,
    ) -> PyResult<Self> {
        let (size, modified_ns, device, inode) = identity;
        // CPython exposes the extended Windows volume serial. BY_HANDLE_FILE_INFORMATION uses its low DWORD.
        #[cfg(windows)]
        let device = device & u32::MAX as u64;
        let stamp = Stamp {
            size,
            modified_ns,
            device,
            inode,
        };
        let layout = match splice {
            None => Layout::Direct,
            Some((prefix, start, end, suffix)) => Layout::Spliced {
                prefix,
                source: start..end,
                suffix,
            },
        };
        let reader = py.detach(move || Reader::open(&root, &relative, stamp, layout))?;
        Ok(Self(Mutex::new(State::Open(reader))))
    }

    fn seek(&self, py: Python<'_>, offset: u64) -> PyResult<u64> {
        py.detach(|| {
            self.lock()?.reader()?.seek(offset)?;
            Ok(offset)
        })
    }

    fn read(&self, py: Python<'_>, size: usize) -> PyResult<Vec<u8>> {
        py.detach(|| {
            let mut state = self.lock()?;
            let reader = state.reader()?;
            let mut result = vec![0; reader.available(size)];
            reader.fill(&mut result)?;
            Ok(result)
        })
    }

    fn close(&self, py: Python<'_>) -> PyResult<()> {
        py.detach(|| {
            *self.lock()? = State::Closed;
            Ok(())
        })
    }
}

#[pymodule]
mod _peach_native {
    #[pymodule_export]
    use super::StreamFile;

    type Versions = std::collections::BTreeMap<String, String>;

    #[pyfunction]
    fn avatar_index(py: Python<'_>, root: PathBuf) -> PyResult<(Versions, Vec<u64>)> {
        Ok(py.detach(move || peach_picture::artwork::avatar_index(&root))?)
    }

    #[pyfunction]
    fn logo_index(py: Python<'_>, root: PathBuf, builtins: PathBuf) -> PyResult<Versions> {
        Ok(py.detach(move || peach_picture::artwork::logo_index(&root, &builtins))?)
    }

    #[pyfunction]
    fn entity_image(py: Python<'_>, root: PathBuf, key: String) -> PyResult<Option<&'static str>> {
        Ok(py.detach(move || peach_picture::artwork::entity(&root, &key))?)
    }

    #[pyfunction]
    fn logo(
        py: Python<'_>,
        root: PathBuf,
        builtins: PathBuf,
        key: String,
        variant: String,
        minimum: u32,
    ) -> PyResult<Option<(PathBuf, &'static str)>> {
        Ok(py.detach(move || {
            peach_picture::artwork::logo(&root, &builtins, &key, &variant, minimum)
        })?)
    }

    #[pyfunction]
    fn inspect_avatar(py: Python<'_>, data: PyBackedBytes) -> Option<(u32, u32, &'static str)> {
        py.detach(move || peach_picture::inspect_avatar(&data))
    }

    #[pyfunction]
    fn dimensions(py: Python<'_>, data: PyBackedBytes) -> PyResult<Option<(u32, u32)>> {
        Ok(py.detach(move || peach_picture::dimensions(&data))?)
    }

    #[pyfunction]
    fn crop(
        py: Python<'_>,
        data: PyBackedBytes,
        edges: [u32; 4],
        quality: u8,
    ) -> PyResult<Option<Vec<u8>>> {
        Ok(py.detach(move || peach_picture::crop(&data, edges, quality))?)
    }

    #[pyfunction]
    fn clamp_box(width: u32, height: u32, edges: [f64; 4]) -> Option<[u32; 4]> {
        peach_picture::clamp_box(width, height, edges)
    }

    #[pyfunction]
    fn thumbnail_limit() -> usize {
        peach_picture::MAX_BYTES
    }

    #[pyfunction]
    fn thumbnail(
        py: Python<'_>,
        data: PyBackedBytes,
        edge: u32,
        quality: Option<u8>,
    ) -> PyResult<Option<Vec<u8>>> {
        py.detach(move || peach_picture::thumbnail(&data, edge, quality))
            .map_err(|error| match error.kind() {
                std::io::ErrorKind::InvalidInput => PyValueError::new_err("thumbnail settings"),
                _ => error.into(),
            })
    }

    #[pyfunction]
    fn smb_range(value: &str, size: u64) -> PyResult<(u64, i128, u16)> {
        match peach_read::smb_range(value, size) {
            Ok(None) => Ok((0, i128::from(size) - 1, 200)),
            Ok(Some(range)) => Ok((range.start, i128::from(range.end) - 1, 206)),
            Err(_) => Err(PyValueError::new_err("range")),
        }
    }

    #[pyfunction]
    fn pointer(content: &[u8]) -> PyResult<Option<&str>> {
        peach_read::pointer(content)
            .map_err(|_| pyo3::exceptions::PyUnicodeError::new_err("invalid UTF-8"))
    }
    use super::*;

    #[pyfunction]
    fn ranges(value: &str, size: u64, limit: usize, spliced: bool) -> PyResult<Vec<(u64, u64)>> {
        let form = if spliced {
            Form::Spliced
        } else {
            Form::Regular { limit }
        };
        match parse(value, size, form) {
            Ok(windows) => Ok(windows.into_iter().map(|r| (r.start, r.end)).collect()),
            Err(RangeError::Malformed(reason)) => Err(PyValueError::new_err(reason)),
            Err(RangeError::Unsatisfiable) => Err(PyIndexError::new_err(size)),
        }
    }
}
