//! Deterministic, diversity-aware suggestions for a single source asset.
use sha2::{Digest, Sha256};
use std::collections::{BTreeSet, HashMap};

pub type Set = BTreeSet<i64>;

pub struct Features {
    pub id: i64,
    pub entities: [Set; 5],
    pub year: Option<i64>,
    pub duration: Option<f64>,
}

const TAG: usize = 4;
const SIMILARITIES: [f64; 4] = [0.45, 0.18, 0.24, 0.12];

fn weight_sum<'a>(ids: impl Iterator<Item = &'a i64>, weights: &HashMap<i64, f64>) -> f64 {
    let mut total = 0.0f64;
    let mut correction = 0.0f64;
    for id in ids {
        let x = weights[id];
        let sum = total + x;
        correction += if total.abs() >= x.abs() {
            (total - sum) + x
        } else {
            (x - sum) + total
        };
        total = sum;
    }
    total + correction
}

fn closeness(a: &Features, b: &Features, weights: &HashMap<i64, f64>) -> f64 {
    let (left, right) = (&a.entities[TAG], &b.entities[TAG]);
    let mut value = 0.0;
    if !left.is_disjoint(right) {
        let union = weight_sum(left.union(right), weights);
        let shared = weight_sum(left.intersection(right), weights);
        value = 0.55 * (shared / union);
    }
    for i in [0, 2, 1, 3] {
        if !a.entities[i].is_disjoint(&b.entities[i]) {
            value += SIMILARITIES[i];
        }
    }
    if let (Some(x), Some(y)) = (a.year, b.year)
        && x != 0
        && y != 0
    {
        value += (0.04 - 0.01 * x.abs_diff(y) as f64).max(0.0);
    }
    if let (Some(x), Some(y)) = (a.duration, b.duration)
        && x != 0.0
        && y != 0.0
    {
        value += 0.05 * (x.min(y) / x.max(y));
    }
    value
}

struct Entry {
    index: usize,
    score: f64,
    redundant: f64,
    key: [u8; 32],
}
impl Entry {
    fn rank(&self, diversity: f64) -> f64 {
        self.score - diversity * self.redundant
    }
}
pub struct Pick {
    pub index: usize,
    pub score: f64,
    pub rank: f64,
    pub reasons: Vec<usize>,
    pub shared: Vec<i64>,
}

pub fn rank(
    source: &Features,
    rows: &[Features],
    limit: usize,
    seed: &str,
    diversity: f64,
) -> Vec<Pick> {
    let mut counts = HashMap::new();
    let mut total = 0usize;
    for row in std::iter::once(source).chain(rows.iter().filter(|r| r.id != source.id)) {
        total += 1;
        for &id in &row.entities[TAG] {
            *counts.entry(id).or_insert(0usize) += 1;
        }
    }
    let weights = counts
        .into_iter()
        .map(|(k, n)| (k, ((total + 1) as f64 / (n + 1) as f64).ln() + 1.0))
        .collect();
    let mut pool = Vec::new();
    for (index, row) in rows.iter().enumerate() {
        if row.id == source.id
            || row
                .entities
                .iter()
                .zip(&source.entities)
                .all(|(a, b)| a.is_disjoint(b))
        {
            continue;
        }
        let score = closeness(source, row, &weights);
        if score <= 0.0 {
            continue;
        }
        let key = Sha256::digest(format!("{seed}:{}", row.id)).into();
        pool.push(Entry {
            index,
            score,
            redundant: 0.0,
            key,
        });
    }
    let mut picked = Vec::new();
    while !pool.is_empty() && picked.len() < limit {
        let best = pool
            .iter()
            .enumerate()
            .min_by(|(_, a), (_, b)| {
                b.rank(diversity)
                    .total_cmp(&a.rank(diversity))
                    .then_with(|| a.key.cmp(&b.key))
            })
            .unwrap()
            .0;
        let next = pool.remove(best);
        let row = &rows[next.index];
        let reasons = [0, 2, 1, 4, 3]
            .into_iter()
            .filter(|&i| !source.entities[i].is_disjoint(&row.entities[i]))
            .take(2)
            .collect();
        let mut shared: Vec<_> = source.entities[TAG]
            .intersection(&row.entities[TAG])
            .copied()
            .collect();
        shared.sort_by(|a, b| weights[b].total_cmp(&weights[a]).then(a.cmp(b)));
        picked.push(Pick {
            index: next.index,
            score: next.score,
            rank: next.rank(diversity),
            reasons,
            shared,
        });
        if picked.len() < limit {
            for entry in &mut pool {
                entry.redundant = entry
                    .redundant
                    .max(closeness(&rows[entry.index], row, &weights));
            }
        }
    }
    picked
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn bounded_unique_picks_with_reasons_exclude_source_and_unrelated_rows() {
        let rows: Vec<_> = (0..4000)
            .map(|id| Features {
                id,
                entities: std::array::from_fn(|i| Set::from([id % (i as i64 + 3)])),
                year: None,
                duration: Some(60.0),
            })
            .collect();
        let picks = rank(&rows[0], &rows, 60, "case", 0.22);
        assert_eq!(picks.len(), 60);
        assert_eq!(
            picks.iter().map(|p| p.index).collect::<BTreeSet<_>>().len(),
            60
        );
        for p in picks {
            assert!(p.index > 0 && !p.reasons.is_empty() && p.rank <= p.score);
        }
    }
}
