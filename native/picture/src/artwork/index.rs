use super::extension_type;
use std::collections::BTreeMap;
use std::fs::DirEntry;
use std::io;
use std::path::Path;
use std::time::UNIX_EPOCH;

type Versions = BTreeMap<String, String>;

fn each(root: &Path, mut visit: impl FnMut(&str, DirEntry) -> io::Result<()>) -> io::Result<()> {
    let files = match root.read_dir() {
        Ok(files) => files,
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(()),
        Err(error) => return Err(error),
    };
    for file in files {
        let file = file?;
        let name = file.file_name();
        let Some(name) = name.to_str() else {
            continue;
        };
        if file.file_type()?.is_file() {
            visit(&name.to_lowercase(), file)?;
        }
    }
    Ok(())
}

fn version(file: &DirEntry) -> io::Result<i128> {
    let time = file.metadata()?.modified()?;
    Ok(match time.duration_since(UNIX_EPOCH) {
        Ok(t) => t.as_nanos() as i128,
        Err(e) => -(e.duration().as_nanos() as i128),
    })
}

pub fn avatar_index(root: &Path) -> io::Result<(Versions, Vec<u64>)> {
    let mut images = Versions::new();
    let mut generated = Vec::new();
    each(root, |name, file| {
        if let Some(id) = name.strip_suffix(".img") {
            images.insert(id.to_string(), format!("{:x}", version(&file)?));
        } else if let Some(id) = name
            .strip_suffix(".jpg")
            .filter(|s| s.bytes().all(|b| b.is_ascii_digit()))
            .and_then(|stem| stem.parse().ok())
        {
            generated.push(id);
        }
        Ok(())
    })?;
    Ok((images, generated))
}

fn key(stem: &str) -> &str {
    stem.strip_suffix(".icon")
        .or_else(|| stem.strip_suffix(".logo"))
        .unwrap_or(stem)
}

pub fn logo_index(root: &Path, builtins: &Path) -> io::Result<Versions> {
    let mut versions: BTreeMap<String, i128> = BTreeMap::new();
    each(builtins, |name, _| {
        let path = Path::new(name);
        if extension_type(path).is_some()
            && let Some(stem) = path.file_stem().and_then(|v| v.to_str())
        {
            let key = key(stem);
            if !key.is_empty() {
                versions.entry(key.into()).or_default();
            }
        }
        Ok(())
    })?;
    each(root, |name, file| {
        if let Some(stem) = name.strip_suffix(".img") {
            let key = key(stem);
            if !key.is_empty() {
                let saved = versions.entry(key.into()).or_default();
                *saved = (*saved).max(version(&file)?);
            }
        }
        Ok(())
    })?;
    Ok(versions
        .into_iter()
        .map(|(name, v)| {
            (
                name,
                if v == 0 {
                    String::new()
                } else {
                    format!("{v:x}")
                },
            )
        })
        .collect())
}
