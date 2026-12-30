//! Torznab query shape, source identity and deterministic result order.
use std::cmp::Reverse;
use std::collections::{BTreeMap, BTreeSet};

/// Only a source's short local identifier and edit flags enter this plan.
pub type Field = (String, usize, bool, bool, bool);

pub fn retained(rows: &[Field]) -> Result<Vec<bool>, &'static str> {
    if rows.len() > 4 {
        return Err("limit");
    }
    let mut seen = BTreeSet::new();
    let mut saved = Vec::with_capacity(rows.len());
    for (id, length, same, clear, filled) in rows {
        if !(1..=48).contains(&id.len())
            || !id
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
            || !seen.insert(id)
        {
            return Err("key");
        }
        if *length > 80 {
            return Err("name");
        }
        saved.push(*same && !*clear && !*filled);
    }
    Ok(saved)
}

/// The catalogue key remains whole. FC2 uses a separate digit-only search term.
pub fn term(code: &str) -> &str {
    code.strip_prefix("FC2-PPV-")
        .filter(|number| number.len() >= 5 && number.bytes().all(|b| b.is_ascii_digit()))
        .unwrap_or(code)
}

pub type Hit = (String, String, i64, i128, i64, bool);
pub type Combined = (usize, i128, Vec<String>);

struct Group {
    first: usize,
    seeders: i128,
    origins: BTreeSet<String>,
}

/// Keep the first matching description and best availability. The web layer may
/// still select a preferred edition before applying its result limit.
pub fn combine(rows: &[Hit]) -> Vec<Combined> {
    let mut groups = BTreeMap::new();
    for (index, (key, source, _, seeders, _, _)) in rows.iter().enumerate() {
        let entry = groups.entry(key).or_insert_with(|| Group {
            first: index,
            seeders: *seeders,
            origins: BTreeSet::new(),
        });
        entry.seeders = entry.seeders.max(*seeders);
        entry.origins.insert(source.to_owned());
    }
    let mut results: Vec<_> = groups.into_values().collect();
    results.sort_by_key(|group| {
        let (key, _, resolution, _, size, preferred) = &rows[group.first];
        (
            !*preferred,
            Reverse(*resolution),
            Reverse(group.seeders),
            *size,
            key,
        )
    });
    results
        .into_iter()
        .map(|g| (g.first, g.seeders, g.origins.into_iter().collect()))
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn codes_at_the_request_boundary_keep_the_label_suffix_and_date_separator() {
        assert_eq!(term("FC2-PPV-1234567"), "1234567");
        for s in [
            "SSIS-950C",
            "MCDV-024",
            "MCDV-24",
            "092415_001",
            "092415-001",
            "865TEST-3201",
            "ABP-123A",
        ] {
            assert_eq!(term(s), s);
        }
    }
    #[test]
    fn retention_requires_the_same_endpoint_and_a_blank_edit() {
        for n in 0..8 {
            let flags = ("index-1".into(), 80, n & 1 == 1, n & 2 == 2, n & 4 == 4);
            assert_eq!(
                retained(std::slice::from_ref(&flags)).unwrap(),
                vec![n == 1]
            );
            assert_eq!(retained(&[flags.clone(), flags]), Err("key"));
        }
        assert_eq!(
            retained(&[("test".into(), 81, true, false, false)]),
            Err("name")
        );
    }
    #[test]
    fn combine_collects_each_origin_once_and_keeps_all_candidates_until_final_selection() {
        let rows = vec![
            ("a".into(), "Second".into(), 1080, 10, 400, false),
            ("b".into(), "Second".into(), 2160, 1, 500, false),
            ("a".into(), "First".into(), 720, 20, 450, false),
            ("d".into(), "First".into(), 1080, 19, 350, false),
            ("c".into(), "First".into(), 720, 2, 444, true),
            ("a".into(), "First".into(), 720, 5, 450, false),
        ];
        let picked = combine(&rows);
        assert_eq!(
            picked.iter().map(|v| v.0).collect::<Vec<_>>(),
            vec![4, 1, 0, 3]
        );
        assert_eq!(picked[2], (0, 20, vec!["First".into(), "Second".into()]));
    }
}
