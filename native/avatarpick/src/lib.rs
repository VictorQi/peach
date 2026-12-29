#![forbid(unsafe_code)]
//! Decisions for the existing picker. Image decoding, locale and the caller's transaction stay at the boundary.
use std::collections::HashSet;

pub const CAST: &str = "SELECT a.code,(SELECT count(DISTINCT o.entity_id) FROM asset_entity o
 WHERE o.asset_id=a.id AND o.role='performer')
 FROM asset a JOIN asset_entity ae ON ae.asset_id=a.id
 WHERE ae.entity_id=? AND ae.role='performer' AND coalesce(a.code,'')<>''
 AND a.disposal IS NULL AND a.medium='video'";
pub const OWNED: &str = "SELECT coalesce(a.code,'') FROM asset_entity ae
 JOIN asset a ON a.id=ae.asset_id WHERE ae.entity_id=? AND ae.asset_id=?
 AND a.disposal IS NULL AND a.medium='video'";
pub const WRITE: &str =
    "INSERT OR IGNORE INTO entity_alias(entity_id,alias,normalized_alias,source,confidence)
 SELECT ?1,json_extract(value,'$[0]'),json_extract(value,'$[1]'),?2,1.0 FROM json_each(?3)";

pub fn names(entries: Vec<(String, String, bool)>) -> Vec<String> {
    let mut seen = HashSet::new();
    entries
        .into_iter()
        .filter_map(|(name, key, allowed)| {
            (allowed && !key.is_empty() && seen.insert(key)).then_some(name)
        })
        .collect()
}

#[derive(Debug, PartialEq, Eq)]
pub enum Verdict {
    Skip,
    Have,
    Taken,
    Write,
}

pub fn plan(mut have: HashSet<String>, candidates: Vec<(String, bool, bool)>) -> Vec<Verdict> {
    candidates
        .into_iter()
        .map(|(key, rejected, other)| {
            if rejected {
                Verdict::Skip
            } else if have.contains(&key) {
                Verdict::Have
            } else if other {
                Verdict::Taken
            } else {
                have.insert(key);
                Verdict::Write
            }
        })
        .collect()
}

pub fn replace(manual: bool, incoming_manual: bool) -> bool {
    incoming_manual || !manual
}

#[derive(Debug, PartialEq, Eq)]
pub enum Model {
    Downloading,
    Failed,
    Ready,
    Missing,
}

pub fn model(active: bool, failed: bool, present: bool) -> Model {
    if active {
        Model::Downloading
    } else if failed {
        Model::Failed
    } else if present {
        Model::Ready
    } else {
        Model::Missing
    }
}

pub fn face(faces: &[(f64, f64)], margin: f64) -> Option<usize> {
    let best = faces.iter().map(|v| v.0).reduce(f64::max)?;
    let mut winner = None;
    for (i, &(score, area)) in faces.iter().enumerate() {
        if score >= best - margin && winner.is_none_or(|j: usize| area > faces[j].1) {
            winner = Some(i);
        }
    }
    winner
}

pub type Square = (u32, u32, u32, u32);
pub fn square(w: u32, h: u32, cx: f64, cy: f64, relative: f64, span: f64) -> Option<Square> {
    if w == 0 || h == 0 || ![cx, cy, relative].iter().all(|n| (0.0..=1.0).contains(n)) {
        return None;
    }
    let pixels = (relative * f64::from(w)).round_ties_even();
    if pixels <= 0.0 {
        return None;
    }
    let side = ((pixels * span).round_ties_even() as u32).clamp(1, w.min(h));
    let start = |center: f64, size: u32| {
        let v = (center * f64::from(size) - f64::from(side) / 2.0).round_ties_even();
        (v as u32).min(size - side)
    };
    let x = start(cx, w);
    let y = start(cy, h);
    Some((x, y, x + side, y + side))
}

pub type Item = (Vec<String>, String, String, String, bool, Vec<String>);
pub type Choice = (usize, bool, Vec<String>, String);

struct Group {
    keys: HashSet<String>,
    winner: usize,
    current: bool,
    bases: Vec<String>,
    detail: String,
}

fn rank(source: &str) -> u8 {
    match source {
        "asset" => 0,
        "gfriends" => 1,
        "social" => 2,
        _ => 3,
    }
}

fn distinct(values: impl Iterator<Item = String>) -> Vec<String> {
    let mut seen = HashSet::new();
    values.filter(|s| seen.insert(s.clone())).collect()
}

// A new crop may connect two previously distinct entries. Merge all matches in display order.
pub fn groups(items: Vec<Item>) -> Vec<Choice> {
    let mut groups: Vec<Group> = Vec::new();
    let mut labels = Vec::new();
    for (winner, (keys, source, label, detail, current, bases)) in items.into_iter().enumerate() {
        labels.push((rank(&source), label));
        let next = Group {
            keys: keys.into_iter().collect(),
            winner,
            current,
            bases,
            detail,
        };
        let hits: Vec<_> = groups
            .iter()
            .enumerate()
            .filter_map(|(i, g)| (!next.keys.is_disjoint(&g.keys)).then_some(i))
            .collect();
        let Some(&at) = hits.first() else {
            groups.push(next);
            continue;
        };
        let mut joined: Vec<_> = hits.into_iter().rev().map(|i| groups.remove(i)).collect();
        joined.reverse();
        joined.push(next);
        let winner = joined
            .iter()
            .map(|g| g.winner)
            .min_by_key(|&i| labels[i].0)
            .unwrap();
        let current = joined.iter().any(|g| g.current);
        let detail = distinct(
            joined
                .iter()
                .flat_map(|g| [&g.detail, &labels[g.winner].1])
                .filter(|s| !s.is_empty() && **s != labels[winner].1)
                .cloned(),
        )
        .join(" · ");
        let bases = distinct(joined.iter_mut().flat_map(|g| g.bases.drain(..)));
        let keys = joined.into_iter().flat_map(|g| g.keys).collect();
        groups.insert(
            at,
            Group {
                winner,
                current,
                bases,
                detail,
                keys,
            },
        );
    }
    groups.sort_by_key(|g| !g.current);
    groups
        .into_iter()
        .map(|g| (g.winner, g.current, g.bases, g.detail))
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bridge_unites_two_crops_without_losing_selection() {
        let item = |keys: &[&str], src: &str, active: bool| {
            (
                keys.iter().map(|x| x.to_string()).collect(),
                src.to_owned(),
                src.to_owned(),
                String::new(),
                active,
                vec![src.to_owned()],
            )
        };
        let out = groups(vec![
            item(&["a"], "history", true),
            item(&["b"], "asset", false),
            item(&["a", "b"], "social", false),
        ]);
        assert_eq!(
            out,
            vec![(
                1,
                true,
                vec!["history".into(), "asset".into(), "social".into()],
                "history · social".into()
            )]
        );
    }
    #[test]
    fn only_accepted_aliases_reserve_the_name() {
        use Verdict::*;
        let input = [(true, false), (false, true), (false, false), (false, false)]
            .map(|(a, b)| ("k".into(), a, b));
        assert_eq!(
            plan(HashSet::new(), input.into()),
            [Skip, Taken, Write, Have]
        );
    }
    #[test]
    fn selection_and_edges() {
        assert!(!replace(true, false));
        assert!(replace(true, true));
        assert_eq!(model(true, false, true), Model::Downloading);
        assert_eq!(face(&[(0.9, 0.3), (0.9, 0.3)], 0.1), Some(0));
        assert_eq!(square(100, 80, 0.0, 1.0, 0.1, 2.4), Some((0, 56, 24, 80)));
        assert_eq!(square(100, 80, f64::NAN, 1.0, 0.1, 2.4), None);
    }
}
