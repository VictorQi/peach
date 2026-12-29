//! Discovery uses the existing catalog and the user's current preference evidence.
//! Keep enumeration separate from display text and never send media paths to the ranker.

use std::cmp::Ordering;

pub fn library(region: &str, eligible: &str) -> String {
    format!("SELECT a.id,a.location,a.name,coalesce(nullif(a.catalog_title,''),nullif(a.original_title,''),a.name) AS title,
        a.creator,a.studio,a.code,a.release_date,a.duration,a.snapshot_path,a.play_count,a.max_reached,a.region,
        {region} AS effective_region FROM asset a WHERE {eligible}
        AND a.medium='video' AND a.disposal IS NULL AND coalesce(a.feedback,'') NOT IN ('dislike','seen')
        AND coalesce(a.play_count,0)<=1 AND (coalesce(a.duration,0)<=0 OR coalesce(a.max_reached,0)<a.duration*0.5)
        ORDER BY a.id")
}

pub fn entities(count: usize, visible: &str) -> String {
    let marks = std::iter::repeat_n("?", count)
        .collect::<Vec<_>>()
        .join(",");
    format!("SELECT ae.asset_id,e.id,e.kind,e.canonical_name FROM asset_entity ae JOIN entity e ON e.id=ae.entity_id
        WHERE ae.asset_id IN ({marks}) AND e.kind IN ('performer','creator','tag','studio','series')
        AND (e.kind<>'tag' OR {visible}) ORDER BY e.canonical_name")
}

pub struct Dimension {
    pub kind: String,
    pub weight: f64,
    pub scores: Vec<f64>,
}

fn mean(values: &[f64]) -> f64 {
    crate::related::accurate_sum(values.iter().copied()) / values.len() as f64
}

/// Each active dimension participates in the denominator even when it has no hits.
/// Creator and performer describe one identity, while tags average over all labels.
pub fn score(dimensions: &[Dimension]) -> f64 {
    let mut people = 0.0_f64;
    let mut person_weight = 0.0_f64;
    let (mut total, mut weight) = (0.0, 0.0);
    for item in dimensions {
        let best = || item.scores.iter().copied().fold(0.0_f64, f64::max);
        match item.kind.as_str() {
            "performer" | "creator" => {
                person_weight = person_weight.max(item.weight);
                people = people.max(item.weight * best());
            }
            _ => {
                weight += item.weight;
                if !item.scores.is_empty() {
                    let strength = if item.kind == "tag" {
                        mean(&item.scores)
                    } else {
                        best()
                    };
                    total += item.weight * strength;
                }
            }
        }
    }
    let denominator = weight + person_weight;
    if denominator == 0.0 {
        0.0
    } else {
        (total + people) / denominator
    }
}

pub fn candidates(rows: &[(i64, f64)]) -> Vec<usize> {
    const LIMIT: usize = 4000;
    let mut indices: Vec<_> = (0..rows.len()).collect();
    let compare = |&a: &usize, &b: &usize| -> Ordering {
        rows[b]
            .1
            .total_cmp(&rows[a].1)
            .then_with(|| rows[a].0.cmp(&rows[b].0))
            .then_with(|| a.cmp(&b))
    };
    if indices.len() > LIMIT {
        indices.select_nth_unstable_by(LIMIT, compare);
        indices.truncate(LIMIT);
    }
    indices.sort_unstable_by(compare);
    indices
}

/// A refresh starts with the exact displayed list. An explicit cursor walks the
/// bounded pool by stable row ID and never changes an already running batch.
pub fn cohort(
    mut bounded: Vec<(i64, String)>,
    picked: Vec<String>,
    cursor: usize,
    limit: usize,
) -> Vec<String> {
    if cursor == 0 && !picked.is_empty() {
        return picked;
    }
    bounded.sort_by_key(|(id, _)| *id);
    bounded
        .into_iter()
        .skip(cursor)
        .take(limit)
        .map(|(_, code)| code)
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn candidate_bound_is_stable_at_equal_scores_and_keeps_late_high_scores() {
        let mut rows: Vec<_> = (1..=4200).rev().map(|id| (id, 0.5)).collect();
        rows[0].1 = 0.8;
        let chosen = candidates(&rows);
        assert_eq!(chosen.len(), 4000);
        assert_eq!(rows[chosen[0]].0, 4200);
        assert_eq!(rows[chosen[1]].0, 1);
        assert_eq!(rows[chosen[3999]].0, 3999);
    }

    #[test]
    fn the_people_dimension_is_shared_and_unmatched_dimensions_have_weight() {
        let dim = |kind: &str, weight, scores| Dimension {
            kind: kind.into(),
            weight,
            scores,
        };
        let fields = [
            dim("performer", 0.4, vec![0.6]),
            dim("creator", 0.4, vec![0.9]),
            dim("tag", 0.34, vec![0.3, 0.0, 0.6]),
            dim("studio", 0.12, vec![]),
        ];
        assert!((score(&fields) - (0.36 + 0.34 * 0.3) / 0.86).abs() < 1e-12);
        assert_eq!(score(&[]), 0.);
    }

    #[test]
    fn refresh_and_cursor_take_different_cohorts() {
        let rows = vec![(4, "d".into()), (2, "b".into()), (1, "a".into())];
        assert_eq!(
            cohort(rows.clone(), vec!["d".into(), "b".into()], 0, 2),
            ["d", "b"]
        );
        assert_eq!(cohort(rows.clone(), vec!["d".into()], 1, 1), ["b"]);
        assert!(cohort(rows, vec![], 3, 3).is_empty());
    }
}
