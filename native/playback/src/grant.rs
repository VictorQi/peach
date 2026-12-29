//! Scope the existing six-hour external link to one host process, origin and asset.
use hmac::{Hmac, KeyInit, Mac};
use sha2::Sha256;

pub const LIFETIME: u64 = 6 * 60 * 60;

fn mac(key: &[u8], id: i64, expires: u64, origin: &str) -> Hmac<Sha256> {
    let mut tag = Hmac::<Sha256>::new_from_slice(key).expect("HMAC accepts variable length keys");
    tag.update(format!("{id}.{expires}.{origin}").as_bytes());
    tag
}

pub fn issue(key: &[u8], id: i64, origin: &str, now: u64) -> Option<String> {
    let expires = now.checked_add(LIFETIME)?;
    let signature = mac(key, id, expires, origin).finalize().into_bytes();
    use std::fmt::Write;
    let mut ticket = format!("{expires}.");
    for byte in signature {
        write!(&mut ticket, "{byte:02x}").ok()?;
    }
    Some(ticket)
}

pub fn valid(key: &[u8], id: i64, origin: &str, ticket: &str, now: f64) -> bool {
    if ticket.len() > 85 || !now.is_finite() || now < 0. {
        return false;
    }
    let Some((stamp, hex)) = ticket.split_once('.') else {
        return false;
    };
    let Ok(expires) = stamp.parse::<u64>() else {
        return false;
    };
    if stamp != expires.to_string()
        || (expires as f64) <= now
        || expires as f64 > now + LIFETIME as f64
        || hex.len() != 64
        || !hex
            .bytes()
            .all(|c| c.is_ascii_hexdigit() && !c.is_ascii_uppercase())
    {
        return false;
    }
    let mut tag = [0; 32];
    for (i, byte) in tag.iter_mut().enumerate() {
        let start = i * 2;
        let Ok(parsed) = u8::from_str_radix(&hex[start..start + 2], 16) else {
            return false;
        };
        *byte = parsed;
    }
    mac(key, id, expires, origin).verify_slice(&tag).is_ok()
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn generated_grants_keep_instance_origin_id_and_time_together() {
        for id in 1..512 {
            let now = 1_900_000_000 + id as u64;
            let origin = format!("https://library-{id}.test");
            let ticket = issue(b"test instance", id, &origin, now).unwrap();
            assert!(valid(b"test instance", id, &origin, &ticket, now as f64));
            assert!(!valid(
                b"test instance",
                id,
                &origin,
                &ticket,
                (now + LIFETIME) as f64
            ));
            assert!(!valid(b"new instance", id, &origin, &ticket, now as f64));
            assert!(!valid(
                b"test instance",
                id + 1,
                &origin,
                &ticket,
                now as f64
            ));
            assert!(!valid(b"test instance", id, "", &ticket, now as f64));
        }
    }
}
