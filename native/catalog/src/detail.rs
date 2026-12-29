//! Detail, queue and recommendation statements, shared with the existing ledger.
pub const GROUP_ROWS: &str = "SELECT id,name,path,code,size,duration,width,height,ctx_orient,disposal,catalog_title,field_owners \
    FROM asset WHERE medium='video' AND COALESCE(disposal,'')<>'vanished' AND NOT peach_is_local_extra(name,path) ORDER BY id";
pub const GROUP_TAGS: &str = "SELECT ae.asset_id aid,e.canonical_name name FROM asset_entity ae \
    JOIN entity e ON e.id=ae.entity_id WHERE e.kind='tag'";
pub const QUEUE_SEED: &str =
    "SELECT id,code,name FROM asset WHERE id=? AND medium='video' AND disposal IS NULL";
pub const FOLLOW: &str = "SELECT id FROM follow_item WHERE asset_id=? ORDER BY id LIMIT 1";
pub const RELATED_SEED: &str = "SELECT id,code,name,duration,release_date FROM asset WHERE id=?";
pub const RELATED_KEYS: &str = "SELECT DISTINCT ae.entity_id,e.kind FROM asset_entity ae \
    JOIN entity e ON e.id=ae.entity_id WHERE ae.asset_id=? AND e.kind IN ('creator','performer','series','studio','tag')";
pub const QUALITY: &str = "SELECT a.id,a.name,a.code,a.location,a.path,a.size,a.duration,a.snapshot_path,a.studio,a.release_date,\
    g.reason,g.updated_at FROM asset_quality_goal g JOIN asset a ON a.id=g.asset_id WHERE g.profile_id=? AND g.wanted=1 \
    ORDER BY g.updated_at DESC,a.id DESC";
pub const LINKS: &str = "SELECT l.id,l.link_kind,l.label,l.url,l.hostname,e.kind AS entity_kind,\
    e.canonical_name AS entity,e.id AS entity_id FROM entity_link l JOIN entity e ON e.id=l.entity_id \
    ORDER BY e.kind,e.canonical_name,l.link_kind";

pub fn detail(region: &str) -> String {
    format!(
        "SELECT id,location,path,name,medium,catalog_title,original_title,creator,studio,code,\
        release_date,size,duration,width,height,field_owners,mutation_revision,\
        ctx_length,ctx_orient,snapshot_path,play_count,leave_ratio,feedback,disposal,disposal_reason,\
        rating,o_count,play_seconds,max_reached,seek_count,region,{region} AS effective_region,\
        COALESCE((SELECT p.liked FROM asset_preference p WHERE p.asset_id=asset.id \
        AND p.profile_id='local-default'),0) AS liked,\
        COALESCE((SELECT p.reason FROM asset_preference p WHERE p.asset_id=asset.id \
        AND p.profile_id='local-default'),'') AS like_reason,\
        COALESCE((SELECT g.wanted FROM asset_quality_goal g WHERE g.asset_id=asset.id \
        AND g.profile_id='local-default'),0) AS better_version,\
        COALESCE((SELECT g.reason FROM asset_quality_goal g WHERE g.asset_id=asset.id \
        AND g.profile_id='local-default'),'') AS better_version_reason,\
        EXISTS(SELECT 1 FROM watch_queue w WHERE w.asset_id=asset.id AND w.profile_id='local-default') AS watch_later \
        FROM asset WHERE id=?"
    )
}

pub fn tags(visible: &str, canonical: &str) -> (String, String) {
    (
        format!(
            "SELECT t.tag,t.source FROM asset_tag t WHERE t.asset_id=? AND {visible} ORDER BY t.tag"
        ),
        format!(
            "SELECT DISTINCT e.id,e.kind,e.canonical_name FROM asset_entity ae JOIN entity e ON e.id=ae.entity_id \
        WHERE ae.asset_id=? AND e.kind IN ('tag','performer','creator','studio','series') \
        AND (e.kind<>'tag' OR {canonical}) ORDER BY e.kind,e.canonical_name"
        ),
    )
}

pub fn marks(n: usize) -> String {
    vec!["?"; n].join(",")
}

pub fn candidates(region: &str, n: usize) -> String {
    let ids = marks(n);
    format!(
        "SELECT id,location,path,name,catalog_title,original_title,creator,studio,code,size,duration,width,height,\
        ctx_orient,snapshot_path,play_count,leave_ratio,feedback,disposal,o_count,a.release_date,a.region,\
        {region} AS effective_region FROM asset a JOIN asset_entity shared ON shared.asset_id=a.id \
        WHERE a.medium='video' AND a.id<>? AND (a.feedback IS NULL OR a.feedback<>'dislike') AND a.disposal IS NULL \
        AND NOT peach_is_local_extra(a.name,a.path) AND shared.entity_id IN ({ids}) GROUP BY a.id \
        ORDER BY count(DISTINCT shared.entity_id) DESC,a.id LIMIT 4000"
    )
}

pub fn entities(n: usize) -> String {
    format!(
        "SELECT ae.asset_id,ae.entity_id,e.kind FROM asset_entity ae JOIN entity e ON e.id=ae.entity_id \
            WHERE ae.asset_id IN ({}) AND e.kind IN ('creator','performer','series','studio','tag')",
        marks(n)
    )
}

pub fn source_id(raw: &str) -> bool {
    raw.strip_prefix("custom-").is_some_and(|id| {
        id.len() == 16
            && id
                .bytes()
                .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn scope_keys_are_binds_and_only_saved_ids_are_read() {
        for n in 1..=800 {
            assert_eq!(candidates("a.region", n).matches('?').count(), n + 1);
            assert_eq!(entities(n).matches('?').count(), n);
        }
        assert!(source_id("custom-0123456789abcdef"));
        assert!(!source_id("custom-0123456789ABCDEF"));
        assert!(!source_id("../custom-0123456789abcdef"));
    }
}
