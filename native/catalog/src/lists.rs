//! Stable reading order and card selection for Peach's profile-owned playlists.
use std::collections::HashMap;

pub const CARDS: &str = "SELECT id,name,source_kind,source_seed_asset_id,current_asset_id,
    created_at,updated_at FROM playlist WHERE profile_id=? ORDER BY updated_at DESC,id DESC";
pub const MEMBERS: &str = "SELECT pi.playlist_id,pi.asset_id,a.snapshot_path,a.disposal
    FROM playlist p JOIN playlist_item pi ON p.id=pi.playlist_id JOIN asset a ON a.id=pi.asset_id
    WHERE p.profile_id=? ORDER BY pi.playlist_id,pi.position";
pub const HEADER: &str =
    "SELECT id,profile_id,name,source_kind,source_seed_asset_id,current_asset_id,
    created_at,updated_at FROM playlist WHERE id=? AND profile_id=?";
pub const ITEMS:&str="SELECT a.id,a.location,a.path,a.name,a.creator,a.studio,a.code,a.size,a.duration,
    a.width,a.height,a.ctx_orient,a.snapshot_path,a.play_count,a.leave_ratio,a.feedback,a.disposal,a.o_count,pi.position
    FROM playlist p JOIN playlist_item pi ON p.id=pi.playlist_id JOIN asset a ON a.id=pi.asset_id
    WHERE p.id=? AND p.profile_id=? ORDER BY pi.position";

/// Missing rows remain removable. A null bookmark stays null even if a cover can be shown.
pub fn selection(current: Option<i64>, live: &[i64]) -> (Option<i64>, Option<i64>) {
    let preview = current
        .filter(|id| live.contains(id))
        .or_else(|| live.first().copied());
    (current.and(preview), preview)
}

pub type Identity = (String, i64, String);

/// Count each appearance once. Ties retain the first occurrence, including the ledger's
/// deterministic ordering for multiple people in a single movie.
pub fn faces(ids: &[i64], owners: &HashMap<i64, Vec<Identity>>, max: usize) -> Vec<Identity> {
    let mut counts = HashMap::<i64, usize>::new();
    let mut people = Vec::new();
    for asset in ids {
        for person in owners.get(asset).into_iter().flatten() {
            let count = counts.entry(person.1).or_default();
            if *count == 0 {
                people.push(person);
            }
            *count += 1;
        }
    }
    people.sort_by_key(|person| std::cmp::Reverse(counts[&person.1]));
    people.into_iter().take(max).cloned().collect()
}

/// Stable order with the bookmark first. The caller checks the actual snapshot file
/// and stops after the requested number of successful lookups.
pub fn ordered(live: &[i64], current: Option<i64>) -> Vec<i64> {
    let mut ids = live.to_vec();
    if let Some(position) = ids.iter().position(|&id| Some(id) == current) {
        ids[..=position].rotate_right(1);
    }
    ids
}

pub fn favorite_art(n: usize, visible: &str, solo: &str) -> String {
    let marks = vec!["?"; n].join(",");
    format!(
        "SELECT entity_id,id,snapshot_path FROM (
        SELECT ae.entity_id,a.id,a.snapshot_path,ROW_NUMBER() OVER
        (PARTITION BY ae.entity_id ORDER BY a.size DESC,a.id) rank
        FROM asset_entity ae JOIN asset a ON a.id=ae.asset_id JOIN entity e ON e.id=ae.entity_id
        WHERE ae.entity_id IN ({marks}) AND {visible} AND a.snapshot_path IS NOT NULL
        AND (e.kind<>'performer' OR ({solo}))) WHERE rank=1"
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn any_subset_preserves_relative_order_and_never_points_outside_the_list() {
        let mut seed = 45_099u32;
        for _ in 0..4096 {
            seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
            let live: Vec<i64> = (1..=16).filter(|i| seed & (1 << i) != 0).collect();
            let stored = (!seed.is_multiple_of(7)).then_some(i64::from(seed % 20));
            let (bookmark, preview) = selection(stored, &live);
            let view = ordered(&live, preview);
            assert_eq!(view.first().copied(), preview);
            assert_eq!(view.len(), live.len());
            assert_eq!(bookmark, if stored.is_some() { preview } else { None });
            let rest = live.iter().filter(|&&id| Some(id) != preview).copied();
            assert!(rest.eq(view.into_iter().skip(1)));
        }
    }
    #[test]
    fn frequent_people_lead_and_ties_follow_the_first_movie() {
        let person = |id| ("performer".to_owned(), id, format!("Person {id}"));
        let owners = HashMap::from([
            (3, vec![person(4), person(1)]),
            (2, vec![person(9), person(1)]),
        ]);
        assert_eq!(faces(&[3, 2], &owners, 2), vec![person(1), person(4)]);
        assert_eq!(faces(&[2, 3], &owners, 2), vec![person(1), person(9)]);
    }
}
