//! Fixed statements on the caller's connection. No second writer or schema.
pub const OWNED: &str =
    "SELECT 1 FROM asset WHERE medium='video' AND coalesce(disposal,'')<>'vanished'
    AND normalise_code_key(coalesce(nullif(code,''),peach_release_filename(name)))=? LIMIT 1";
pub const SHELL: &str =
    "SELECT id FROM feed_discovery WHERE normalise_code_key(code)=? ORDER BY id LIMIT 1";
pub const CLEAR_IGNORE: &str =
    "UPDATE feed_discovery SET ignored_at=NULL WHERE id=? AND ignored_at IS NOT NULL";
pub const PRIOR: &str = "SELECT id,state FROM want_item WHERE code_key=?";
pub const REGISTER: &str = "INSERT INTO want_item(code,code_key,origin,created_at,updated_at,
    title,link,cover_url,release_date,studio,performers,scraped_at,scrape_error)
    SELECT ?1,?2,?3,?4,?4,d.title,d.link,d.cover_url,d.release_date,d.studio,d.performers,d.scraped_at,d.scrape_error
    FROM (SELECT ?5 AS id) seed LEFT JOIN feed_discovery d ON d.id=seed.id";
pub const REOPEN: &str =
    "UPDATE want_item SET state='wanted',acquired_asset_id=NULL,acquired_at=NULL,
    acquired_source=NULL,acquired_batch=NULL,updated_at=? WHERE id=? AND state='acquired'";
pub const FILL: &str = "UPDATE want_item AS w SET title=coalesce(w.title,d.title),
    link=coalesce(w.link,d.link),cover_url=coalesce(w.cover_url,d.cover_url),
    release_date=coalesce(w.release_date,d.release_date),studio=coalesce(w.studio,d.studio),
    performers=coalesce(w.performers,d.performers),updated_at=?
    FROM feed_discovery d WHERE w.id=? AND d.id=? AND (
        (w.title IS NULL AND d.title IS NOT NULL) OR (w.link IS NULL AND d.link IS NOT NULL)
        OR (w.cover_url IS NULL AND d.cover_url IS NOT NULL)
        OR (w.release_date IS NULL AND d.release_date IS NOT NULL)
        OR (w.studio IS NULL AND d.studio IS NOT NULL)
        OR (w.performers IS NULL AND d.performers IS NOT NULL))";
pub const FOLLOW: &str = "SELECT f.status,w.id FROM follow_item f
    LEFT JOIN want_item w ON w.follow_item_id=f.id WHERE f.id=?";
pub const SEEN: &str = "UPDATE follow_item SET status='seen' WHERE id=? AND status='ignored'";
pub const REGISTER_FOLLOW: &str = "INSERT INTO want_item(follow_item_id,origin,title,link,release_date,created_at,updated_at)
    SELECT id,'follow',title,url,nullif(substr(published_at,1,10),''),?1,?1 FROM follow_item WHERE id=?2";

pub enum Filter {
    All,
    Follow,
    Item,
    Selected,
}

pub fn list(filter: Filter) -> String {
    let selection = match filter {
        Filter::All => "",
        Filter::Follow => "WHERE w.follow_item_id=?",
        Filter::Item => "WHERE w.id=?",
        Filter::Selected => "WHERE w.id IN (SELECT value FROM json_each(?))",
    };
    format!(
        "SELECT w.*,s.provider AS follow_provider,f.status AS follow_status
        FROM want_item w LEFT JOIN follow_item f ON f.id=w.follow_item_id
        LEFT JOIN follow_source s ON s.id=f.source_id {selection}
        ORDER BY w.created_at DESC,w.id DESC"
    )
}

// Do the normalization pass once even when a large queue has no matches.
pub const PENDING: &str = "SELECT w.id,w.code,w.code_key,w.title,w.release_date,w.studio,w.performers,w.link,
    w.follow_item_id,f.url AS follow_url,w.search_count,w.last_search_at,w.last_search_outcome,
    w.state,w.created_at,w.updated_at FROM want_item w LEFT JOIN follow_item f ON f.id=w.follow_item_id
    WHERE w.state='wanted' AND (w.code_key IS NULL OR w.code_key NOT IN (
        SELECT coalesce(normalise_code_key(coalesce(nullif(code,''),peach_release_filename(name))),'')
        FROM asset WHERE medium='video' AND coalesce(disposal,'')<>'vanished'))
    ORDER BY w.created_at,w.id";

pub const SEARCH: &str = "UPDATE want_item SET search_count=?1,state=?2,given_up_at=?3,
    last_search_at=?4,last_search_outcome=?5,last_search_note=?6,updated_at=?4
    WHERE id=?7 AND state<>'acquired'";

pub const REMOVE: &str = "DELETE FROM want_item WHERE id IN (SELECT value FROM json_each(?))";
pub const RESET: &str =
    "UPDATE want_item SET state='wanted',search_count=0,given_up_at=NULL,updated_at=?
    WHERE state<>'acquired' AND id IN (SELECT value FROM json_each(?))";
pub const RESTORE_REMOVED: &str =
    "INSERT INTO want_item(id,code,code_key,follow_item_id,origin,title,
    link,cover_url,release_date,studio,performers,scraped_at,scrape_error,state,search_count,
    last_search_at,last_search_outcome,last_search_note,given_up_at,acquired_asset_id,
    acquired_at,acquired_source,acquired_batch,created_at,updated_at)
    VALUES(:id,:code,:code_key,:follow_item_id,:origin,:title,:link,:cover_url,:release_date,
    :studio,:performers,:scraped_at,:scrape_error,:state,:search_count,:last_search_at,
    :last_search_outcome,:last_search_note,:given_up_at,:acquired_asset_id,:acquired_at,
    :acquired_source,:acquired_batch,:created_at,:updated_at)";
pub const RESTORE_RESET: &str = "UPDATE want_item SET state=:state,search_count=:search_count,
    given_up_at=:given_up_at,updated_at=:updated_at WHERE id=:id AND code_key IS :code_key
    AND follow_item_id IS :follow_item_id AND created_at=:created_at AND state='wanted' AND search_count=0";
