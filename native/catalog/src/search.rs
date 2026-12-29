//! Catalog completions are a subset of full search. Keep one row per work.
const ENTITY: &str = "((e.canonical_name LIKE :head OR e.canonical_name LIKE :tail) \
    OR EXISTS(SELECT 1 FROM entity_alias al WHERE al.entity_id=e.id AND (al.alias LIKE :head OR al.alias LIKE :tail)) \
    OR EXISTS(SELECT 1 FROM entity_search_term st WHERE st.entity_id=e.id AND (st.term LIKE :head OR st.term LIKE :tail)))";
const MATCHED: &str = "CASE WHEN (e.canonical_name LIKE :head OR e.canonical_name LIKE :tail) THEN '' ELSE COALESCE(\
    (SELECT al.alias FROM entity_alias al WHERE al.entity_id=e.id AND (al.alias LIKE :head OR al.alias LIKE :tail) LIMIT 1),\
    (SELECT st.term FROM entity_search_term st WHERE st.entity_id=e.id AND (st.term LIKE :head OR st.term LIKE :tail) LIMIT 1),'') END matched";
const NAMED: &str = "((a.code LIKE :head OR a.code LIKE :tail) OR (a.catalog_title LIKE :head OR a.catalog_title LIKE :tail) \
    OR (a.original_title LIKE :head OR a.original_title LIKE :tail))";
const WORK: &str =
    "COALESCE(NULLIF(normalise_code_key(a.code),''),'thumb:'||a.snapshot_path,'id:'||a.id)";
const COPY: &str = "a.snapshot_path IS NULL,a.code IS NOT normalise_code_key(a.code),a.id";

pub const HISTORY: &str =
    "SELECT query FROM search_history ORDER BY last_used_at DESC, query LIMIT ?";

pub fn patterns(query: &str) -> [String; 3] {
    let prefix = format!("{query}%");
    if query.is_ascii() && query.len() < 3 {
        [prefix.clone(), format!("% {query}%"), prefix]
    } else {
        let contains = format!("%{query}%");
        [contains.clone(), contains, prefix]
    }
}

pub struct Search<'a> {
    pub work: &'a str,
    pub visible: &'a str,
    pub tags: &'a str,
    pub members: &'a str,
    pub jav: &'a str,
}

fn named(prefix: &str, count: usize) -> String {
    (0..count)
        .map(|i| format!(":{prefix}{i}"))
        .collect::<Vec<_>>()
        .join(",")
}

impl Search<'_> {
    pub fn entities(&self, lengths: usize) -> String {
        let Self {
            work,
            visible,
            tags,
            ..
        } = self;
        let marks = named("lt", lengths);
        format!(
            "SELECT e.kind kind,e.id entity_id,e.canonical_name k,count(DISTINCT {work}) n,{MATCHED} \
            FROM entity e JOIN asset_entity ae ON ae.entity_id=e.id JOIN asset a ON a.id=ae.asset_id \
            WHERE {visible} AND e.kind IN ('performer','creator','studio','series','tag') AND {ENTITY} \
            AND (e.kind<>'tag' OR (e.canonical_name NOT IN ({marks}) AND {tags})) GROUP BY e.id \
            ORDER BY CASE WHEN e.canonical_name LIKE :prefix THEN 0 ELSE 1 END,n DESC,e.canonical_name"
        )
    }

    pub fn agencies(&self, hosts: usize) -> String {
        let Self {
            work,
            visible,
            members,
            ..
        } = self;
        let marks = named("host", hosts);
        format!(
            "SELECT * FROM (SELECT 'agency' kind,e.id entity_id,e.canonical_name k, \
            (SELECT count(DISTINCT {work}) FROM asset_entity ae CROSS JOIN asset a ON a.id=ae.asset_id \
            WHERE {visible} AND {members}) n, \
            (SELECT l.id FROM entity_link l WHERE l.entity_id=e.id AND l.link_kind='official' \
            AND l.hostname NOT IN ({marks}) ORDER BY l.id LIMIT 1) mark,{MATCHED} \
            FROM entity e WHERE e.kind='agency' AND {ENTITY}) WHERE n>0 \
            ORDER BY CASE WHEN k LIKE :prefix THEN 0 ELSE 1 END,n DESC,k"
        )
    }

    pub fn assets(&self) -> (String, String) {
        let Self { jav, visible, .. } = self;
        let tier = format!("CASE WHEN a.code LIKE :prefix THEN 0 WHEN {NAMED} THEN 1 ELSE 2 END");
        let from = format!(
            "FROM asset a WHERE {visible} AND ({NAMED} OR (a.name LIKE :head OR a.name LIKE :tail))"
        );
        let select = format!(
            "SELECT id,code,title,name,snapshot_path,is_jav FROM (SELECT a.id id, \
            CASE WHEN {jav} THEN 1 ELSE 0 END is_jav,COALESCE(a.code,'') code, \
            COALESCE(a.catalog_title,'') title,COALESCE(a.name,'') name,a.snapshot_path snapshot_path,{tier} tier, \
            COALESCE(a.play_count,0) plays,ROW_NUMBER() OVER (PARTITION BY {WORK} ORDER BY {tier}, \
            COALESCE(a.play_count,0) DESC,{COPY}) copy {from}) \
            WHERE copy=1 ORDER BY tier,plays DESC,id DESC LIMIT :limit"
        );
        (select, format!("SELECT count(DISTINCT {WORK}) {from}"))
    }
}

pub fn words(terms: Vec<String>) -> Vec<String> {
    let mut selected = Vec::new();
    for raw in terms {
        let word = raw.trim();
        if word.chars().nth(1).is_some() && !selected.iter().any(|s| s == word) {
            selected.push(word.to_owned());
            if selected.len() == 20 {
                break;
            }
        }
    }
    selected
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn short_heads_and_unique_words_have_the_same_display_order() {
        assert_eq!(patterns("Mi"), ["Mi%", "% Mi%", "Mi%"]);
        assert_eq!(patterns("小米"), ["%小米%", "%小米%", "小米%"]);
        let terms = (0..400).map(|i| format!(" word {} ", i % 21)).collect();
        let result = words(terms);
        assert_eq!(result.len(), 20);
        assert_eq!(result[19], "word 19");
    }
}
