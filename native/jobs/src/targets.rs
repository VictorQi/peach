//! Normalise a download client's destination without consulting the host filesystem.
use std::collections::HashSet;

pub fn directory(raw: &str, local: bool) -> Option<String> {
    if raw.chars().any(char::is_control) {
        return None;
    }
    let text = raw.trim().replace('\\', "/");
    let plain = text.strip_prefix('/').unwrap_or(&text);
    let drive = local
        && plain.as_bytes().get(1) == Some(&b':')
        && plain.as_bytes()[0].is_ascii_alphabetic();
    let (head, rest) = if drive {
        if !plain[2..].starts_with('/') {
            return None;
        }
        (plain[..2].to_ascii_uppercase(), &plain[2..])
    } else {
        (String::new(), text.as_str())
    };
    let mut out = head;
    let mut count = 0;
    for part in rest.split('/').filter(|s| !s.is_empty()) {
        if matches!(part, "." | "..") || part.contains(':') || (drive && part.ends_with(['.', ' ']))
        {
            return None;
        }
        count += 1;
        out.push('/');
        out.push_str(part);
    }
    (count > 0).then_some(out)
}

#[derive(Debug, PartialEq, Eq)]
pub enum WaitError {
    Number,
    Range,
}

pub fn wait(raw: &str, max: u32) -> Result<u32, WaitError> {
    let text = raw.trim();
    let digits = text.strip_prefix(['+', '-']).unwrap_or(text);
    if digits.is_empty() || !digits.bytes().all(|c| c.is_ascii_digit()) {
        return Err(WaitError::Number);
    }
    if text.starts_with('-') {
        return Err(WaitError::Range);
    }
    digits
        .trim_start_matches('0')
        .parse::<u32>()
        .ok()
        .filter(|n| (1..=max).contains(n))
        .ok_or(WaitError::Range)
}

/// Newly submitted preferences are validated strictly by the caller.
/// Old clients may have stored repeated or retired entries.
pub fn preference_positions(input: &[Option<String>], valid: &[String]) -> Vec<usize> {
    let known: HashSet<_> = valid.iter().collect();
    let mut seen = HashSet::new();
    input
        .iter()
        .enumerate()
        .filter_map(|(i, raw)| {
            let key = raw.as_ref()?;
            (known.contains(key) && seen.insert(key)).then_some(i)
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn paths_retain_the_clients_drive_and_cloud_slash_semantics() {
        for (input, local, expected) in [
            (r"b:\Movies\棚", true, "B:/Movies/棚"),
            (r"/c:\Movies\\leaf", true, "C:/Movies/leaf"),
            ("//Library/Incoming/", false, "/Library/Incoming"),
            (r"library\Incoming", false, "/library/Incoming"),
            ("/NAS//Season/春", true, "/NAS/Season/春"),
        ] {
            assert_eq!(directory(input, local).as_deref(), Some(expected));
            assert_eq!(directory(expected, local).as_deref(), Some(expected));
        }
        for raw in [
            "",
            "/",
            "C:/",
            "a/../b",
            "/a/./b",
            "b:relative",
            "/a\nb",
            "/a\rb",
            "/a\0b",
            "/dir/shade:bad",
        ] {
            assert_eq!(directory(raw, true), None);
            assert_eq!(directory(raw, false), None);
        }
        assert_eq!(directory("X:/Films/Bad.", true), None);
        assert_eq!(directory("C:/Films", false), None);
    }
    #[test]
    fn generated_directory_parts_and_wait_values_keep_their_boundaries() {
        let mut seed = 7_u32;
        for i in 0..4096 {
            seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
            let part = match seed % 8 {
                0 => "..",
                1 => ".",
                2 => "C:",
                3 => "a\nt",
                4 => r"\..\other",
                5 => "a\0",
                6 => "Movie Club",
                _ => "试验",
            };
            let path = format!("节目/{part}/A-{i:04}");
            for local in [true, false] {
                let found = directory(&path, local);
                assert_eq!(found.is_some(), seed % 8 >= 6);
                if let Some(key) = found {
                    assert_eq!(directory(&key, local), Some(key));
                }
            }
            assert_eq!(
                wait(&format!("+00{i}"), 1440).ok(),
                (1..=1440).contains(&i).then_some(i)
            );
        }
        for raw in ["1.1", "True", "1_0", "1 2", "-", "", "２"] {
            assert_eq!(wait(raw, 1440), Err(WaitError::Number));
        }
        for raw in ["-1", "0", "1441", "999999999999999999999999999999999"] {
            assert_eq!(wait(raw, 1440), Err(WaitError::Range));
        }
    }
    #[test]
    fn legacy_order_keeps_the_first_valid_occurrence() {
        let fields = [
            Some("B".to_owned()),
            None,
            Some("older".to_owned()),
            Some("A".to_owned()),
            Some("B".to_owned()),
        ];
        assert_eq!(
            preference_positions(&fields, &["A".to_owned(), "B".to_owned()]),
            [0, 3]
        );
    }
}
