//! Read-only aggregates using the same asset IDs and visibility rules as the grid.
pub fn tops(scope: &str, solo: &str) -> String {
    format!(
        "SELECT e.id,e.canonical_name,count(DISTINCT ae.asset_id) n,\
        (SELECT a2.id FROM asset_entity ae2 JOIN asset a2 ON a2.id=ae2.asset_id \
        WHERE ae2.entity_id=e.id AND a2.medium='video' AND a2.snapshot_path IS NOT NULL \
        AND (e.kind<>'performer' OR {solo}) ORDER BY (a2.play_count IS NULL),a2.size DESC LIMIT 1) rep \
        FROM asset_entity ae JOIN entity e ON e.id=ae.entity_id \
        WHERE e.kind=? AND ae.asset_id IN (SELECT a.id FROM asset a WHERE a.medium='video' {scope}) \
        GROUP BY e.id,e.canonical_name ORDER BY n DESC LIMIT ? OFFSET ?"
    )
}

pub fn group(kind: &str, scope: &str, expression: &str) -> Option<String> {
    let from = format!("FROM asset a WHERE a.medium='video' {scope}");
    Some(match kind {
        "locations" => format!(
            "SELECT a.location AS k,count(*) AS n, SUM(CASE WHEN a.play_count>0 THEN 1 ELSE 0 END) AS played {from} GROUP BY a.location ORDER BY n DESC"
        ),
        "years" => {
            format!("SELECT {expression} AS k,count(*) AS n {from} GROUP BY k ORDER BY k DESC")
        }
        "regions" => {
            format!("SELECT {expression} AS k,count(*) AS n {from} GROUP BY k ORDER BY n DESC")
        }
        "orientations" => format!(
            "SELECT a.ctx_orient AS k,count(*) AS n FROM asset a \
            WHERE a.medium='video' AND a.ctx_orient IS NOT NULL AND a.ctx_orient<>'' {scope} GROUP BY a.ctx_orient ORDER BY n DESC"
        ),
        "creator" | "performer" | "tag" => {
            let (limit, extra) = match kind {
                "creator" => (60, ""),
                "performer" => (20, ""),
                _ => (400, expression),
            };
            format!(
                "SELECT e.canonical_name AS k,count(DISTINCT ae.asset_id) AS n \
                FROM asset_entity ae JOIN entity e ON e.id=ae.entity_id \
                WHERE e.kind='{kind}' AND ae.asset_id IN (SELECT a.id {from}) {extra} \
                GROUP BY e.id,e.canonical_name ORDER BY n DESC LIMIT {limit}"
            )
        }
        "stats" => format!(
            "SELECT count(*) total, COALESCE(sum(size),0) bytes, \
            SUM(CASE WHEN duration IS NOT NULL THEN 1 ELSE 0 END) duration, \
            SUM(CASE WHEN play_count>0 THEN 1 ELSE 0 END) played, \
            SUM(CASE WHEN COALESCE(o_count,0)>0 OR EXISTS(SELECT 1 FROM asset_preference p \
            WHERE p.asset_id=a.id AND p.profile_id='local-default' AND p.liked=1) \
            THEN 1 ELSE 0 END) flagged, \
            SUM(EXISTS(SELECT 1 FROM asset_entity ae JOIN entity e ON e.id=ae.entity_id \
            WHERE ae.asset_id=a.id AND e.kind='creator')) attributed \
            FROM asset a WHERE a.medium='video' AND a.disposal IS NULL {scope}"
        ),
        "saved" => format!(
            "SELECT a.id,a.location FROM asset a WHERE a.medium='video' AND a.location='online' {scope}"
        ),
        _ => return None,
    })
}

pub fn column(kind: &str, scope: &str, expression: &str, search: &str) -> Option<String> {
    let from = format!("FROM asset a WHERE a.medium='video' {scope}");
    Some(match kind {
        "timestamp" | "date" => {
            let attr = if kind == "timestamp" {
                ",'unixepoch'"
            } else {
                ""
            };
            let year = format!("strftime('%Y',{expression}{attr})");
            format!(
                "SELECT min({expression}),max({expression}) {from} AND {year} IS NOT NULL GROUP BY {year}"
            )
        }
        "scalar" => format!(
            "SELECT {expression} AS k,count(*) AS n {from} AND {expression} LIKE ? GROUP BY k ORDER BY n DESC,k LIMIT ? OFFSET ?"
        ),
        "people" | "tags" => {
            let kinds = if kind == "people" {
                "'creator','performer'"
            } else {
                "'tag'"
            };
            format!(
                "SELECT e.id,e.kind,e.canonical_name AS k,count(DISTINCT ae.asset_id) AS n \
                FROM asset_entity ae JOIN entity e ON e.id=ae.entity_id WHERE e.kind IN ({kinds}) {expression} \
                AND ae.asset_id IN (SELECT a.id {from}) {search} GROUP BY e.id,e.kind,e.canonical_name \
                ORDER BY n DESC,e.canonical_name,e.kind,e.id LIMIT ? OFFSET ?"
            )
        }
        _ => return None,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn bounded_options_and_shared_visibility() {
        for key in [
            "locations",
            "years",
            "regions",
            "orientations",
            "creator",
            "tag",
            "performer",
            "stats",
            "saved",
        ] {
            let sql = group(key, "AND a.id=?", "").unwrap();
            assert_eq!(sql.matches("AND a.id=?").count(), 1);
        }
        for key in ["scalar", "people", "tags"] {
            let sql = column(key, "AND a.id=?", "a.rating", "").unwrap();
            assert!(sql.ends_with("LIMIT ? OFFSET ?"));
        }
        assert!(group("invalid", "", "").is_none());
        assert!(column("a.id", "", "", "").is_none());
    }
}
