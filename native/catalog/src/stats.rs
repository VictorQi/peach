//! Inventory and viewing aggregates over the original Peach ledger.
//! Coverage counts and their drill-down pages use the same internal predicates.
use std::collections::{BTreeMap, HashSet};

pub fn coverage_order(sort: &str, direction: &str) -> Result<String, &'static str> {
    let dir = match direction {
        "asc" => "ASC",
        "desc" => "DESC",
        _ => return Err("invalid coverage sort"),
    };
    let column = match sort {
        "" => return Ok("a.id DESC".to_owned()),
        "title" => "coalesce(nullif(a.catalog_title,''), nullif(a.name,''), a.code)",
        "name" => "a.name",
        "code" => "a.code",
        "location" => "a.location",
        _ => return Err("invalid coverage sort"),
    };
    Ok(format!("{column} COLLATE NOCASE {dir}, a.id DESC"))
}

pub fn page(total: i64, size: i64, requested: i64) -> (i64, i64) {
    let size = size.clamp(1, 100);
    let last = total.saturating_sub(1).max(0) / size + 1;
    let page = requested.clamp(1, last);
    (page, (page - 1) * size)
}

pub fn coverage(scope: &str, predicate: &str, missing: bool, needle: bool) -> String {
    let exclude = if missing { "NOT " } else { "" };
    let search = if needle {
        " AND (instr(lower(a.catalog_title),lower(?))>0 OR instr(lower(a.name),lower(?))>0 OR instr(lower(a.code),lower(?))>0)"
    } else {
        ""
    };
    format!(" FROM asset a WHERE a.medium='video' AND {scope} AND {exclude}({predicate}){search}")
}

pub const SOURCES: &str = "SELECT source k,count(*) n,count(DISTINCT asset_id) assets FROM asset_tag GROUP BY source ORDER BY n DESC";
pub fn locations(scope: &str) -> String {
    format!(
        "SELECT a.location k,count(*) n,COALESCE(sum(a.size),0) bytes,
    sum(CASE WHEN a.medium='video' THEN 1 ELSE 0 END) videos FROM asset a WHERE {scope}
    GROUP BY a.location ORDER BY bytes DESC"
    )
}
pub fn media(scope: &str) -> String {
    format!(
        "SELECT a.medium k,count(*) n,COALESCE(sum(a.size),0) bytes
    FROM asset a WHERE {scope} GROUP BY a.medium ORDER BY bytes DESC"
    )
}
pub fn bands(scope: &str, quality: bool) -> String {
    let column = if quality {
        "a.ctx_quality"
    } else {
        "a.ctx_length"
    };
    format!(
        "SELECT {column},count(*) FROM asset a WHERE a.medium='video'
    AND {column} IS NOT NULL AND {scope} GROUP BY {column}"
    )
}
pub fn library(visible: &str, scope: &str) -> String {
    format!(
        "SELECT count(*) videos,COALESCE(sum(a.size),0) bytes FROM asset a WHERE {visible} AND {scope}"
    )
}
pub fn attribution(scope: &str, fields: &[String]) -> String {
    let metrics = fields
        .iter()
        .map(|predicate| format!("count(*) FILTER(WHERE {predicate})"))
        .collect::<Vec<_>>()
        .join(",");
    format!("SELECT count(*),{metrics} FROM asset a WHERE a.medium='video' AND {scope}")
}
pub fn top_tags(scope: &str, content: &str) -> String {
    format!(
        "SELECT t.tag k,count(*) n FROM asset_tag t JOIN asset a ON a.id=t.asset_id
    WHERE a.medium='video' AND {scope} AND {content} GROUP BY t.tag ORDER BY n DESC LIMIT 30"
    )
}

pub const TABLES: &str = "SELECT name FROM sqlite_schema WHERE type='table' AND name IN ('asset_preference','follow_playback')";
pub const TOTALS: &str = "SELECT COALESCE(sum(play_seconds),0) library_play_seconds,
    COALESCE(sum(o_count),0) o_total,count(*) FILTER(WHERE disposal='trash') trash FROM asset";
pub const ONLINE_SECONDS: &str = "SELECT COALESCE(sum(play_seconds),0) FROM follow_playback";
pub const LOCAL_ACTIVITY: &str =
    "SELECT CAST(last_played AS REAL) FROM asset WHERE last_played IS NOT NULL";
pub const ONLINE_ACTIVITY:&str="SELECT CAST(fp.last_played AS REAL) FROM follow_playback fp
    JOIN follow_item fi ON fi.id=fp.follow_item_id WHERE fp.last_played IS NOT NULL AND
    (fi.asset_id IS NULL OR NOT EXISTS(SELECT 1 FROM asset a WHERE a.id=fi.asset_id AND a.last_played IS NOT NULL))";
pub fn consumption(scope: &str, filters: (&str, &str, &str, &str), preferences: bool) -> String {
    let (played, liked, dislike, seen) = filters;
    let liked = if preferences { liked } else { "0" };
    format!(
        "SELECT count(*) FILTER(WHERE {played}) library_played,
        count(*) FILTER(WHERE {liked}) liked,count(*) FILTER(WHERE {dislike}) dislike,
        count(*) FILTER(WHERE {seen}) seen,count(*) FILTER(WHERE a.duration>0 AND a.play_seconds>0
        AND a.max_reached>0.6 AND a.play_seconds/a.duration < a.max_reached-0.25) skimmed
        FROM asset a WHERE {scope}"
    )
}
pub fn replays(scope: &str, online: bool) -> String {
    if online {
        format!("SELECT fp.play_count,count(*) FROM follow_playback fp JOIN follow_item fi
            ON fi.id=fp.follow_item_id WHERE fp.play_count>0 AND (fi.asset_id IS NULL OR NOT EXISTS(
            SELECT 1 FROM asset a WHERE a.id=fi.asset_id AND a.play_count>0 AND {scope})) GROUP BY fp.play_count")
    } else {
        format!(
            "SELECT a.play_count,count(*) FROM asset a WHERE a.play_count>0 AND {scope} GROUP BY a.play_count"
        )
    }
}
pub fn recent(follow: bool) -> String {
    let local="SELECT id,name,creator,play_seconds,duration,max_reached,leave_ratio,o_count,
        CAST(last_played AS REAL) last_played,'library' kind FROM asset WHERE last_played IS NOT NULL
        ORDER BY CAST(last_played AS REAL) DESC LIMIT 12";
    if !follow {
        return local.to_owned();
    }
    format!(
        "SELECT * FROM ({local}) UNION ALL SELECT * FROM (
        SELECT fi.id,fi.title name,fs.label creator,fp.play_seconds,fi.duration,fp.max_reached,
        NULL leave_ratio,0 o_count,fp.last_played,'online' kind FROM follow_playback fp
        JOIN follow_item fi ON fi.id=fp.follow_item_id JOIN follow_source fs ON fs.id=fi.source_id
        WHERE fp.last_played IS NOT NULL ORDER BY fp.last_played DESC LIMIT 12)
        ORDER BY last_played DESC LIMIT 12"
    )
}

#[derive(Default)]
pub struct Activity {
    pub days: BTreeMap<String, usize>,
    pub hours: BTreeMap<(u8, u8), usize>,
}
impl Activity {
    pub fn record(&mut self, date: String, weekday: u8, hour: u8) {
        *self.days.entry(date).or_default() += 1;
        *self.hours.entry((weekday, hour)).or_default() += 1;
    }
}

#[derive(Default)]
pub struct Volumes {
    seen: HashSet<usize>,
    online: HashSet<usize>,
    measured: u128,
    free: u128,
    used: u128,
    total: u128,
}
impl Volumes {
    pub fn add(&mut self, id: usize, online: bool, readings: Option<(u64, u64, u64)>) {
        if online {
            self.online.insert(id);
        }
        if !self.seen.insert(id) {
            return;
        }
        if let Some((free, used, total)) = readings {
            self.measured += 1;
            self.free += u128::from(free);
            self.used += u128::from(used);
            self.total += u128::from(total);
        }
    }
    pub fn summary(&self) -> [u128; 6] {
        [
            self.seen.len() as u128,
            self.online.len() as u128,
            self.measured,
            self.free,
            self.used,
            self.total,
        ]
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn coverage_never_selects_a_freeform_identifier_or_direction() {
        for index in 0..4096 {
            let bad = format!("location;--{index}");
            assert!(coverage_order(&bad, "desc").is_err());
            assert!(coverage_order("name", &bad).is_err());
            let total = index % 213;
            let (page, offset) = page(total, 1 + index % 100, index * 371);
            assert!(page >= 1 && offset >= 0);
            assert_eq!(offset, (page - 1) * (1 + index % 100));
            assert!(offset < total || total == 0);
        }
        assert_eq!(page(i64::MAX, 100, i64::MAX).1, i64::MAX - i64::MAX % 100);
        assert_eq!(
            coverage_order("code", "asc").unwrap(),
            "a.code COLLATE NOCASE ASC, a.id DESC"
        );
    }

    #[test]
    fn shared_devices_are_counted_once_without_folding_offline_roots() {
        let mut volumes = Volumes::default();
        volumes.add(1, true, Some((50, 70, 120)));
        volumes.add(1, true, Some((50, 70, 120)));
        volumes.add(2, false, None);
        volumes.add(3, false, None);
        assert_eq!(volumes.summary(), [3, 1, 1, 50, 70, 120]);
    }
}
