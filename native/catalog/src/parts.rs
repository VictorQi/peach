//! Read-only grouping for saved assets. Indices always address the original rows.
use regex_automata::meta::Regex;
use std::sync::LazyLock;

fn regex(pattern: &str) -> Regex {
    Regex::new(pattern).expect("static catalog pattern")
}
static MARK: LazyLock<Regex> = LazyLock::new(|| {
    regex(concat!(
        r"(?i)(?:(?:^|[^a-z0-9])(?:part|pt|cd|disc|disk|dvd|vol|fhd)?[-_ ]?(0|0?[1-9]|[1-9]\d|[a-h])",
        r"|\d(?:(?:part|pt|cd|disc|disk|dvd|vol)[-_ ]?(0|0?[1-9]|[1-9]\d|[a-h])|([a-h])))\.[a-z0-9]{2,4}$"
    ))
});
static CIRCLE: LazyLock<Regex> = LazyLock::new(|| regex(r"(?i)[-_ ]([①-⑳])[^.]*\.[a-z0-9]{2,4}$"));
static COLLECTION: LazyLock<Regex> = LazyLock::new(|| {
    regex(r"(?i)^FC(?:2)?[-_ ]?(?:PPV[-_ ]?)?(\d{5,})(?:【[^】]*】)?(.*?)\.[a-z0-9]{2,4}$")
});
static BONUS: LazyLock<Regex> =
    LazyLock::new(|| regex(r"(?i)^(?:[-_ ](?:sp|gift)[-_ ]?(\d{1,2})?|[（(]特典[）)])$"));
static EPISODE: LazyLock<Regex> = LazyLock::new(|| regex(r"^[-_ ](\d{1,2})$"));
static DIGITS: LazyLock<Regex> = LazyLock::new(|| regex(r"\d{5,}"));

#[derive(Debug)]
pub struct File {
    pub id: i64,
    pub name: String,
    pub code: String,
    pub stem: String,
    pub seconds: f64,
    pub size: i64,
    pub edition: String,
    pub width: i64,
    pub height: i64,
}

fn mark(name: &str) -> (String, usize) {
    let name = name.strip_suffix('\n').unwrap_or(name);
    let mut m = MARK.create_captures();
    MARK.captures(name, &mut m);
    for group in 1..=3 {
        if let Some(found) = m.get_group(group) {
            let start = m.get_match().unwrap().start();
            let skipped = if group == 1 {
                0
            } else {
                name[start..].chars().next().unwrap().len_utf8()
            };
            return (name[found.range()].to_lowercase(), start + skipped);
        }
    }
    let mut m = CIRCLE.create_captures();
    CIRCLE.captures(name, &mut m);
    if let Some(found) = m.get_group(1) {
        let number = name[found.range()].chars().next().unwrap() as u32 - '①' as u32 + 1;
        return (number.to_string(), m.get_match().unwrap().start());
    }
    (String::new(), 0)
}

pub fn marker(name: &str) -> String {
    mark(name).0
}

pub fn strip_tail(names: &[&str]) -> Vec<String> {
    if names.len() < 2 {
        return vec![];
    }
    let mut parts = Vec::new();
    for name in names {
        let Some((stem, ext)) = name.rsplit_once('.') else {
            return vec![];
        };
        if stem.is_empty() {
            return vec![];
        }
        parts.push((stem, ext));
    }
    let mut common = parts[0].0;
    for (stem, _) in &parts[1..] {
        let n = common
            .chars()
            .rev()
            .zip(stem.chars().rev())
            .take_while(|(a, b)| a == b)
            .map(|(a, _)| a.len_utf8())
            .sum::<usize>();
        common = &common[common.len() - n..];
        if common.is_empty() {
            return vec![];
        }
    }
    let Some(at) = common.find(['-', '_', '.', ' ']) else {
        return vec![];
    };
    let length = common.len() - at;
    if parts.iter().any(|(s, _)| s.len() == length) {
        return vec![];
    }
    parts
        .into_iter()
        .map(|(stem, ext)| format!("{}.{ext}", &stem[..stem.len() - length]))
        .collect()
}

fn decimal(raw: &str) -> Option<u32> {
    raw.chars().try_fold(0u32, |n, c| {
        let digit = match c {
            '０'..='９' => c as u32 - '０' as u32,
            _ => c.to_digit(10)?,
        };
        n.checked_mul(10)?.checked_add(digit)
    })
}

#[derive(Eq, PartialEq, Ord, PartialOrd)]
enum Label {
    Main,
    Episode(u32),
    Bonus(u32),
}

fn label(code: &str, name: &str) -> Option<Label> {
    let code = code.strip_prefix("FC2-PPV-")?;
    let mut m = COLLECTION.create_captures();
    COLLECTION.captures(name, &mut m);
    if &name[m.get_group(1)?.range()] != code {
        return None;
    }
    let tail = &name[m.get_group(2)?.range()];
    if tail.is_empty() {
        return Some(Label::Main);
    }
    let mut m = BONUS.create_captures();
    BONUS.captures(tail, &mut m);
    if m.is_match() {
        let number = if let Some(s) = m.get_group(1) {
            decimal(&tail[s.range()])?
        } else {
            1
        };
        return Some(Label::Bonus(number));
    }
    let mut m = EPISODE.create_captures();
    EPISODE.captures(tail, &mut m);
    Some(Label::Episode(decimal(&tail[m.get_group(1)?.range()])?))
}

pub fn collection_label(code: &str, name: &str) -> String {
    match label(code, name) {
        Some(Label::Main) => "main".to_owned(),
        Some(Label::Bonus(n)) => format!("bonus-{n}"),
        Some(Label::Episode(n)) => n.to_string(),
        None => String::new(),
    }
}

fn collection(files: &[File], group: &[usize]) -> Option<Vec<usize>> {
    let code = &files[group[0]].code;
    let mut labels = Vec::new();
    for &i in group {
        if files[i].code != *code {
            return None;
        }
        labels.push((label(code, &files[i].name)?, i));
    }
    labels.sort_unstable();
    if labels.windows(2).any(|w| w[0].0 == w[1].0)
        || !labels.iter().any(|(l, _)| matches!(l, Label::Bonus(_)))
        || (labels[0].0 == Label::Main
            && labels.iter().any(|(l, _)| matches!(l, Label::Episode(_))))
    {
        return None;
    }
    Some(labels.into_iter().map(|(_, i)| i).collect())
}

fn explicit_code(prefix: &str, code: &str) -> bool {
    let Some(number) = code.strip_prefix("FC2-PPV-") else {
        return false;
    };
    let prefix = prefix.trim().to_uppercase();
    if prefix.starts_with("FC2") {
        return DIGITS
            .find(&prefix)
            .is_some_and(|m| &prefix[m.range()] == number);
    }
    prefix
        .strip_prefix("FC")
        .and_then(|p| p.strip_prefix(['-', '_', ' ']))
        == Some(number)
}

fn by_markers(files: &[File], group: &[usize], names: &[&str]) -> Option<Vec<usize>> {
    let mut bare = None;
    let mut order = Vec::new();
    let mut letters = None;
    let mut codes_match = true;
    let code = &files[group[0]].code;
    for (&i, &name) in group.iter().zip(names) {
        let (part, start) = mark(name);
        if part.is_empty() {
            if bare.replace(i).is_some() {
                return None;
            }
            continue;
        }
        let letter = part.as_bytes()[0].is_ascii_alphabetic();
        if letters.replace(letter).is_some_and(|old| old != letter) {
            return None;
        }
        let n = if letter {
            u32::from(part.as_bytes()[0] - b'a') + 1
        } else {
            decimal(&part)?
        };
        order.push((n, i));
        codes_match &= files[i].code == *code && explicit_code(&name[..start], code);
    }
    order.sort_unstable();
    if order.windows(2).any(|w| w[0].0 == w[1].0) {
        return None;
    }
    let letters = letters?;
    let first = if bare.is_some() { 2 } else { 1 };
    let consecutive = order
        .iter()
        .enumerate()
        .all(|(pos, (n, _))| *n as usize == pos + first);
    if let Some(i) = bare {
        if letters || !consecutive {
            return None;
        }
        let seconds = files[i].seconds;
        let mut lo = f64::INFINITY;
        let mut hi: f64 = 0.0;
        for &(_, ix) in &order {
            let d = files[ix].seconds;
            if d <= 0.0 {
                return None;
            }
            lo = lo.min(d);
            hi = hi.max(d);
        }
        if !(lo / 1.5..=hi * 1.5).contains(&seconds) {
            return None;
        }
        order.insert(0, (1, i));
    } else if !consecutive && (letters || !codes_match) {
        return None;
    }
    Some(order.into_iter().map(|(_, i)| i).collect())
}

pub fn ordered(files: &[File], group: &[usize]) -> Vec<usize> {
    if group.len() < 2 {
        return vec![];
    }
    let names: Vec<_> = group.iter().map(|&i| files[i].name.as_str()).collect();
    by_markers(files, group, &names)
        .or_else(|| {
            let stripped = strip_tail(&names);
            if stripped.is_empty() {
                return None;
            }
            let shortened: Vec<_> = stripped.iter().map(String::as_str).collect();
            by_markers(files, group, &shortened)
        })
        .or_else(|| collection(files, group))
        .unwrap_or_default()
}

pub fn marked(files: &[File], group: &[usize]) -> Vec<usize> {
    let names: Vec<_> = group.iter().map(|&i| files[i].name.as_str()).collect();
    let short = strip_tail(&names);
    group
        .iter()
        .enumerate()
        .filter_map(|(pos, &i)| {
            (!marker(names[pos]).is_empty()
                || short.get(pos).is_some_and(|n| !marker(n).is_empty()))
            .then_some(i)
        })
        .collect()
}
