use crate::Result;
use serde::Deserialize;
use std::collections::HashMap;
use std::io::ErrorKind;
use std::path::{Path, PathBuf};
use std::{env, fs};

#[derive(Default, Deserialize)]
#[serde(default)]
struct Replication {
    enabled: bool,
    shared_root: String,
}

#[derive(Default, Deserialize)]
#[serde(default)]
pub struct Settings {
    #[serde(skip)]
    pub root: PathBuf,
    directories: HashMap<String, String>,
    replication: Replication,
}

#[derive(Deserialize)]
struct Marker {
    device: String,
    generation: i64,
}

fn marker(db: &Path) -> Result<Option<Marker>> {
    let mut path = db.as_os_str().to_owned();
    path.push(".sync.json");
    match fs::read(path) {
        Ok(data) => Ok(Some(serde_json::from_slice(&data)?)),
        Err(e) if e.kind() == ErrorKind::NotFound => Ok(None),
        Err(e) => Err(e.into()),
    }
}

impl Settings {
    pub fn empty(root: PathBuf) -> Self {
        Self {
            root,
            ..Default::default()
        }
    }

    pub fn load() -> Result<Self> {
        let root =
            PathBuf::from(env::var_os("PEACH_DATA_ROOT").ok_or("PEACH_DATA_ROOT is required")?);
        if !root.is_absolute() {
            return Err("PEACH_DATA_ROOT must be absolute".into());
        }
        let mut settings = match fs::read_to_string(root.join("config.toml")) {
            Ok(text) => toml::from_str::<Self>(&text).map_err(|_| "invalid config.toml")?,
            Err(e) if e.kind() == ErrorKind::NotFound => Self::default(),
            Err(e) => return Err(e.into()),
        };
        settings.root = root;
        Ok(settings)
    }

    pub fn directory(&self, key: &str) -> PathBuf {
        let name = self
            .directories
            .get(key)
            .map(|s| s.trim())
            .filter(|s| !s.is_empty());
        self.root.join(name.unwrap_or(key))
    }

    pub fn database(&self) -> PathBuf {
        self.directory("database").join("ledger.db")
    }

    /// 共享副本同代时优先。检查不登记新设备，也不自动取得写入权。
    pub fn check_writer(&self) -> Result<()> {
        if !self.replication.enabled {
            return Ok(());
        }
        let id = fs::read_to_string(self.directory("state").join("device-id"))?;
        if id.trim().is_empty() {
            return Err("missing device id".into());
        }
        let shared = match self.replication.shared_root.trim() {
            "" => self.root.with_file_name("peach-sync"),
            value => PathBuf::from(value),
        };
        let local = marker(&self.database())?;
        let other = marker(&shared.join("database/ledger.db"))?;
        let writer = local.into_iter().chain(other).max_by_key(|m| m.generation);
        if !writer.is_some_and(|m| m.device == id.trim()) {
            return Err("not the ledger writer".into());
        }
        Ok(())
    }
}
