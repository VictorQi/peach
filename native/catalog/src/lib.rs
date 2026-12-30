#![forbid(unsafe_code)]
//! Catalog statements for the existing Peach ledger. Only trusted column expressions
//! enter SQL. Search terms and user-selected values always travel as bindings.

pub mod bindings;
pub mod clusters;
pub mod detail;
pub mod directory;
pub mod discovery;
pub mod entity;
pub mod facets;
pub mod feed_new;
pub mod feeds;
pub mod filters;
pub mod folders;
pub mod follow;
pub mod gallery;
pub mod indexers;
pub mod intake;
pub mod lists;
pub mod parts;
pub mod post;
pub mod preview;
pub mod related;
pub mod releases;
pub mod resources;
pub mod roots;
pub mod saves;
pub mod search;
pub mod stats;
pub mod subscriptions;
pub mod taste;
pub mod versions;
pub mod wants;
pub mod work;

pub(crate) fn digest_hex(payload: &[u8]) -> String {
    use sha2::{Digest, Sha256};
    use std::fmt::Write;
    let mut encoded = String::with_capacity(64);
    for byte in Sha256::digest(payload) {
        write!(&mut encoded, "{byte:02x}").expect("writing to a String");
    }
    encoded
}

pub const FIRST_SEEN: &str = "CASE WHEN a.first_seen GLOB '????-??-?? ??:??:??' THEN strftime('%Y-%m-%dT%H:%M:%SZ',a.first_seen,'utc') ELSE a.first_seen END";

pub fn projection(effective_region: &str) -> String {
    format!(
        "SELECT a.id,a.location,a.path,a.name,a.catalog_title,a.original_title,a.medium,\
             a.creator,a.studio,a.code,a.release_date,a.size,\
             a.duration,a.width,a.height,a.ctx_length,a.ctx_orient,a.snapshot_path,\
             a.play_count,{FIRST_SEEN} AS first_seen,a.last_played,a.leave_ratio,a.feedback,\
             a.disposal,a.disposal_reason,a.rating,a.o_count,\
             a.play_seconds,a.max_reached,a.seek_count,a.region,\
             {effective_region} AS effective_region,\
             EXISTS(SELECT 1 FROM watch_queue w WHERE w.asset_id=a.id \
             AND w.profile_id='local-default') AS watch_later "
    )
}

fn seeded(seed: i64) -> String {
    let coefficient = if seed == 0 { 7 } else { seed };
    format!("((a.id * {coefficient}) % 99991), a.id")
}

pub fn order(key: &str, direction: &str, seed: &str, day: i64) -> Result<String, &'static str> {
    let date = format!("julianday({FIRST_SEEN})");
    let columns: &[&str] = match key {
        "name" => &["a.name COLLATE NOCASE"],
        "new" => &[&date],
        "release" => &["a.release_date", &date],
        "size" => &["a.size"],
        "dur" => &["a.duration"],
        "played" => &["a.last_played"],
        "rating" => &["a.rating", "a.o_count"],
        "plays" => &["a.play_count", "a.last_played"],
        "o" => &["a.o_count"],
        "rand" => return Ok("RANDOM()".into()),
        "daily" | "" => return Ok(seeded(day.rem_euclid(9973))),
        "seed" => {
            let seed = if seed.is_empty() {
                1
            } else {
                seed.trim().parse::<i128>().map_err(|_| "invalid seed")?
            };
            return Ok(seeded(seed.rem_euclid(99991) as i64));
        }
        _ => return Ok("a.id DESC".into()),
    };
    let dir = if direction.eq_ignore_ascii_case("asc") {
        "ASC"
    } else {
        "DESC"
    };
    let mut terms: Vec<_> = columns
        .iter()
        .map(|c| format!("{c} {dir} NULLS LAST"))
        .collect();
    terms.push(format!("a.id {dir}"));
    Ok(terms.join(", "))
}

pub struct Page {
    pub order: String,
    pub limit: i64,
    pub offset: i64,
    pub count: bool,
}

impl Page {
    pub fn new(order: String, limit: i64, offset: i64, count: bool) -> Self {
        Self {
            order,
            limit: limit.clamp(1, 200),
            offset: offset.max(0),
            count,
        }
    }
    pub fn fetch(&self) -> i64 {
        self.limit + i64::from(!self.count)
    }
    pub fn select(&self, region: &str, predicates: &[String]) -> String {
        format!(
            "{}FROM asset a WHERE {} ORDER BY {} LIMIT ? OFFSET ?",
            projection(region),
            predicates.join(" AND "),
            self.order
        )
    }
}

pub fn totals(work_key: &str, predicates: &[String]) -> String {
    format!(
        "SELECT count(*),COALESCE(sum(a.size),0),count(DISTINCT {work_key}) FROM asset a WHERE {}",
        predicates.join(" AND ")
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn directions_nulls_and_arbitrary_request_keys_do_not_inject_expressions() {
        for index in -2048i64..2048 {
            let key = format!("name ASC, {index};");
            assert_eq!(order(&key, "asc", "", 0), Ok("a.id DESC".into()));
            let order = order("seed", &key, &index.to_string(), 0).unwrap();
            assert_eq!(order, seeded(index.rem_euclid(99991)));
            let p = Page::new(order, index, -index, index % 2 == 0);
            assert!((1..=200).contains(&p.limit));
            assert!(p.offset >= 0 && p.fetch() <= 201);
            assert_eq!(p.fetch() - p.limit, i64::from(index % 2 != 0));
        }
        assert_eq!(
            order("name", "asc", "", 0).unwrap(),
            "a.name COLLATE NOCASE ASC NULLS LAST, a.id ASC"
        );
        assert!(order("seed", "", "-1 OR 1", 0).is_err());
    }
}
