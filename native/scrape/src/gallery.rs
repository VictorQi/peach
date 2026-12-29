//! Bind official sample photos to the requested release before choosing the first 30.
use crate::release;

const DMM: &str = "https://pics.dmm.co.jp/digital/video/";
const SMALL: &str = "https://awsimgsrc.dmm.co.jp/pics_dig/digital/video/";
const MGS: &str = "https://image.mgstage.com/images/";

fn path(input: &str) -> Option<&str> {
    if input.len() > 2048 || input.contains(['\\', '#']) || input.chars().any(char::is_control) {
        return None;
    }
    input.trim().split('?').next()
}

fn dmm(url: &str) -> Option<(&str, &str)> {
    let raw = path(url)?;
    let (cid, file) = raw
        .strip_prefix(DMM)
        .or_else(|| raw.strip_prefix(SMALL))?
        .split_once('/')?;
    if !(1..=80).contains(&cid.len())
        || !cid
            .bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_')
    {
        return None;
    }
    let suffix = file.strip_prefix(cid)?.strip_suffix(".jpg")?;
    let n = suffix
        .strip_prefix("jp-")
        .or_else(|| suffix.strip_prefix('-'))?;
    ((1..=6).contains(&n.len())
        && n.bytes().all(|b| b.is_ascii_digit())
        && n.bytes().any(|b| b != b'0'))
    .then_some((cid, n))
}

pub fn original(url: &str) -> Option<String> {
    let (cid, number) = dmm(url)?;
    Some(format!("{DMM}{cid}/{cid}jp-{number}.jpg"))
}

fn mgs(code: &str, url: &str) -> Option<String> {
    let (prefix, serial) = code.split_once('-')?;
    let normalized = path(url)?;
    let (folder, file) = normalized.strip_prefix(MGS)?.rsplit_once('/')?;
    let parts: Vec<_> = folder.split('/').take(13).collect();
    if parts.len() > 12
        || parts.iter().any(|value| {
            !(1..=80).contains(&value.len())
                || !value
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_'))
        })
    {
        return None;
    }
    if let [.., label, id] = parts.as_slice()
        && (!label.eq_ignore_ascii_case(prefix) || !id.eq_ignore_ascii_case(serial))
    {
        return None;
    }
    let (position, identity) = file
        .strip_prefix("cap_e_")?
        .strip_suffix(".jpg")?
        .split_once('_')?;
    ((1..=6).contains(&position.len())
        && position.bytes().all(|b| b.is_ascii_digit())
        && identity.eq_ignore_ascii_case(code))
    .then(|| normalized.to_owned())
}

/// An unknown DMM serial layout is checked by the host's special-label rules.
pub fn candidate(
    code: &str,
    site: &str,
    url: &str,
    expected: Option<&str>,
) -> Option<(String, Option<String>)> {
    match site {
        "mgstage" => mgs(code, url).map(|value| (value, None)),
        "dmm" | "r18dev" => {
            let (cid, n) = dmm(url)?;
            if expected.is_some_and(|key| key != cid) {
                return None;
            }
            let original = format!("{DMM}{cid}/{cid}jp-{n}.jpg");
            match release::content(code, cid) {
                Some(true) => Some((original, None)),
                Some(false) => None,
                None => Some((original, Some(cid.to_owned()))),
            }
        }
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn samples_check_issuer_exact_product_and_position_before_being_counted() {
        for n in 1..=1024 {
            let url = format!("{SMALL}pchx00701/pchx00701-{n}.jpg?small=1");
            let (value, fallback) = candidate("PCHX-701", "dmm", &url, None).unwrap();
            assert_eq!(value, format!("{DMM}pchx00701/pchx00701jp-{n}.jpg"));
            assert!(fallback.is_none());
            assert!(candidate("PCHX-702", "dmm", &url, None).is_none());
            assert!(candidate("PCHX-701", "r18dev", &url, Some("1pchx00701")).is_none());
            assert!(candidate("PCHX-701", "dmm", &value.replacen("701", "702", 1), None).is_none());
        }
        for index in ["0", "000", "1000000", "-1", "x"] {
            assert!(
                candidate(
                    "PCHX-701",
                    "dmm",
                    &format!("{DMM}pchx00701/pchx00701jp-{index}.jpg"),
                    None
                )
                .is_none()
            );
        }
    }

    #[test]
    fn mgs_folder_and_file_identify_the_same_product() {
        let good = format!("{MGS}brand/300mium/1000/cap_e_0_300mium-1000.jpg");
        assert_eq!(
            candidate("300MIUM-1000", "mgstage", &good, None),
            Some((good.clone(), None))
        );
        for wrong in [
            good.replacen("1000", "1001", 1),
            good.replace("1000.jpg", "1002.jpg"),
            good.replace("300mium/", "other/"),
            good.replace("cap_e", "pb_e"),
        ] {
            assert!(candidate("300MIUM-1000", "mgstage", &wrong, None).is_none());
        }
    }
}
