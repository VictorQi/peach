//! A single ordered migration on the caller's SQLite transaction.
//! ?1 is the retained id, ?2 is the absorbed id. Explicit cleanup also covers foreign_keys=OFF.
pub enum Step {
    Count(&'static str, &'static str),
    Execute(&'static str),
}
use Step::{Count, Execute};
pub const RELATIONS:&[Step]=&[
    Count("assets","INSERT OR IGNORE INTO asset_entity
        SELECT asset_id,?1,role,source,confidence,metadata_json,first_seen_at,last_seen_at
        FROM asset_entity WHERE entity_id=?2"),
    Execute("DELETE FROM asset_entity WHERE entity_id=?2"),
    Count("refs","UPDATE OR IGNORE entity_external_ref SET entity_id=?1 WHERE entity_id=?2"),
    Count("dropped_refs","DELETE FROM entity_external_ref WHERE entity_id=?2"),
    Count("links","INSERT OR IGNORE INTO entity_link(entity_id,link_kind,label,url,hostname,
        is_sensitive,metadata_json,created_at,updated_at)
        SELECT ?1,link_kind,label,url,hostname,is_sensitive,metadata_json,created_at,updated_at
        FROM entity_link WHERE entity_id=?2"),
    Execute("DELETE FROM entity_link WHERE entity_id=?2"),
    Count("terms","INSERT OR IGNORE INTO entity_search_term(entity_id,term,purpose,source,created_at)
        SELECT ?1,term,purpose,source,created_at FROM entity_search_term WHERE entity_id=?2"),
    Execute("DELETE FROM entity_search_term WHERE entity_id=?2"),
    Count("memberships","INSERT OR IGNORE INTO entity_membership(member_id,agency_id,source,confidence,checked_at)
        SELECT ?1,agency_id,source,confidence,checked_at FROM entity_membership WHERE member_id=?2"),
    Execute("DELETE FROM entity_membership WHERE member_id=?2"),
    Count("members","UPDATE entity_membership SET agency_id=?1 WHERE agency_id=?2"),
    Execute("INSERT OR IGNORE INTO label_maker(label_id,maker_id,source,confidence,checked_at)
        SELECT ?1,maker_id,source,confidence,checked_at FROM label_maker WHERE label_id=?2 AND maker_id<>?1"),
    Execute("DELETE FROM label_maker WHERE label_id=?2 OR (label_id=?1 AND maker_id=?2)"),
    Count("labels","UPDATE label_maker SET maker_id=?1 WHERE maker_id=?2"),
    // UNION visits each ancestor once, including when an older loop already exists.
    Execute("WITH RECURSIVE up(id) AS (
        SELECT maker_id FROM label_maker WHERE label_id=?1
        UNION SELECT lm.maker_id FROM up JOIN label_maker lm ON lm.label_id=up.id)
        DELETE FROM label_maker WHERE label_id=?1 AND ?1<>?2 AND EXISTS(SELECT 1 FROM up WHERE id=?1)"),
    Count("profiles","UPDATE OR IGNORE performer_profile SET entity_id=?1 WHERE entity_id=?2"),
    Execute("DELETE FROM performer_profile WHERE entity_id=?2"),
    Count("follows","UPDATE follow_source SET entity_id=?1 WHERE entity_id=?2"),
    Count("feeds","UPDATE feed_source SET entity_id=?1 WHERE entity_id=?2"),
    Count("discoveries","INSERT OR IGNORE INTO feed_discovery_entity(discovery_id,entity_id)
        SELECT discovery_id,?1 FROM feed_discovery_entity WHERE entity_id=?2"),
    Execute("DELETE FROM feed_discovery_entity WHERE entity_id=?2"),
];

pub const FLATTEN: &str = "UPDATE entity_redirect SET target_id=? WHERE target_id=?";
pub const REDIRECT: &str =
    "INSERT OR REPLACE INTO entity_redirect(old_id,target_id,source,merged_at) VALUES(?,?,?,?)";
pub const TOUCH: &str = "UPDATE entity SET updated_at=? WHERE id=?";
pub const FINISH: &str = "DELETE FROM entity WHERE id=?";
