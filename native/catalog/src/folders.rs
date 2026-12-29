//! Directory membership is derived only from ledger paths. Never open a mount.
use std::collections::HashMap;

pub const ASSETS: &str = "SELECT location,path,medium FROM asset WHERE path IS NOT NULL AND path<>'' \
                          AND COALESCE(disposal,'') NOT IN ('trash','vanished') ORDER BY id";
pub fn scope(recursive: bool) -> &'static str {
    if recursive {
        "(a.location=? AND substr(replace(a.path,'/',char(92)),1,?)=? COLLATE NOCASE)"
    } else {
        "(a.location=? AND substr(replace(a.path,'/',char(92)),1,?)=? COLLATE NOCASE AND instr(substr(replace(a.path,'/',char(92)),?),char(92))=0)"
    }
}

pub struct Node {
    pub id: String,
    pub location: String,
    pub path: String,
    pub parent: Option<usize>,
    pub root: usize,
    pub files: usize,
    pub videos: usize,
    pub children: bool,
}

#[derive(Default)]
pub struct Tree {
    pub nodes: Vec<Node>,
    keys: HashMap<String, usize>,
    roots: Vec<(usize, Vec<String>)>,
}

impl Tree {
    fn add(&mut self, id: String, location: &str, path: &str, parent: Option<usize>) -> usize {
        if let Some(&pos) = self.keys.get(&id) {
            return pos;
        }
        let pos = self.nodes.len();
        let root = parent.map_or(pos, |i| self.nodes[i].root);
        self.keys.insert(id.clone(), pos);
        self.nodes.push(Node {
            id,
            location: location.to_owned(),
            path: path.to_owned(),
            parent,
            root,
            files: 0,
            videos: 0,
            children: false,
        });
        pos
    }

    pub fn declare(&mut self, id: String, location: &str, path: &str, parts: Vec<String>) {
        let pos = self.add(id, location, path, None);
        self.roots
            .push((pos, parts.into_iter().map(|s| s.to_lowercase()).collect()));
    }

    pub fn chain<E>(
        &mut self,
        location: &str,
        directory: &[String],
        mut identity: impl FnMut(&str, &str) -> Result<String, E>,
    ) -> Result<Vec<usize>, E> {
        let folded: Vec<_> = directory.iter().map(|s| s.to_lowercase()).collect();
        let Some((base, prefix)) = self
            .roots
            .iter()
            .filter(|(i, parts)| self.nodes[*i].location == location && folded.starts_with(parts))
            .max_by_key(|(_, parts)| parts.len())
        else {
            return Ok(vec![]);
        };
        let mut pos = *base;
        let mut path = self.nodes[pos].path.clone();
        let mut chain = vec![pos];
        for part in &directory[prefix.len()..] {
            if !path.ends_with('\\') && !path.ends_with(':') {
                path.push('\\');
            }
            path.push_str(part);
            self.nodes[pos].children = true;
            pos = self.add(identity(location, &path)?, location, &path, Some(pos));
            chain.push(pos);
        }
        Ok(chain)
    }

    pub fn count(&mut self, chain: &[usize], video: bool) {
        for &i in chain {
            self.nodes[i].files += 1;
            self.nodes[i].videos += usize::from(video);
        }
    }
}

// A trailing slash, trailing dot or UNC prefix changes PureWindowsPath.parent.
// Only cache ordinary file prefixes where the directory is unambiguous.
pub fn prefix(path: &str) -> Option<&str> {
    let (dir, leaf) = path.rsplit_once(['\\', '/'])?;
    if dir.is_empty()
        || leaf.is_empty()
        || leaf == "."
        || dir
            .bytes()
            .take(2)
            .filter(|b| matches!(b, b'/' | b'\\'))
            .count()
            == 2
    {
        return None;
    }
    Some(dir)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn longest_root_wins_without_leaking_siblings_or_locations() {
        let mut index = Tree::default();
        index.declare("a".into(), "local", "a", vec!["a".into()]);
        index.declare("ab".into(), "local", r"a\b", vec!["a".into(), "b".into()]);
        for i in 0..1024 {
            let source = if i % 2 == 0 { "local" } else { "other" };
            let part = if i % 4 == 0 { "B" } else { "bc" };
            let path = vec!["A".into(), part.into(), format!("child-{}", i % 8)];
            let chain = index
                .chain(source, &path, |_, s| Ok::<_, ()>(s.to_owned()))
                .unwrap();
            assert_eq!(chain.is_empty(), i % 2 != 0);
            index.count(&chain, i % 3 == 0);
        }
        assert_eq!((index.nodes[0].files, index.nodes[1].files), (256, 256));
        assert!(index.nodes.iter().all(|x| x.videos <= x.files));
        assert_eq!(prefix(r"R:\one\file.mp4"), Some(r"R:\one"));
        for path in [r"\\server\video\file", "d:/a/.", "d:/a/", "file"] {
            assert_eq!(prefix(path), None);
        }
    }
}
