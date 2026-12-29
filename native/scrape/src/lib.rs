#![forbid(unsafe_code)]
//! Source order, collection limits and gallery writes. No credentials or I/O.
pub mod catalog;
pub mod release;
use std::collections::HashSet;

/// Only presence flags cross the host boundary. No stored account material is passed in.
pub struct PublicSource {
    pub network: &'static str,
    pub browser_login: bool,
    pub cookie_saved: bool,
    pub key_saved: Option<bool>,
    pub until: Option<f64>,
}

pub fn public_source(
    name: &str,
    direct: bool,
    cookie: bool,
    key: Option<bool>,
    until: f64,
) -> PublicSource {
    PublicSource {
        network: if direct { "direct" } else { "peach" },
        browser_login: name == "fc2cmadb",
        cookie_saved: cookie,
        key_saved: key,
        until: (until > 0.0).then_some(until),
    }
}

pub const MEMBER: &str = "SELECT 1 FROM asset WHERE code=? LIMIT 1";

pub fn refresh(complete: bool, latest: f64, now: f64) -> bool {
    complete && latest > 0.0 && now - latest >= 86400.0
}

/// A source in the field-specific priority list takes precedence over normal
/// tiers. The presentation rank and the evidence rank have separate contracts.
pub fn ranks(
    name: &str,
    tier: i32,
    order: &[&str],
    priority: &[&str],
    prefer_tags: bool,
) -> (i32, usize, i32) {
    let index = order.iter().position(|v| *v == name).unwrap_or(order.len());
    let local = name == "local_nfo";
    let preferred = prefer_tags && name == "javdb";
    let rank = if prefer_tags && local {
        -1
    } else if preferred {
        0
    } else {
        index as i32 + 1
    };
    if local {
        (-2, 0, rank)
    } else if preferred {
        (-1, 0, rank)
    } else if let Some(pos) = priority.iter().position(|v| *v == name) {
        (-1, pos, rank)
    } else {
        (tier, index, rank)
    }
}

pub fn source_order(rows: &[(i32, f64, String)]) -> Vec<usize> {
    let mut indexes: Vec<_> = (0..rows.len()).collect();
    indexes.sort_by(|&i, &j| {
        let (a, b) = (&rows[i], &rows[j]);
        a.0.cmp(&b.0)
            .then_with(|| b.1.total_cmp(&a.1))
            .then_with(|| a.2.cmp(&b.2))
    });
    indexes
}

pub fn plan(
    chain: &[&str],
    makers: &[&str],
    claimed: &[&str],
    onepondo: bool,
    groups: &[(&str, Vec<&str>)],
) -> (Vec<String>, Vec<String>) {
    let mut sources = Vec::new();
    let mut stages = Vec::new();
    for &source in chain {
        if (source == "1pondo" && !onepondo)
            || (makers.contains(&source) && !claimed.contains(&source))
            || (source == "makers" && !claimed.is_empty())
        {
            continue;
        }
        sources.push(source.to_owned());
        let stage = groups
            .iter()
            .find(|(_, members)| members.contains(&source))
            .map_or(source, |(name, _)| *name);
        if !stages.iter().any(|name| name == stage) {
            stages.push(stage.to_owned());
        }
    }
    (sources, stages)
}

#[derive(Debug, Eq, PartialEq)]
pub enum Budget {
    Ready,
    Requests,
    Seconds,
    Bytes,
}

pub fn budget(requests: u64, used: u64, limits: (u64, u64), time_left: Option<f64>) -> Budget {
    if limits.0 > 0 && requests >= limits.0 {
        Budget::Requests
    } else if time_left.is_some_and(|n| n <= 0.0) {
        Budget::Seconds
    } else if limits.1 > 0 && used >= limits.1 {
        Budget::Bytes
    } else {
        Budget::Ready
    }
}

/// 403 increases the count. A 429 does not. Never exponentiate an untrusted
/// count from a persisted cooldown file.
pub fn cooldown(now: f64, blocks: u32, first: u64, cap: u64, retry: Option<f64>) -> (f64, u32) {
    match retry {
        Some(seconds) => (now + seconds.max(0.0), blocks),
        None => {
            let delay = first.saturating_mul(1u64.checked_shl(blocks).unwrap_or(u64::MAX));
            (now + delay.min(cap) as f64, blocks.saturating_add(1))
        }
    }
}

pub enum Redirect {
    Reject(&'static str),
    Follow { strip: Vec<usize>, get: bool },
}

pub fn redirect(
    https: bool,
    allowed: bool,
    cross_origin: bool,
    status: u16,
    headers: &[&str],
) -> Redirect {
    if !https {
        return Redirect::Reject("errors.scrapingAccess.redirectNotHttps");
    }
    if !allowed {
        return Redirect::Reject("errors.scrapingAccess.redirectOutsideSource");
    }
    let strip = headers
        .iter()
        .enumerate()
        .filter_map(|(i, name)| {
            (cross_origin
                && [
                    "cookie",
                    "authorization",
                    "host",
                    "apikey",
                    "proxy-authorization",
                ]
                .iter()
                .any(|key| name.eq_ignore_ascii_case(key)))
            .then_some(i)
        })
        .collect();
    Redirect::Follow {
        strip,
        get: status == 303,
    }
}

pub fn retries(rows: Vec<(String, String, String)>) -> Vec<String> {
    let mut seen = HashSet::new();
    rows.into_iter()
        .filter_map(|(target, outcome, reason)| {
            ((outcome == "network" || (outcome == "http" && reason != "rate_limited"))
                && seen.insert(target.clone()))
            .then_some(target)
        })
        .collect()
}

pub fn improves(quality: i32, pixels: i64, previous: i32, area: i64) -> bool {
    quality > previous || pixels > area
}

pub fn cover_order(values: &[(i32, bool, i64)]) -> Vec<usize> {
    use std::cmp::Reverse;
    let mut ids: Vec<_> = (0..values.len()).collect();
    ids.sort_by_key(|&i| {
        let (role, dvd, pixels) = values[i];
        Reverse((role > 0, dvd, pixels, role))
    });
    ids
}

#[derive(Clone, Copy)]
pub struct Cover {
    pub width: u32,
    pub height: u32,
    pub preview: bool,
    pub dvd: bool,
    pub legible: bool,
}
impl Cover {
    fn portrait(self) -> bool {
        self.width < self.height
    }
    fn area(self) -> u64 {
        u64::from(self.width) * u64::from(self.height)
    }
}

pub fn preferred(new: Cover, old: Option<Cover>, panels: Option<bool>) -> bool {
    if new.dvd && !new.legible {
        return false;
    }
    let Some(old) = old else { return true };
    if new.preview && !old.preview {
        return false;
    }
    if let Some(prefer) = panels {
        return prefer;
    }
    if new.portrait() != old.portrait() {
        return !new.portrait();
    }
    if !new.preview && old.preview {
        return true;
    }
    if old.dvd && !old.legible {
        return true;
    }
    if new.dvd != old.dvd {
        return new.dvd;
    }
    new.area() > old.area()
}

/// Rewrite only the two documented thumbnail shapes. The host validates
/// the destination against the live provider registry before use.
pub fn original(url: &str) -> Option<String> {
    let rest = url
        .strip_prefix("https://pics.dmm.co.jp/digital/video/")
        .or_else(|| url.strip_prefix("https://awsimgsrc.dmm.co.jp/pics_dig/digital/video/"))?;
    let (cid, name) = rest.split_once('/')?;
    if cid.is_empty()
        || !cid
            .bytes()
            .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == b'_')
    {
        return None;
    }
    let tail = name.strip_prefix(cid)?;
    let position = tail
        .strip_prefix("jp-")
        .or_else(|| tail.strip_prefix('-'))?
        .split('?')
        .next()?
        .strip_suffix(".jpg")?;
    if position.is_empty() || !position.bytes().all(|c| c.is_ascii_digit()) {
        return None;
    }
    Some(format!(
        "https://pics.dmm.co.jp/digital/video/{cid}/{cid}jp-{position}.jpg"
    ))
}

// One SQLite statement protects both the fill-only guard and the entire batch.
// The original writer still controls the transaction, backup and rollback.
pub const LAND: &str = "INSERT INTO code_sample_image(code,position,url,site,source,fetched_at)
 SELECT ?1,CAST(key AS INTEGER)+1,value,?2,?3,?4 FROM json_each(?5)
 WHERE NOT EXISTS(SELECT 1 FROM code_sample_image WHERE code=?1) ORDER BY CAST(key AS INTEGER)";
pub const SAMPLES: &str = "SELECT position,url,site FROM code_sample_image
 WHERE code=? AND position>0 ORDER BY position LIMIT ?";

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn budget_and_backoff_are_bounded_even_for_corrupt_counts() {
        assert_eq!(budget(1, 2, (1, 1), Some(0.0)), Budget::Requests);
        assert_eq!(budget(1, 2, (2, 1), Some(0.0)), Budget::Seconds);
        assert_eq!(budget(1, 2, (2, 1), None), Budget::Bytes);
        assert_eq!(budget(1, 2, (0, 0), None), Budget::Ready);
        for n in [0, 1, 5, 100, u32::MAX] {
            let (when, _) = cooldown(1.0, n, 900, 86400, None);
            assert!((901.0..=86401.0).contains(&when));
            assert_eq!(cooldown(1.0, n, 900, 86400, Some(30.0)), (31.0, n));
        }
    }

    #[test]
    fn strict_origin_and_gallery_identity() {
        assert!(matches!(
            redirect(false, true, false, 302, &[]),
            Redirect::Reject(_)
        ));
        assert!(matches!(
            redirect(true, false, true, 307, &[]),
            Redirect::Reject(_)
        ));
        assert!(
            matches!(redirect(true,true,true,303,&["accept","HOST","cookie"]),
                 Redirect::Follow{strip,get:true} if strip==[1,2])
        );
        for n in 1..=256 {
            let start = "https://pics.dmm.co.jp/digital/video/test/";
            let normalized = format!("{start}testjp-{n}.jpg");
            assert_eq!(
                original(&format!("{start}test-{n}.jpg?small")),
                Some(normalized)
            );
            assert_eq!(original(&format!("{start}other-{n}.jpg")), None);
        }
    }
}
