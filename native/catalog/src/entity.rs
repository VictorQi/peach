//! Name resolution, membership and the roster read model of the original ledger.
//! Column fragments are internal catalog predicates. Names, IDs and LIKE patterns
//! are always parameters, including archive hosts and duration tags.

pub fn identity(scoped: bool) -> String {
    let (columns, filter) = if scoped {
        ("*", " AND kind=?2")
    } else {
        ("id,kind,canonical_name", "")
    };
    format!(
        "SELECT {columns} FROM entity WHERE id=(
        SELECT id FROM (SELECT id,0 AS hop FROM entity WHERE id=?1
        UNION ALL SELECT r.target_id,1 FROM entity_redirect r JOIN entity t ON t.id=r.target_id
        WHERE r.old_id=?1) ORDER BY hop LIMIT 1){filter}"
    )
}
pub const CANONICAL: &str =
    "SELECT * FROM entity WHERE kind=? AND normalized_name=? AND canonical_name=? LIMIT 1";
pub const ALIAS: &str = "SELECT DISTINCT e.* FROM entity e JOIN entity_alias a ON a.entity_id=e.id
    WHERE e.kind=? AND a.normalized_alias=? AND a.alias=? ORDER BY e.id LIMIT 2";
pub const REDIRECT_ID: &str =
    "SELECT e.id,e.kind,e.canonical_name FROM entity_redirect r JOIN entity e ON e.id=r.target_id
    WHERE r.old_id=? AND r.source=? AND e.kind<>?
    AND NOT EXISTS(SELECT 1 FROM entity live WHERE live.id=r.old_id)";
pub const REDIRECT_NAME:&str="SELECT DISTINCT e.id,e.kind,e.canonical_name FROM entity e
    JOIN entity_alias al ON al.entity_id=e.id JOIN entity_redirect r ON r.target_id=e.id AND r.source=al.source
    WHERE al.alias=? AND al.source=? ORDER BY e.id LIMIT 2";
pub const ALIASES: &str =
    "SELECT alias,source,max(confidence) AS top FROM entity_alias WHERE entity_id=?
    GROUP BY normalized_alias ORDER BY top DESC,alias";
pub const USER_ALIASES: &str =
    "SELECT alias FROM entity_alias WHERE entity_id=? AND source=? ORDER BY alias";
pub const LINKS: &str =
    "SELECT id AS link_id,link_kind,label,url,hostname,is_sensitive,metadata_json
    FROM entity_link WHERE entity_id=? ORDER BY link_kind,label";
pub const TERMS: &str =
    "SELECT term,purpose,source FROM entity_search_term WHERE entity_id=? ORDER BY purpose,term";
pub const REFS: &str =
    "SELECT provider,external_kind,external_id,last_synced_at FROM entity_external_ref
    WHERE entity_id=? ORDER BY provider,external_kind,external_id";
pub const HOME: &str =
    "SELECT agency.id,agency.canonical_name,m.source,m.checked_at FROM entity_membership m
    JOIN entity agency ON agency.id=m.agency_id WHERE m.member_id=?";
pub const MAKER: &str = "SELECT e.id,e.canonical_name name FROM label_maker lm
    JOIN entity e ON e.id=lm.maker_id WHERE lm.label_id=?";
const BEST: &str = "ORDER BY COALESCE(a2.play_count,0) DESC,COALESCE(a2.play_seconds,0) DESC,
    COALESCE(a2.width,0)*COALESCE(a2.height,0) DESC,a2.size DESC LIMIT 1";

pub fn scope(kind: &str, column: &str, subject: &str) -> String {
    match kind {
        "agency"=>format!("{column} IN (SELECT m.member_id FROM entity_membership m
            JOIN entity live ON live.id=m.member_id WHERE m.agency_id={subject})"),
        "studio"=>format!("{column} IN (WITH RECURSIVE down(id) AS (SELECT {subject}
            UNION SELECT lm.label_id FROM label_maker lm JOIN down ON lm.maker_id=down.id) SELECT id FROM down)"),
        _=>format!("{column}={subject}"),
    }
}
fn marks(n: usize) -> String {
    vec!["?"; n].join(",")
}

pub fn labels(work: &str, counted: &str) -> String {
    let scope = scope("studio", "ae.entity_id", "e.id");
    format!("SELECT e.id,e.canonical_name name,e.canonical_name k,
        (SELECT count(DISTINCT {work}) FROM asset_entity ae JOIN asset a ON a.id=ae.asset_id
        WHERE {counted} AND {scope}) n
        FROM label_maker lm JOIN entity e ON e.id=lm.label_id WHERE lm.maker_id=? ORDER BY n DESC,e.canonical_name")
}

pub fn latest(n: usize, visible: &str) -> String {
    let ids = marks(n);
    let first = crate::FIRST_SEEN;
    format!("SELECT entity_id,id,code,release_date FROM (
        SELECT ae.entity_id entity_id,a.id id,COALESCE(a.code,'') code,a.release_date release_date,
        ROW_NUMBER() OVER (PARTITION BY ae.entity_id ORDER BY a.release_date DESC,{first} DESC,a.id DESC) rn
        FROM asset_entity ae JOIN asset a ON a.id=ae.asset_id WHERE ae.entity_id IN ({ids})
        AND a.release_date IS NOT NULL AND a.release_date<>'' AND {visible}) WHERE rn=1")
}

pub fn shapes(single: bool, counted: &str, jav: &str) -> (String, String) {
    let (relations, scope) = if single {
        (
            "asset_entity scope JOIN asset a ON a.id=scope.asset_id JOIN entity e ON e.id=scope.entity_id",
            " AND scope.entity_id=?",
        )
    } else {
        (
            "asset a CROSS JOIN asset_entity scope ON scope.asset_id=a.id CROSS JOIN entity e ON e.id=scope.entity_id",
            "",
        )
    };
    let select = format!("SELECT DISTINCT scope.entity_id FROM {relations} WHERE {counted}");
    (format!("{select} AND e.kind<>'agency'
        AND EXISTS(SELECT 1 FROM asset_entity co JOIN entity person ON person.id=co.entity_id
        AND person.kind='performer' WHERE co.asset_id=scope.asset_id AND co.entity_id<>scope.entity_id){scope}"),
     format!("{select} AND e.kind IN ('performer','studio') AND {jav}{scope}"))
}

pub struct Profile<'a> {
    pub kind: &'a str,
    pub work: &'a str,
    pub counted: &'a str,
}
impl Profile<'_> {
    pub fn summary(&self, visible: &str, rep_visible: &str, solo: &str) -> String {
        let Self {
            kind,
            work,
            counted,
        } = self;
        let assets = scope(kind, "ae.entity_id", "?");
        let rep = scope(kind, "ae2.entity_id", "?");
        let solo = if *kind == "performer" {
            format!(" AND {solo}")
        } else {
            String::new()
        };
        format!("SELECT count(DISTINCT {work}),
            (SELECT a2.id FROM asset_entity ae2 CROSS JOIN asset a2 ON a2.id=ae2.asset_id
            WHERE {rep}{rep_visible} AND a2.medium='video' AND a2.snapshot_path IS NOT NULL{solo} ORDER BY a2.size DESC LIMIT 1)
            FROM asset_entity ae JOIN asset a ON a.id=ae.asset_id WHERE {assets}{visible} AND {counted}")
    }
    pub fn tags(&self, visible: &str, not_name: &str, not_hidden: &str, n: usize) -> String {
        let Self {
            kind,
            work,
            counted,
        } = self;
        let assets = scope(kind, "scope.entity_id", "?");
        let tags = marks(n);
        format!(
            "SELECT tag.id,tag.canonical_name k,count(DISTINCT {work}) n
            FROM asset_entity scope JOIN asset_entity tagged ON tagged.asset_id=scope.asset_id
            JOIN entity tag ON tag.id=tagged.entity_id JOIN asset a ON a.id=scope.asset_id
            WHERE {assets}{visible} AND {counted} AND tag.kind='tag' AND {not_name}
            AND tag.canonical_name NOT IN ({tags}) AND {not_hidden}
            GROUP BY tag.id,tag.canonical_name ORDER BY n DESC,tag.canonical_name LIMIT 36"
        )
    }
    pub fn roster(&self, visible: &str, rep_visible: &str, solo: &str) -> String {
        let Self {
            kind,
            work,
            counted,
        } = self;
        let rep = format!(
            "(SELECT a2.id FROM asset_entity ae2 JOIN asset a2 ON a2.id=ae2.asset_id
            WHERE ae2.entity_id=person.id AND a2.medium='video'{rep_visible}
            AND a2.snapshot_path IS NOT NULL AND {solo} {BEST}) rep"
        );
        if *kind == "agency" {
            return format!(
                "SELECT person.id,person.canonical_name k,
                (SELECT count(DISTINCT {work}) FROM asset_entity ae JOIN asset a ON a.id=ae.asset_id
                WHERE ae.entity_id=person.id AND {counted}) n,{rep}
                FROM entity_membership m JOIN entity person ON person.id=m.member_id
                WHERE m.agency_id=? ORDER BY n DESC,person.canonical_name"
            );
        }
        let assets = scope(kind, "scope.entity_id", "?");
        format!("SELECT person.id,person.canonical_name k,count(DISTINCT {work}) n,{rep}
            FROM asset_entity scope JOIN asset_entity co ON co.asset_id=scope.asset_id
            JOIN entity person ON person.id=co.entity_id JOIN asset a ON a.id=scope.asset_id
            WHERE {assets}{visible} AND {counted} AND person.kind='performer' AND person.id<>?
            GROUP BY person.id,person.canonical_name ORDER BY n DESC,person.canonical_name LIMIT 18")
    }
}

fn order(sort: &str, default: &str, count: &str) -> String {
    match sort {
        "name-asc" | "name-desc" => {
            let dir = if sort == "name-asc" { "ASC" } else { "DESC" };
            format!("k COLLATE NOCASE {dir},k {dir},entity_id ASC")
        }
        "count-asc" | "count-desc" => {
            let dir = if sort == "count-asc" { "ASC" } else { "DESC" };
            format!("{count} {dir},k COLLATE NOCASE ASC,k ASC,entity_id ASC")
        }
        _ => default.to_owned(),
    }
}

pub struct Index<'a> {
    pub work: &'a str,
    pub counted: &'a str,
    pub hidden: &'a str,
    pub sort: &'a str,
    pub search: bool,
}
impl Index<'_> {
    fn filter(&self) -> &'static str {
        if self.search {
            " AND e.canonical_name LIKE ?"
        } else {
            ""
        }
    }
    pub fn agencies(&self, hosts: usize) -> String {
        let Self {
            work,
            counted,
            hidden,
            ..
        } = self;
        let hosts = marks(hosts);
        let assets = scope("agency", "ae.entity_id", "e.id");
        let filter = self.filter();
        let order = order(self.sort, "members DESC,n DESC,e.canonical_name", "members");
        format!("SELECT e.id entity_id,e.canonical_name k,
            (SELECT count(*) FROM entity_membership m JOIN entity live ON live.id=m.member_id WHERE m.agency_id=e.id) members,
            (SELECT count(DISTINCT {work}) FROM asset_entity ae JOIN asset a ON a.id=ae.asset_id
            WHERE {counted} AND {assets}) n,
            (SELECT l.id FROM entity_link l WHERE l.entity_id=e.id AND l.link_kind='official'
            AND l.hostname NOT IN ({hosts}) ORDER BY l.id LIMIT 1) mark
            FROM entity e WHERE e.kind='agency' AND {hidden}{filter} ORDER BY {order} LIMIT ? OFFSET ?")
    }
    pub fn studios(&self) -> String {
        let Self {
            work,
            counted,
            hidden,
            ..
        } = self;
        let assets = scope("studio", "ae.entity_id", "e.id");
        let filter = if self.search {
            self.filter()
        } else {
            " AND NOT EXISTS (SELECT 1 FROM label_maker lm WHERE lm.label_id=e.id)"
        };
        let order = order(self.sort, "n DESC,k", "n");
        format!("SELECT * FROM (SELECT e.id entity_id,e.canonical_name k,
            json_extract(e.metadata_json,'$.user_created') IS 1 user_created,
            (SELECT count(DISTINCT {work}) FROM asset_entity ae CROSS JOIN asset a ON a.id=ae.asset_id
            WHERE {counted} AND {assets}) n,
            (SELECT a2.id FROM asset_entity ae CROSS JOIN asset a2 ON a2.id=ae.asset_id
            WHERE {assets} AND a2.medium='video' AND a2.snapshot_path IS NOT NULL {BEST}) rep
            FROM entity e WHERE e.kind='studio' AND {hidden}{filter})
            WHERE n>0 OR user_created ORDER BY {order} LIMIT ? OFFSET ?")
    }
    pub fn people(&self, scope: &str, category: &str, solo: &str) -> String {
        let Self {
            work,
            counted,
            hidden,
            ..
        } = self;
        let solo = if solo.is_empty() {
            String::new()
        } else {
            format!(" AND (e.kind='creator' OR ({solo}))")
        };
        let filter = self.filter();
        let order = order(self.sort, "n DESC,e.id ASC", "n");
        format!("SELECT e.id entity_id,e.kind entity_kind,e.canonical_name k,
            count(DISTINCT CASE WHEN a.id IS NOT NULL THEN {work} END) n,
            json_extract(e.metadata_json,'$.user_created') IS 1 user_created,
            (SELECT a2.id FROM asset_entity ae2 JOIN asset a2 ON a2.id=ae2.asset_id
            WHERE ae2.entity_id=e.id AND a2.medium='video' AND a2.snapshot_path IS NOT NULL{solo} {BEST}) rep
            FROM entity e LEFT JOIN asset_entity ae ON e.id=ae.entity_id
            LEFT JOIN asset a ON a.id=ae.asset_id AND {counted} WHERE {scope} AND {hidden}{filter}{category}
            GROUP BY e.id,e.canonical_name HAVING n>0 OR user_created ORDER BY {order} LIMIT ? OFFSET ?")
    }
    pub fn tags(&self, not_hidden: &str, not_name: &str, n: usize) -> String {
        let Self { work, counted, .. } = self;
        let tags = marks(n);
        let filter = self.filter();
        let order = order(self.sort, "n DESC", "n");
        format!("SELECT e.id entity_id,e.canonical_name k,count(DISTINCT CASE WHEN a.id IS NOT NULL THEN {work} END) n
            FROM entity e LEFT JOIN asset_entity ae ON e.id=ae.entity_id AND {not_hidden}
            LEFT JOIN asset a ON a.id=ae.asset_id AND {counted} WHERE e.kind='tag'
            AND e.canonical_name NOT IN ({tags}) AND {not_name}{filter}
            GROUP BY e.id,e.canonical_name HAVING n>0 OR (json_extract(e.metadata_json,'$.user_created') IS 1
            AND COALESCE(json_extract(e.metadata_json,'$.user_tag_hidden'),0)=0) ORDER BY {order}")
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn user_text_never_becomes_an_order_expression() {
        let mut state = 0x71dea9u32;
        for _ in 0..4096 {
            state = state.wrapping_mul(1664525).wrapping_add(1013904223);
            let text = format!("name-{state} DESC;--");
            assert_eq!(order(&text, "n DESC", "n"), "n DESC");
            assert_eq!(order(&text, "members DESC", "members"), "members DESC");
        }
        assert_eq!(
            order("name-desc", "", "n"),
            "k COLLATE NOCASE DESC,k DESC,entity_id ASC"
        );
        assert_eq!(
            order("count-asc", "", "members"),
            "members ASC,k COLLATE NOCASE ASC,k ASC,entity_id ASC"
        );
    }

    #[test]
    fn deep_links_anchor_the_plan_and_bulk_queries_do_not_bind_an_identity() {
        for single in [true, false] {
            let (people, jav) = shapes(single, "video", "jav");
            for query in [people, jav] {
                assert_eq!(query.contains("scope.entity_id=?"), single);
                assert_eq!(
                    query.contains("asset a CROSS JOIN asset_entity scope"),
                    !single
                );
            }
        }
    }
}
