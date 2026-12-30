//! Media slots remain tied to their owner and to the specific attachment across refreshes.
use crate::digest_hex;

pub fn media_key(identity: &str) -> String {
    digest_hex(identity.as_bytes())
}

pub fn media_order(keys: &[String], hidden: &[String]) -> Vec<bool> {
    let gone = hidden.iter().collect::<std::collections::HashSet<_>>();
    keys.iter().map(|key| gone.contains(key)).collect()
}

pub fn visibility(mut keys: Vec<String>, key: &str, hidden: bool) -> Vec<String> {
    if hidden {
        if !keys.iter().any(|item| item == key) {
            keys.push(key.to_owned())
        }
    } else {
        keys.retain(|item| item != key);
    }
    keys
}

pub const HIDE: &str = "UPDATE follow_item SET hidden_media_json=? WHERE id=?";
pub const DIMENSIONS:&str="UPDATE follow_item SET metadata_json=json_set(COALESCE(metadata_json,'{}'),?1,?2,?3,?4)
 WHERE id=?5 AND json_valid(COALESCE(metadata_json,'{}'))
 AND (?6 IS NULL OR json_type(metadata_json,?6)='object')
 AND (COALESCE(json_extract(metadata_json,?1),0)<=0 OR COALESCE(json_extract(metadata_json,?3),0)<=0)";

pub fn dimensions(index: Option<i64>) -> Option<(String, String, Option<String>)> {
    if index.is_some_and(|value| !(0..=i64::from(i32::MAX)).contains(&value)) {
        return None;
    }
    let attachment = index.map(|i| format!("$.media_items[{i}]"));
    let prefix = attachment.as_deref().unwrap_or("$");
    Some((
        format!("{prefix}.width"),
        format!("{prefix}.height"),
        attachment,
    ))
}

pub const PLAY: &str =
    "INSERT INTO follow_playback(follow_item_id,profile_id,play_count,last_played)
 VALUES(?,'local-default',1,?) ON CONFLICT(follow_item_id,profile_id)
 DO UPDATE SET play_count=follow_playback.play_count+1,last_played=excluded.last_played";
pub const SEEN: &str = "UPDATE follow_item SET status='seen' WHERE id=? AND status='new'";
pub const ACTIVITY:&str="INSERT INTO follow_playback(follow_item_id,profile_id,play_count,play_seconds,max_reached,last_played)
 VALUES(?,'local-default',1,?,?,?) ON CONFLICT(follow_item_id,profile_id) DO UPDATE SET
 play_seconds=follow_playback.play_seconds+excluded.play_seconds,
 max_reached=max(follow_playback.max_reached,excluded.max_reached),last_played=excluded.last_played";
pub const PROGRESS: &str = "SELECT play_seconds,max_reached FROM follow_playback
 WHERE follow_item_id=? AND profile_id='local-default'";

pub fn activity(position: f64, duration: f64, delta: f64, ended: bool) -> Option<(f64, f64)> {
    if ![position, duration, delta].into_iter().all(f64::is_finite) {
        return None;
    }
    let reached = if ended {
        1.0
    } else if duration > 0.0 {
        (position / duration).clamp(0.0, 1.0)
    } else {
        0.0
    };
    Some((delta.max(0.0), reached))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn hidden_attachments_keep_stable_keys_when_reordered() {
        let items = vec!["a".to_owned(), "z".to_owned()];
        let hidden = visibility(vec![], "z", true);
        assert_eq!(media_order(&items, &hidden), [false, true]);
        let reversed = items.into_iter().rev().collect::<Vec<_>>();
        assert_eq!(media_order(&reversed, &hidden), [true, false]);
        assert_eq!(visibility(hidden.clone(), "z", true), hidden);
        assert!(visibility(hidden, "z", false).is_empty());
        assert!(dimensions(Some(-1)).is_none());
        assert!(dimensions(Some(1_i64 << 32)).is_none());
        assert_eq!(dimensions(Some(24)).unwrap().0, "$.media_items[24].width");
        assert_eq!(dimensions(None).unwrap().1, "$.height");
    }
    #[test]
    fn progress_only_counts_elapsed_playback_and_bounds_reach() {
        assert_eq!(activity(12.0, 20.0, 1.5, false), Some((1.5, 0.6)));
        assert_eq!(activity(-1.0, 12.0, -0.1, false), Some((0.0, 0.0)));
        assert_eq!(activity(16.0, 12.0, 0.2, false), Some((0.2, 1.0)));
        assert_eq!(activity(0.0, 0.0, 0.0, true), Some((0.0, 1.0)));
        assert!(activity(1.0, 12.0, f64::NAN, false).is_none());
        assert!(activity(f64::INFINITY, 12.0, 0.1, false).is_none());
    }
}
