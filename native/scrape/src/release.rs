//! Local filenames and provider-specific product identifiers.

use std::collections::HashSet;

fn serial(value: &str) -> &str {
    let digits = value.trim_start_matches('0');
    if digits.is_empty() { "0" } else { digits }
}

fn parts(value: &str) -> Option<(&str, &str, &str)> {
    let (label, number) = value.split_once('-')?;
    let (prefix, letters) = if label.as_bytes().first()?.is_ascii_digit() {
        label.split_at_checked(3)?
    } else {
        ("", label)
    };
    (prefix.bytes().all(|b| b.is_ascii_digit())
        && (2..=8).contains(&letters.len())
        && letters.bytes().all(|b| b.is_ascii_alphabetic())
        && (2..=5).contains(&number.len())
        && number.bytes().all(|b| b.is_ascii_digit()))
    .then_some((prefix, letters, number))
}

// The host removes known transport markers and retains custom filename rules.
// Handle only a complete standard identifier here. Never mine paths or prose.
pub fn filename(stem: &str) -> Option<String> {
    parts(stem)?;
    Some(stem.to_ascii_uppercase())
}

pub fn product(canonical: &str, original: &str) -> String {
    if let (Some((prefix, series, n)), Some((other, label, raw))) =
        (parts(canonical), parts(original))
        && !prefix.is_empty()
        && prefix == other
        && series.eq_ignore_ascii_case(label)
        && serial(n) == serial(raw)
    {
        return original.to_ascii_uppercase();
    }
    canonical.to_owned()
}

pub fn fc2(code: &str) -> Option<&str> {
    let (head, rest) = code.split_at_checked(3)?;
    if !head.eq_ignore_ascii_case("fc2") {
        return None;
    }
    let mut digits = rest.strip_prefix(['-', '_', '.', ' ']).unwrap_or(rest);
    if let Some((ppv, tail)) = digits.split_at_checked(3)
        && ppv.eq_ignore_ascii_case("ppv")
    {
        digits = tail.strip_prefix(['-', '_', '.', ' ']).unwrap_or(tail);
    }
    (digits.len() >= 5 && digits.bytes().all(|b| b.is_ascii_digit())).then_some(digits)
}

pub struct Avbase<'a> {
    code: &'a str,
    alias: &'a str,
    split: Option<String>,
    accepts_short_product: bool,
}

#[derive(Debug, PartialEq, Eq)]
pub enum Selection {
    Found(usize, Vec<usize>),
    Absent,
    Mismatch,
    Ambiguous,
}

impl<'a> Avbase<'a> {
    pub fn new(code: &'a str, equivalent: bool) -> Option<Self> {
        let (prefix, series, number) = parts(code)?;
        if prefix.is_empty() {
            return None;
        }
        let split =
            (number.len() == 5).then(|| format!("{series}-{}-{}", &number[..3], &number[3..]));
        Some(Self {
            code,
            alias: &code[prefix.len()..],
            split,
            accepts_short_product: equivalent
                || matches!((prefix, series), ("200", "GANA") | ("300", "MIUM")),
        })
    }

    pub fn alias(&self) -> &str {
        self.alias
    }

    fn work(&self, key: &str) -> bool {
        key.eq_ignore_ascii_case(self.code)
            || key.eq_ignore_ascii_case(self.alias)
            || self
                .split
                .as_ref()
                .is_some_and(|v| key.eq_ignore_ascii_case(v))
    }

    fn product(&self, key: &str) -> bool {
        key.eq_ignore_ascii_case(self.code)
            || self.accepts_short_product && key.eq_ignore_ascii_case(self.alias)
    }

    pub fn select(&self, works: &[(String, Vec<String>)]) -> Selection {
        let mut matches = works
            .iter()
            .enumerate()
            .filter(|(_, (id, _))| self.work(id));
        let Some((index, (_, products))) = matches.next() else {
            return Selection::Absent;
        };
        if matches.next().is_some() {
            return Selection::Ambiguous;
        }
        let picked: Vec<usize> = products
            .iter()
            .enumerate()
            .filter_map(|(i, id)| self.product(id).then_some(i))
            .collect();
        if picked.is_empty() {
            Selection::Mismatch
        } else {
            Selection::Found(index, picked)
        }
    }
}

/// Validate a detail page independently of its DVD number. Nonstandard labels
/// (for example T28) retain the catalogue's label-specific comparison.
pub fn content(code: &str, cid: &str) -> Option<bool> {
    if cid.is_empty()
        || cid.len() > 80
        || !cid.bytes().all(|c| c.is_ascii_alphanumeric() || c == b'_')
    {
        return Some(false);
    }
    let key = Dmm::new(code)?;
    let cid = cid.to_ascii_lowercase();
    let bonus = cid
        .strip_suffix('v')
        .and_then(|s| s.as_bytes().last())
        .is_some_and(u8::is_ascii_digit);
    Some(
        key.matches(&cid)
            .is_some_and(|suffixed| !suffixed || !key.suffix.is_empty() || bonus),
    )
}

pub struct Dmm<'a> {
    pub prefix: &'a str,
    pub label: &'a str,
    pub number: &'a str,
    pub suffix: &'a str,
}

impl<'a> Dmm<'a> {
    pub fn new(code: &'a str) -> Option<Self> {
        if !code.is_ascii() || code.len() > 19 {
            return None;
        }
        let letters = code.trim_start_matches(|c: char| c.is_ascii_digit());
        let prefix = &code[..code.len() - letters.len()];
        let tail = letters.trim_start_matches(|c: char| c.is_ascii_alphabetic());
        let label = &letters[..letters.len() - tail.len()];
        let digits = tail.strip_prefix('-').unwrap_or(tail);
        let suffix = digits.trim_start_matches(|c: char| c.is_ascii_digit());
        let number = &digits[..digits.len() - suffix.len()];
        (matches!(prefix.len(), 0 | 3)
            && (2..=8).contains(&label.len())
            && (1..=5).contains(&number.len())
            && suffix.len() <= 2
            && suffix.bytes().all(|b| b.is_ascii_alphabetic()))
        .then_some(Self {
            prefix,
            label,
            number,
            suffix,
        })
    }

    pub fn guess(&self) -> String {
        let width = if self.label.eq_ignore_ascii_case("MCDV") && self.number.len() < 3 {
            self.number.len()
        } else {
            5
        };
        format!(
            "{}{}{:0>width$}{}",
            self.prefix,
            self.label.to_ascii_lowercase(),
            self.number,
            self.suffix.to_ascii_lowercase()
        )
    }

    fn matches(&self, cid: &str) -> Option<bool> {
        if !cid.is_ascii() || cid.len() > 128 {
            return None;
        }
        let tagged = cid.starts_with("h_");
        let raw = cid.strip_prefix("h_").unwrap_or(cid);
        let rest = raw.trim_start_matches(|c: char| c.is_ascii_digit());
        let issuer = &raw[..raw.len() - rest.len()];
        if (tagged && issuer.is_empty())
            || (!self.prefix.is_empty() && (tagged || issuer != self.prefix))
        {
            return None;
        }
        let (label, tail) = rest.split_at_checked(self.label.len())?;
        let suffix = tail.trim_start_matches(|c: char| c.is_ascii_digit());
        let number = &tail[..tail.len() - suffix.len()];
        (label.eq_ignore_ascii_case(self.label)
            && !number.is_empty()
            && serial(number) == serial(self.number)
            && (!self.label.eq_ignore_ascii_case("MCDV")
                || number.len() == self.number.len()
                || number.len().min(self.number.len()) >= 3)
            && suffix.bytes().all(|b| b.is_ascii_alphabetic())
            && (self.suffix.is_empty() || suffix.eq_ignore_ascii_case(self.suffix)))
        .then_some(!suffix.is_empty())
    }

    pub fn candidates(&self, cids: &[String]) -> Vec<usize> {
        let mut seen = HashSet::new();
        let mut direct = vec![];
        let mut alternate = vec![];
        for (index, cid) in cids.iter().enumerate() {
            if cid.len() > 128 {
                continue;
            }
            let key = cid.to_ascii_lowercase();
            if let Some(suffixed) = self.matches(&key)
                && seen.insert(key)
            {
                if suffixed {
                    alternate.push(index);
                } else {
                    direct.push(index);
                }
            }
        }
        direct.extend(alternate);
        direct
    }
}

#[cfg(test)]
mod tests;
