//! Read-only dashboard for the original ledger. No raw URLs, titles or paths are needed.
use std::collections::{BTreeMap, HashMap, HashSet};

pub const WATCHES: &str = "SELECT a.id,a.creator,a.studio,coalesce(a.play_count,0),coalesce(a.play_seconds,0),
    coalesce(a.o_count,0),coalesce(a.rating,0),coalesce(a.feedback,''),a.last_played,coalesce(p.liked,0)
    FROM asset a LEFT JOIN asset_preference p ON p.asset_id=a.id AND p.profile_id='local-default'
    WHERE coalesce(a.play_count,0)>0 OR coalesce(a.play_seconds,0)>0
    OR coalesce(a.o_count,0)>0 OR coalesce(a.rating,0)>0
    OR a.feedback IN ('seen','dislike') OR coalesce(p.liked,0)>0";

pub fn links(n: usize) -> String {
    let marks = std::iter::repeat_n("?", n).collect::<Vec<_>>().join(",");
    format!("SELECT ae.asset_id,e.id,e.kind,e.canonical_name,coalesce(nullif(e.normalized_name,''),e.canonical_name)
        FROM asset_entity ae JOIN entity e ON e.id=ae.entity_id WHERE ae.asset_id IN ({marks})")
}

#[derive(Default)]
pub struct Watch {
    pub seconds: f64,
    pub plays: i64,
    pub repeats: i64,
    pub rating: i64,
    pub liked: bool,
    pub feedback: String,
}
impl Watch {
    pub fn score(&self, exclude_disliked: bool) -> f64 {
        if exclude_disliked && self.feedback == "dislike" {
            return 0.0;
        }
        let seconds = self.seconds.max(0.0);
        let mut score = f64::from(self.plays > 0 || seconds > 0.0) + (1.0 + seconds / 60.0).log2();
        score += self.plays.clamp(0, 12) as f64 * 0.75
            + self.repeats.clamp(0, 8) as f64 * 1.5
            + self.rating.max(0) as f64 / 20.0;
        score += f64::from(self.liked) * 3.0;
        score + f64::from(self.feedback == "seen") * 0.5
    }
}

#[derive(Default)]
struct Asset {
    score: f64,
    kinds: HashSet<String>,
    performers: HashSet<i64>,
}
#[derive(Default)]
struct Label {
    name: String,
    id: Option<i64>,
    visits: usize,
    score: f64,
    candidates: Vec<i64>,
    watched: HashSet<i64>,
}
pub struct Rank {
    pub name: String,
    pub score: f64,
    pub visits: usize,
    pub peach_score: f64,
    pub plays: usize,
    pub id: Option<i64>,
    pub asset: Option<i64>,
}

#[derive(Default)]
pub struct Dashboard {
    pub exclude_disliked: bool,
    pub seconds: f64,
    pub liked: usize,
    pub disliked: usize,
    assets: HashMap<i64, Asset>,
    labels: HashMap<String, HashMap<String, Label>>,
}
fn hundredths(n: f64) -> f64 {
    // Decimal ties follow the original round(value, 2), including binary fractions.
    format!("{n:.2}").parse().expect("decimal f64")
}

impl Dashboard {
    pub fn add_asset(&mut self, id: i64, watch: Watch) {
        self.seconds += watch.seconds.max(0.0);
        self.liked += usize::from(watch.liked);
        self.disliked += usize::from(watch.feedback == "dislike");
        self.assets.insert(
            id,
            Asset {
                score: watch.score(self.exclude_disliked),
                ..Asset::default()
            },
        );
    }
    pub fn coverage(&self) -> (usize, usize, usize) {
        let count = |kind: &str, other: &str| {
            self.assets
                .values()
                .filter(|a| a.kinds.contains(kind) || a.kinds.contains(other))
                .count()
        };
        (
            self.assets.len(),
            count("tag", "tag"),
            count("creator", "performer"),
        )
    }
    pub fn link(&mut self, aid: i64, eid: i64, kind: &str, normalized: &str, name: &str) {
        if let Some(asset) = self.assets.get_mut(&aid) {
            asset.kinds.insert(kind.to_owned());
            if kind == "performer" {
                asset.performers.insert(eid);
            }
            self.local(aid, Some(eid), kind, normalized, name);
        }
    }
    pub fn fallback(&mut self, aid: i64, kind: &str, normalized: &str, name: &str) {
        if !name.is_empty()
            && self
                .assets
                .get(&aid)
                .is_some_and(|a| !a.kinds.contains(kind))
        {
            self.local(aid, None, kind, normalized, name);
        }
    }
    fn label(&mut self, kind: &str, key: &str) -> &mut Label {
        self.labels
            .entry(kind.to_owned())
            .or_default()
            .entry(key.to_owned())
            .or_default()
    }
    fn local(&mut self, aid: i64, eid: Option<i64>, kind: &str, normalized: &str, name: &str) {
        let score = self.assets[&aid].score;
        let label = self.label(kind, normalized);
        label.name = name.to_owned();
        label.id = eid.or(label.id);
        label.candidates.push(aid);
        if score > 0.0 {
            label.score += score;
            label.watched.insert(aid);
        }
    }
    pub fn web(&mut self, kind: &str, key: &str, name: &str, n: usize) {
        let label = self.label(kind, key);
        if label.name.is_empty() {
            label.name = name.to_owned();
        }
        label.visits += n;
    }
    pub fn finish(self) -> BTreeMap<String, Vec<Rank>> {
        let mut result = BTreeMap::new();
        for (kind, labels) in self.labels {
            let mut rows = Vec::new();
            for (_, label) in labels {
                if label.score == 0.0 && label.visits == 0 {
                    continue;
                }
                let asset = label
                    .candidates
                    .into_iter()
                    .find(|id| kind != "performer" || self.assets[id].performers.len() == 1);
                rows.push(Rank {
                    name: label.name,
                    score: hundredths(label.score + 2.0 * (1.0 + label.visits as f64).log2()),
                    visits: label.visits,
                    peach_score: hundredths(label.score),
                    plays: label.watched.len(),
                    id: label.id,
                    asset,
                });
            }
            rows.sort_by(|a, b| {
                b.score
                    .total_cmp(&a.score)
                    .then(b.visits.cmp(&a.visits))
                    .then(a.name.cmp(&b.name))
                    .then(a.id.cmp(&b.id))
            });
            rows.truncate(1000);
            result.insert(kind, rows);
        }
        result
    }
}

#[derive(Default)]
pub struct Window {
    pub count: usize,
    pub start: Option<String>,
    pub end: Option<String>,
}
impl Window {
    pub fn visit(&mut self, stamp: &str, cut: Option<&str>) {
        if cut.is_some_and(|first| stamp < first) {
            return;
        }
        self.count += 1;
        if self.start.as_deref().is_none_or(|s| stamp < s) {
            self.start = Some(stamp.to_owned());
        }
        if self.end.as_deref().is_none_or(|s| stamp > s) {
            self.end = Some(stamp.to_owned());
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ignores_explicit_dislikes_only_for_discovery_and_caps_replays() {
        let mut watch = Watch {
            seconds: 180.0,
            plays: 21,
            repeats: 9,
            rating: 80,
            liked: true,
            feedback: "dislike".into(),
        };
        assert_eq!(watch.score(false), 1.0 + 2.0 + 9.0 + 12.0 + 4.0 + 3.0);
        assert_eq!(watch.score(true), 0.0);
        watch.feedback = "seen".into();
        assert_eq!(watch.score(true), 31.5);
        assert_eq!(Watch::default().score(false), 0.0);
    }

    #[test]
    fn merged_labels_count_each_asset_once_and_use_solo_pictures() {
        let mut view = Dashboard::default();
        for id in [13, 15] {
            view.add_asset(
                id,
                Watch {
                    plays: 1,
                    ..Watch::default()
                },
            );
        }
        view.link(13, 2, "performer", "candidate", "Candidate");
        view.link(13, 3, "performer", "other", "Other");
        view.link(15, 2, "performer", "candidate", "Candidate");
        view.web("performer", "candidate", "Candidate", 3);
        view.web("performer", "candidate", "CANDIDATE", 4);
        let mut ranks = view.finish();
        let list = ranks.remove("performer").unwrap();
        assert_eq!(list.len(), 2);
        assert_eq!(
            (list[0].asset, list[0].plays, list[0].visits),
            (Some(15), 2, 7)
        );
        assert_eq!(list[0].score, 9.5);
        assert!(list[1].asset.is_none());
    }

    #[test]
    fn generated_windows_never_include_older_rows_or_future_placeholders() {
        for first in -8_i32..32 {
            let mut range = Window::default();
            let cut = format!("{:04}", 2000 + first);
            for n in 0..30 {
                let stamp = format!("{:04}", 2000 + (n * 7) % 30);
                range.visit(&stamp, Some(&cut));
            }
            assert_eq!(range.count, 30 - first.clamp(0, 30) as usize);
            assert_eq!(
                range.start,
                (first < 30).then(|| format!("{:04}", 2000 + first.max(0)))
            );
            assert_eq!(range.end, (first < 30).then(|| "2029".to_owned()));
        }
    }
}
