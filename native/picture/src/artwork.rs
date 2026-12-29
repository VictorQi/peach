//! Resolve only application-owned artwork names below the two configured roots.
use image::ImageReader;
use peach_read::reader::open_beneath;
use std::fs::{self, File};
use std::io::{self, BufReader, Read};
use std::path::{Path, PathBuf};

mod index;
pub use index::{avatar_index, logo_index};

const EXTENSIONS: &[(&str, &str)] = &[
    ("png", "image/png"),
    ("jpg", "image/jpeg"),
    ("gif", "image/gif"),
    ("ico", "image/x-icon"),
    ("bmp", "image/bmp"),
    ("webp", "image/webp"),
    ("avif", "image/avif"),
    ("svg", "image/svg+xml"),
];

fn extension_type(path: &Path) -> Option<&'static str> {
    let ext = path.extension()?.to_str()?;
    EXTENSIONS
        .iter()
        .find(|(suffix, _)| suffix.eq_ignore_ascii_case(ext))
        .map(|v| v.1)
}

fn checked_name(key: &str) -> io::Result<()> {
    if key.is_empty()
        || key.len() > 240
        || !key
            .chars()
            .all(|ch| ch.is_alphanumeric() || matches!(ch, '-' | '_'))
    {
        return Err(io::ErrorKind::InvalidInput.into());
    }
    Ok(())
}

fn file(root: &Path, name: &Path) -> io::Result<Option<File>> {
    match fs::symlink_metadata(root.join(name)) {
        Ok(meta) if meta.is_file() => open_beneath(root, name).map(Some),
        Ok(_) => Ok(None),
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(e) => Err(e),
    }
}

fn declared(bytes: &[u8]) -> Option<&'static str> {
    if bytes.len() > 4096 {
        return None;
    }
    let bare = std::str::from_utf8(bytes)
        .ok()?
        .trim()
        .split(';')
        .next()?
        .trim();
    EXTENSIONS
        .iter()
        .map(|v| v.1)
        .chain(["image/vnd.microsoft.icon", "image/jpg", "image/tiff"])
        .find(|mime| mime.eq_ignore_ascii_case(bare))
}

// Old .img files without a .ct retain the original per-route default.
// With a corrupt sidecar, prefer a recognized signature to user-controlled header text.
fn content_type(
    root: &Path,
    name: &Path,
    image: &mut File,
    default: &'static str,
) -> io::Result<&'static str> {
    if let Some(mime) = extension_type(name) {
        return Ok(mime);
    }
    let mut side = name.as_os_str().to_os_string();
    side.push(".ct");
    let Some(side) = file(root, Path::new(&side))? else {
        return Ok(default);
    };
    let mut bytes = Vec::new();
    side.take(4097).read_to_end(&mut bytes)?;
    if let Some(mime) = declared(&bytes) {
        return Ok(mime);
    }
    use std::io::Seek;
    let mut header = [0; 16];
    let n = image.read(&mut header)?;
    image.rewind()?;
    Ok(image::guess_format(&header[..n]).map_or(default, |fmt| fmt.to_mime_type()))
}

pub fn entity(root: &Path, key: &str) -> io::Result<Option<&'static str>> {
    checked_name(key)?;
    let name = PathBuf::from(format!("{key}.img"));
    let Some(mut image) = file(root, &name)? else {
        return Ok(None);
    };
    content_type(root, &name, &mut image, "image/jpeg").map(Some)
}

struct Logo {
    path: PathBuf,
    mime: &'static str,
    area: u64,
}

impl Logo {
    fn open(root: &Path, name: &Path, measure: bool) -> io::Result<Option<Self>> {
        let Some(mut file) = file(root, name)? else {
            return Ok(None);
        };
        let mime = content_type(root, name, &mut file, "image/x-icon")?;
        let area = if !measure {
            0
        } else if mime == "image/svg+xml" {
            u64::MAX
        } else {
            // Only dimensions influence ranking. Unmeasurable files remain eligible.
            ImageReader::new(BufReader::new(file.take(1024 * 1024)))
                .with_guessed_format()?
                .into_dimensions()
                .map_or(0, |(w, h)| u64::from(w) * u64::from(h))
        };
        Ok(Some(Self {
            path: root.join(name),
            mime,
            area,
        }))
    }
}

fn matching(root: &Path, stem: &str, bundled: bool) -> io::Result<Option<PathBuf>> {
    let entries = match root.read_dir() {
        Ok(files) => files,
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(None),
        Err(e) => return Err(e),
    };
    let wanted = stem.to_lowercase();
    let mut result: Option<PathBuf> = None;
    for entry in entries {
        let entry = entry?;
        let name = PathBuf::from(entry.file_name());
        let valid = if bundled {
            extension_type(&name).is_some()
        } else {
            name.extension()
                .is_some_and(|v| v.eq_ignore_ascii_case("img"))
        };
        if valid
            && name
                .file_stem()
                .and_then(|v| v.to_str())
                .is_some_and(|v| v.to_lowercase() == wanted)
            && entry.file_type()?.is_file()
            && result.as_ref().is_none_or(|old| name < *old)
        {
            result = Some(name);
        }
    }
    Ok(result)
}

fn find(root: &Path, builtins: &Path, stem: &str, measure: bool) -> io::Result<Option<Logo>> {
    let exact = PathBuf::from(format!("{stem}.img"));
    if let Some(logo) = Logo::open(root, &exact, measure)? {
        return Ok(Some(logo));
    }
    if let Some(name) = matching(root, stem, false)? {
        return Logo::open(root, &name, measure);
    }
    match matching(builtins, stem, true)? {
        Some(name) => Logo::open(builtins, &name, measure),
        None => Ok(None),
    }
}

pub fn logo(
    root: &Path,
    builtins: &Path,
    key: &str,
    variant: &str,
    minimum: u32,
) -> io::Result<Option<(PathBuf, &'static str)>> {
    checked_name(key)?;
    let find = |suffix: &str, measure| find(root, builtins, &format!("{key}{suffix}"), measure);
    let picked = match variant {
        "ring" | "large" => {
            let icon = find(".icon", true)?;
            if variant == "ring"
                && icon
                    .as_ref()
                    .is_some_and(|v| v.area >= u64::from(minimum).pow(2))
            {
                icon
            } else {
                // The last equal maximum wins. Prefer wordmark, then icon, then plain.
                [find("", true)?, icon, find(".logo", true)?]
                    .into_iter()
                    .flatten()
                    .max_by_key(|v| v.area)
            }
        }
        "logo" | "icon" => match find(&format!(".{variant}"), false)? {
            Some(value) => Some(value),
            None => find("", false)?,
        },
        _ => find("", false)?,
    };
    let Some(selected) = picked else {
        return Ok(None);
    };
    let path = selected.path;
    // APFS may accept the requested case. Keep the authorized parent and use the stored basename.
    #[cfg(target_os = "macos")]
    let path = {
        let stored = path.canonicalize()?;
        path.with_file_name(stored.file_name().ok_or(io::ErrorKind::InvalidData)?)
    };
    Ok(Some((path, selected.mime)))
}

#[cfg(test)]
mod tests;
