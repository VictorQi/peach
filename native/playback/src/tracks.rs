//! Directory matches follow the existing casefold order. File identity and localized names stay with the host.
use crate::captions::MAX_INPUT;
use std::collections::{HashMap, HashSet};
use std::io::{self, Read};
use std::path::Path;

pub fn list(root: &Path, movie: &Path, suffixes: &HashSet<String>) -> io::Result<Vec<String>> {
    let directory = peach_read::reader::parent_beneath(root, movie)?;
    let mut names = Vec::new();
    for entry in directory.entries()? {
        let entry = entry?;
        let Ok(name) = entry.file_name().into_string() else {
            continue;
        };
        if let Some((base, extension)) = name.rsplit_once('.')
            && !base.is_empty()
            && suffixes.contains(&name[base.len()..].to_ascii_lowercase())
            && !extension.is_empty()
            && entry.file_type()?.is_file()
        {
            names.push(name);
        }
    }
    Ok(names)
}

pub fn read(root: &Path, relative: &Path) -> io::Result<Option<Vec<u8>>> {
    let file = peach_read::reader::open_beneath(root, relative)?;
    let meta = file.metadata()?;
    if !meta.is_file() || !root.join(relative).symlink_metadata()?.is_file() {
        return Err(io::ErrorKind::NotFound.into());
    }
    if meta.len() > MAX_INPUT as u64 {
        return Ok(None);
    }
    let mut bytes = Vec::with_capacity(meta.len() as usize);
    file.take(MAX_INPUT as u64 + 1).read_to_end(&mut bytes)?;
    Ok((bytes.len() <= MAX_INPUT).then_some(bytes))
}

pub fn preferred_chinese(languages: &[String]) -> Option<usize> {
    languages
        .iter()
        .enumerate()
        .filter_map(|(i, language)| {
            let tag = language.to_ascii_lowercase();
            let priority = match tag.as_str() {
                "zh-hans" | "zh-cn" | "zh-sg" => 0,
                "zh" => 1,
                value if value.starts_with("zh-") => 2,
                _ => return None,
            };
            Some((priority, i))
        })
        .min()
        .map(|(_, i)| i)
}

pub struct Rules {
    languages: HashMap<String, String>,
    suffixes: HashSet<String>,
    compound: Vec<String>,
}

pub type Match = (String, Option<usize>, &'static str);

fn stem(name: &str) -> &str {
    name.rsplit_once('.')
        .filter(|(base, _)| !base.is_empty())
        .map_or(name, |(base, _)| base)
}

fn separator(c: char) -> bool {
    matches!(c, '.' | '-' | '_' | ' ')
}

impl Rules {
    pub fn new(languages: HashMap<String, String>, suffixes: HashSet<String>) -> Self {
        let mut compound: Vec<_> = languages
            .keys()
            .filter(|t| t.contains('-'))
            .cloned()
            .collect();
        compound.sort_by_key(|token| std::cmp::Reverse(token.len()));
        Self {
            languages,
            suffixes,
            compound,
        }
    }

    fn split<'a>(&self, text: &'a str) -> Option<(&'a str, &'a str)> {
        for token in &self.compound {
            if let Some(head) = text.strip_suffix(token)
                && let Some(base) = head.strip_suffix(separator)
            {
                return Some((base, &text[head.len()..]));
            }
        }
        text.rsplit_once(separator)
            .filter(|(head, tail)| !head.is_empty() && !tail.is_empty())
    }

    fn identify(&self, name: &str, videos: &HashMap<&str, usize>) -> Match {
        let mut base = stem(name);
        let mut matched = videos.get(base).copied();
        let kind = if matched.is_some() { "exact" } else { "suffix" };
        let mut language = None;
        for _ in 0..3 {
            let Some((head, tail)) = self.split(base) else {
                break;
            };
            if !self.suffixes.contains(tail) {
                break;
            }
            if language.is_none() {
                language = self.languages.get(tail);
            }
            base = head;
            if matched.is_none() {
                matched = videos.get(base).copied();
            }
        }
        (
            language.cloned().unwrap_or_default(),
            matched,
            if matched.is_some() { kind } else { "orphan" },
        )
    }

    pub fn directory(&self, names: &[String], sorted_videos: &[String]) -> Vec<Match> {
        let mut videos = HashMap::with_capacity(sorted_videos.len());
        for (index, item) in sorted_videos.iter().enumerate() {
            videos.entry(stem(item)).or_insert(index);
        }
        names
            .iter()
            .map(|name| self.identify(name, &videos))
            .collect()
    }
}
