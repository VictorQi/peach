//! Deterministic, diversity-aware suggestions for a source asset or a preference profile.
use sha2::{Digest, Sha256};
use std::cmp::Ordering;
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
    accurate_sum(ids.map(|id| weights[id]))
}

pub(crate) fn accurate_sum(values: impl Iterator<Item = f64>) -> f64 {
    let mut total = 0.0f64;
    let mut correction = 0.0f64;
    for x in values {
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

pub enum Field {
    Text(String),
    Number(f64),
    Missing,
}

pub struct Rating {
    pub score: f64,
    pub field: Field,
}

pub struct Preferences<'a> {
    pub ratings: &'a [Rating],
    /// None uses the diversity penalty. A field sort never penalizes nearby titles.
    pub descending: Option<bool>,
}

fn by_field(a: &Entry, b: &Entry, ratings: &[Rating], descending: bool) -> Ordering {
    let fields = match (&ratings[a.index].field, &ratings[b.index].field) {
        (Field::Missing, Field::Missing) => return a.key.cmp(&b.key),
        (Field::Missing, _) => return Ordering::Greater,
        (_, Field::Missing) => return Ordering::Less,
        (Field::Text(x), Field::Text(y)) => x.cmp(y),
        (Field::Number(x), Field::Number(y)) => x.total_cmp(y),
        (Field::Number(_), Field::Text(_)) => Ordering::Less,
        (Field::Text(_), Field::Number(_)) => Ordering::Greater,
    };
    let order = fields.then_with(|| a.key.cmp(&b.key));
    if descending { order.reverse() } else { order }
}

pub fn rank(
    source: &Features,
    rows: &[Features],
    limit: usize,
    seed: &str,
    diversity: f64,
) -> Vec<Pick> {
    select(source, rows, limit, seed, diversity, None)
}

pub fn select(
    source: &Features,
    rows: &[Features],
    limit: usize,
    seed: &str,
    diversity: f64,
    preferences: Option<Preferences<'_>>,
) -> Vec<Pick> {
    if limit == 0
        || preferences
            .as_ref()
            .is_some_and(|p| p.ratings.len() != rows.len())
    {
        return Vec::new();
    }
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
        if row.id == source.id {
            continue;
        }
        let score = if let Some(p) = &preferences {
            // An era or length match may have no corresponding catalog entity.
            p.ratings[index].score
        } else {
            if row
                .entities
                .iter()
                .zip(&source.entities)
                .all(|(a, b)| a.is_disjoint(b))
            {
                continue;
            }
            closeness(source, row, &weights)
        };
        if !score.is_finite() || score <= 0.0 {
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
    let field_order = preferences.as_ref().and_then(|p| p.descending);
    if let (Some(descending), Some(p)) = (field_order, &preferences) {
        pool.sort_by(|a, b| by_field(a, b, p.ratings, descending));
        pool.truncate(limit);
        pool.reverse();
    }
    let mut picked = Vec::with_capacity(pool.len().min(limit));
    while !pool.is_empty() && picked.len() < limit {
        let best = if field_order.is_some() {
            pool.len() - 1
        } else {
            pool.iter()
                .enumerate()
                .min_by(|(_, a), (_, b)| {
                    b.rank(diversity)
                        .total_cmp(&a.rank(diversity))
                        .then_with(|| a.key.cmp(&b.key))
                        .then_with(|| a.index.cmp(&b.index))
                })
                .unwrap()
                .0
        };
        let next = pool.swap_remove(best);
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
        if field_order.is_none() && picked.len() < limit {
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
    fn preference_only_candidates_survive_and_related_still_requires_an_entity() {
        let sample = |id| Features {
            id,
            entities: Default::default(),
            year: None,
            duration: None,
        };
        let source = sample(0);
        let rows = [sample(1), sample(2), sample(3), sample(4)];
        let ratings = [
            Rating {
                score: 0.25,
                field: Field::Number(5.),
            },
            Rating {
                score: 0.9,
                field: Field::Missing,
            },
            Rating {
                score: 0.1,
                field: Field::Number(1.),
            },
            Rating {
                score: 0.,
                field: Field::Number(4.),
            },
        ];
        let order = |descending| {
            select(
                &source,
                &rows,
                3,
                "seed",
                0.22,
                Some(Preferences {
                    ratings: &ratings,
                    descending,
                }),
            )
            .into_iter()
            .map(|item| item.index)
            .collect::<Vec<_>>()
        };
        assert!(rank(&source, &rows, 3, "seed", 0.22).is_empty());
        assert_eq!(order(None), [1, 0, 2]);
        assert_eq!(order(Some(false)), [2, 0, 1]);
        assert_eq!(order(Some(true)), [0, 2, 1]);
    }

    #[test]
    fn equal_scores_are_deterministic_even_when_candidate_order_changes() {
        let sample = |id| Features {
            id,
            entities: Default::default(),
            year: None,
            duration: None,
        };
        let mut rows = (1..=130).map(sample).collect::<Vec<_>>();
        let ratings = (0..rows.len())
            .map(|_| Rating {
                score: 0.6,
                field: Field::Text("same".into()),
            })
            .collect::<Vec<_>>();
        let ids = |rows: &[Features], descending| {
            select(
                &sample(0),
                rows,
                28,
                "jav:external",
                0.22,
                Some(Preferences {
                    ratings: &ratings,
                    descending,
                }),
            )
            .into_iter()
            .map(|item| rows[item.index].id)
            .collect::<Vec<_>>()
        };
        for direction in [None, Some(true), Some(false)] {
            let baseline = ids(&rows, direction);
            rows.reverse();
            assert_eq!(ids(&rows, direction), baseline);
            assert_eq!(baseline.len(), 28);
        }
    }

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
