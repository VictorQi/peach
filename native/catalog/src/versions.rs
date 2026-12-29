use super::{
    clusters::clusters,
    parts::{File, marked, ordered},
};
use regex_automata::meta::Regex;
use std::{
    collections::{HashMap, HashSet},
    sync::LazyLock,
};

static RESOLUTION: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?i)(?:^|[^a-z0-9])(2160p|4k|1080p|720p|480p)(?:[^\d]|$)").unwrap()
});

pub fn resolution(name: &str, width: i64, height: i64) -> String {
    match width.min(height) {
        2000.. => "4K",
        1400.. => "1440p",
        1000.. => "1080p",
        700.. => "720p",
        1.. => "480p",
        _ => {
            let mut caps = RESOLUTION.create_captures();
            RESOLUTION.captures(name, &mut caps);
            let Some(m) = caps.get_group(1) else {
                return String::new();
            };
            let raw = name[m.range()].to_lowercase();
            if !matches!(raw.as_str(), "2160p" | "4k") {
                return raw;
            }
            "4K"
        }
    }
    .to_owned()
}

pub type Signature = (String, String, String);
pub struct Version {
    pub items: Vec<usize>,
    pub signature: Signature,
    pub multipart: bool,
    pub duration: f64,
    pub size: i128,
}

fn signature(file: &File) -> Signature {
    let label = ["修复", "美颜"]
        .into_iter()
        .find(|s| file.name.contains(s))
        .unwrap_or("");
    (
        file.edition.clone(),
        resolution(&file.name, file.width, file.height),
        label.to_owned(),
    )
}

fn make(files: &[File], items: Vec<usize>, multipart: bool) -> Version {
    let mut duration: f64 = 0.0;
    let mut size: i128 = 0;
    for &i in &items {
        let seconds = files[i].seconds.max(0.0);
        let length = i128::from(files[i].size.max(0));
        if multipart {
            duration += seconds;
            size += length;
        } else {
            duration = duration.max(seconds);
            size = size.max(length);
        }
    }
    Version {
        signature: signature(&files[items[0]]),
        items,
        multipart,
        duration,
        size,
    }
}

fn uncertain(signatures: &HashSet<&Signature>) -> bool {
    signatures.len() > 1
        && signatures.iter().any(|s| s.1.is_empty())
        && signatures
            .iter()
            .map(|s| (&s.0, &s.2))
            .collect::<HashSet<_>>()
            .len()
            == 1
}

pub fn partition(files: &[File]) -> Vec<Version> {
    let all: Vec<_> = (0..files.len()).collect();
    let full = ordered(files, &all);
    if !full.is_empty() {
        return vec![make(files, full, true)];
    }
    let mut buckets: HashMap<Signature, Vec<usize>> = HashMap::new();
    let mut sorted = all.clone();
    sorted.sort_by_key(|&i| files[i].id);
    for i in sorted {
        buckets.entry(signature(&files[i])).or_default().push(i);
    }
    if uncertain(&buckets.keys().collect())
        && buckets.values().any(|g| ordered(files, g).is_empty())
    {
        return all
            .into_iter()
            .map(|i| make(files, vec![i], false))
            .collect();
    }
    let mut versions = Vec::new();
    for group in buckets.into_values() {
        let mut parts = ordered(files, &group);
        if parts.is_empty() {
            parts = ordered(files, &marked(files, &group));
        }
        let claimed: HashSet<_> = parts.iter().copied().collect();
        if !parts.is_empty() {
            versions.push(make(files, parts, true));
        }
        let remaining: Vec<_> = group.into_iter().filter(|i| !claimed.contains(i)).collect();
        versions.extend(
            clusters(files, &remaining)
                .into_iter()
                .map(|g| make(files, g, false)),
        );
    }
    versions.sort_by_key(|v| files[v.items[0]].id);
    versions
}

pub enum Fold {
    Separate,
    Edition,
    VerifyNames,
}

pub fn foldable(signatures: &[Signature], forms: &[bool], durations: &[f64]) -> Fold {
    if signatures.len() < 2 {
        return Fold::Separate;
    }
    if signatures.iter().any(|s| s.0 != signatures[0].0) {
        return Fold::Edition;
    }
    let unique: HashSet<_> = signatures.iter().collect();
    if uncertain(&unique) || (unique.len() == 1 && forms.windows(2).all(|w| w[0] == w[1])) {
        return Fold::Separate;
    }
    let hi = durations.iter().copied().fold(0.0, f64::max);
    let lo = durations.iter().copied().fold(f64::INFINITY, f64::min);
    if hi - lo <= 15.0f64.max(hi * 0.10) {
        Fold::VerifyNames
    } else {
        Fold::Separate
    }
}

pub type LabelPart = HashMap<&'static str, String>;

pub fn labels(signatures: &[Signature], forms: &[bool]) -> Vec<Vec<LabelPart>> {
    let specs = signatures.windows(2).any(|w| w[0] != w[1]);
    let editions = signatures.windows(2).any(|w| w[0].0 != w[1].0);
    let forms_differ = forms.windows(2).any(|w| w[0] != w[1]);
    signatures
        .iter()
        .zip(forms)
        .map(|((edition, resolution, processing), &multiple)| {
            let spec = format!("{resolution} {processing}").trim().to_owned();
            let mut parts = Vec::new();
            let separator = LabelPart::from([("text", " · ".to_owned())]);
            if !specs || editions || spec.is_empty() {
                parts.push(LabelPart::from([(
                    "code",
                    format!("labels.catalogEdition.{edition}"),
                )]));
            }
            if specs && !spec.is_empty() {
                if !parts.is_empty() {
                    parts.push(separator.clone());
                }
                parts.push(LabelPart::from([("text", spec)]));
            }
            if forms_differ && !specs {
                let kind = if multiple { "multipart" } else { "singleFile" };
                parts.push(separator);
                parts.push(LabelPart::from([(
                    "code",
                    format!("labels.catalogVersions.{kind}"),
                )]));
            }
            parts
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn generated_partitions_never_drop_or_duplicate_assets() {
        for seed in 0..256 {
            let files: Vec<_> = (0..seed % 9 + 1)
                .map(|i| File {
                    id: i,
                    name: format!("MOV-260-{}.mp4", (i + seed) % 7),
                    stem: i.to_string(),
                    code: "MOV-260".into(),
                    seconds: (i * 305 % 120) as f64,
                    size: 17,
                    edition: "censored".into(),
                    width: 1920,
                    height: if seed % 2 == 0 { 1080 } else { 720 },
                })
                .collect();
            let mut selected: Vec<_> = partition(&files)
                .into_iter()
                .flat_map(|v| v.items)
                .collect();
            selected.sort_unstable();
            assert_eq!(selected, (0..files.len()).collect::<Vec<_>>());
        }
    }
}
