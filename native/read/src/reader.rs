use std::fs::File;
use std::io::{self, Read, Seek, SeekFrom};
use std::ops::Range;
use std::path::Path;

pub const CHUNK: usize = 1 << 20;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct Stamp {
    pub size: u64,
    pub modified_ns: i128,
    pub device: u64,
    pub inode: u64,
}

impl Stamp {
    fn from_handle(file: &File) -> io::Result<Self> {
        let metadata = file.metadata()?;
        if !metadata.is_file() {
            return Err(io::ErrorKind::InvalidInput.into());
        }
        #[cfg(windows)]
        let (device, inode) = {
            let info = winapi_util::file::information(file)?;
            (info.volume_serial_number(), info.file_index())
        };
        #[cfg(unix)]
        let (device, inode) = {
            use std::os::unix::fs::MetadataExt;
            (metadata.dev(), metadata.ino())
        };
        let modified_ns = match metadata.modified()?.duration_since(std::time::UNIX_EPOCH) {
            Ok(t) => t.as_nanos() as i128,
            Err(e) => -(e.duration().as_nanos() as i128),
        };
        Ok(Self {
            size: metadata.len(),
            modified_ns,
            device,
            inode,
        })
    }
}

pub enum Layout<B> {
    Direct,
    Spliced {
        prefix: B,
        source: Range<u64>,
        suffix: B,
    },
}

/// Reads from one validated handle. Prefix and suffix stay borrowed from their original owner.
pub struct Reader<B> {
    file: File,
    layout: Layout<B>,
    length: u64,
    offset: u64,
}

fn authorized_directory(root: &Path, relative: &Path) -> io::Result<cap_std::fs::Dir> {
    use std::path::Component;
    if !root.is_absolute() || relative.as_os_str().is_empty() || !relative.components().all(|entry| {
        matches!(entry, Component::Normal(part) if !cfg!(windows) || !part.as_encoded_bytes().contains(&b':'))
    }) {
        return Err(io::ErrorKind::InvalidInput.into());
    }
    cap_std::fs::Dir::open_ambient_dir(root, cap_std::ambient_authority())
}

/// Bind a relative name to an authorized directory before giving the handle to a reader or decoder.
pub fn open_beneath(root: &Path, relative: &Path) -> io::Result<File> {
    Ok(authorized_directory(root, relative)?
        .open(relative)?
        .into_std())
}

pub fn parent_beneath(root: &Path, relative: &Path) -> io::Result<cap_std::fs::Dir> {
    let directory = authorized_directory(root, relative)?;
    match relative.parent() {
        Some(parent) if !parent.as_os_str().is_empty() => directory.open_dir(parent),
        _ => Ok(directory),
    }
}

/// Resolve existing ancestors before testing the desktop data roots. A missing leaf inside
/// a configured root is still a valid location, so the API can return its original 410.
pub fn reveal_target(path: &Path, roots: &[std::path::PathBuf]) -> Option<std::path::PathBuf> {
    use std::path::{Component, PathBuf};

    fn resolve(path: &Path) -> Option<PathBuf> {
        let mut missing = Vec::new();
        let mut node = path;
        loop {
            match node.canonicalize() {
                Ok(mut found) => {
                    for part in missing.into_iter().rev() {
                        found.push(part);
                    }
                    return Some(found);
                }
                Err(err) if err.kind() == io::ErrorKind::NotFound => {
                    if !matches!(node.components().next_back(), Some(Component::Normal(_)))
                        || node.symlink_metadata().is_ok()
                    {
                        return None;
                    }
                    missing.push(node.file_name()?);
                    node = node.parent()?;
                }
                Err(_) => return None,
            }
        }
    }
    let target = resolve(path)?;
    if !roots
        .iter()
        .filter_map(|root| resolve(root))
        .any(|root| target.starts_with(root))
    {
        return None;
    }
    #[cfg(windows)]
    if let Some(name) = target.to_str() {
        if let Some(share) = name.strip_prefix(r"\\?\UNC\") {
            return Some(PathBuf::from(format!(r"\\{share}")));
        }
        if let Some(local) = name.strip_prefix(r"\\?\")
            && local.as_bytes().get(1) == Some(&b':')
        {
            return Some(PathBuf::from(local));
        }
    }
    Some(target)
}

pub fn open_verified(root: &Path, relative: &Path, expected: Stamp) -> io::Result<File> {
    let file = open_beneath(root, relative)?;
    if Stamp::from_handle(&file)? != expected {
        return Err(io::Error::new(
            io::ErrorKind::NotFound,
            "media source changed",
        ));
    }
    Ok(file)
}

impl<B: AsRef<[u8]>> Reader<B> {
    pub fn open(
        root: &Path,
        relative: &Path,
        expected: Stamp,
        layout: Layout<B>,
    ) -> io::Result<Self> {
        let file = open_verified(root, relative, expected)?;
        let length = match &layout {
            Layout::Direct => expected.size,
            Layout::Spliced {
                prefix,
                source,
                suffix,
            } => {
                if source.end > expected.size {
                    return Err(io::ErrorKind::InvalidInput.into());
                }
                source
                    .end
                    .checked_sub(source.start)
                    .and_then(|n| n.checked_add(prefix.as_ref().len() as u64))
                    .and_then(|n| n.checked_add(suffix.as_ref().len() as u64))
                    .ok_or(io::ErrorKind::InvalidInput)?
            }
        };
        let mut reader = Self {
            file,
            layout,
            length,
            offset: 0,
        };
        if matches!(reader.layout, Layout::Spliced { .. }) {
            reader.seek(0)?;
        }
        Ok(reader)
    }

    pub fn seek(&mut self, offset: u64) -> io::Result<()> {
        if offset > self.length {
            return Err(io::ErrorKind::InvalidInput.into());
        }
        let physical = match &self.layout {
            Layout::Direct => offset,
            Layout::Spliced { prefix, source, .. } => {
                source.start
                    + offset
                        .saturating_sub(prefix.as_ref().len() as u64)
                        .min(source.end - source.start)
            }
        };
        self.file.seek(SeekFrom::Start(physical))?;
        self.offset = offset;
        Ok(())
    }

    pub fn available(&self, requested: usize) -> usize {
        (self.length - self.offset).min(requested.min(CHUNK) as u64) as usize
    }

    pub fn fill(&mut self, buf: &mut [u8]) -> io::Result<()> {
        if self.available(buf.len()) != buf.len() {
            return Err(io::ErrorKind::InvalidInput.into());
        }
        let end = self.offset + buf.len() as u64;
        match &self.layout {
            Layout::Direct => self.file.read_exact(buf)?,
            Layout::Spliced { prefix, suffix, .. } => {
                let prefix = prefix.as_ref();
                let suffix = suffix.as_ref();
                let body_start = prefix.len() as u64;
                let body_end = self.length - suffix.len() as u64;
                let before = end.min(body_start).saturating_sub(self.offset) as usize;
                let after = end.saturating_sub(body_end.max(self.offset)) as usize;
                let (head, rest) = buf.split_at_mut(before);
                let (body, tail) = rest.split_at_mut(rest.len() - after);
                if !head.is_empty() {
                    let begin = self.offset as usize;
                    head.copy_from_slice(&prefix[begin..begin + before]);
                }
                self.file.read_exact(body)?;
                if !tail.is_empty() {
                    let stop = (end - body_end) as usize;
                    tail.copy_from_slice(&suffix[stop - after..stop]);
                }
            }
        }
        self.offset = end;
        Ok(())
    }
}

#[cfg(test)]
mod tests;
