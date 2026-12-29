//! Read local movie descriptions without network access or entity expansion.
use encoding_rs::{Encoding, UTF_16BE, UTF_16LE};
use roxmltree::{Document, Node, ParsingOptions};
use serde_json::json;
use std::{borrow::Cow, collections::HashSet};

pub const CURRENT: &str = "SELECT 1 FROM asset WHERE id=? AND path=? AND location=? AND code IS ? AND medium='video' AND disposal IS NULL";

const INVALID: &str = "invalid";
const UNSAFE: &str = "errors.libraryNfo.tooLargeOrEntities";

fn decode(raw: &[u8]) -> Result<Cow<'_, str>, &'static str> {
    let (encoding, start) = match raw {
        [0xff, 0xfe, ..] => (UTF_16LE, 2),
        [0xfe, 0xff, ..] => (UTF_16BE, 2),
        [b'<' | b' ' | b'\r' | b'\n' | b'\t', 0, ..] => (UTF_16LE, 0),
        [0, b'<' | b' ' | b'\r' | b'\n' | b'\t', ..] => (UTF_16BE, 0),
        _ => {
            let bytes = raw.strip_prefix(b"\xef\xbb\xbf").unwrap_or(raw);
            let head = bytes
                .strip_prefix(b"<?xml")
                .and_then(|rest| {
                    rest.windows(2)
                        .position(|p| p == b"?>")
                        .map(|end| &rest[..end])
                })
                .and_then(|decl| std::str::from_utf8(decl).ok());
            let label = head
                .and_then(|decl| decl.split_once("encoding"))
                .and_then(|(_, rest)| rest.trim_start().strip_prefix('='))
                .map(str::trim_start)
                .and_then(|s| {
                    let q = s.chars().next().filter(|q| matches!(q, '\'' | '"'))?;
                    s[1..].split_once(q).map(|(label, _)| label)
                })
                .unwrap_or("utf-8");
            if label.eq_ignore_ascii_case("iso-8859-1") || label.eq_ignore_ascii_case("latin1") {
                return Ok(Cow::Owned(bytes.iter().copied().map(char::from).collect()));
            }
            if label.eq_ignore_ascii_case("us-ascii") && !bytes.is_ascii() {
                return Err(INVALID);
            }
            (
                Encoding::for_label_no_replacement(label.as_bytes()).ok_or(INVALID)?,
                raw.len() - bytes.len(),
            )
        }
    };
    encoding
        .decode_without_bom_handling_and_without_replacement(&raw[start..])
        .ok_or(INVALID)
}

fn is_reference(s: &str) -> bool {
    if ["amp;", "lt;", "gt;", "apos;", "quot;"]
        .iter()
        .any(|r| s.starts_with(r))
    {
        return true;
    }
    let Some(digits) = s.strip_prefix('#') else {
        return false;
    };
    let (digits, hex) = digits
        .strip_prefix('x')
        .map_or((digits, false), |rest| (rest, true));
    let n = digits
        .bytes()
        .take_while(|b| {
            if hex {
                b.is_ascii_hexdigit()
            } else {
                b.is_ascii_digit()
            }
        })
        .count();
    n > 0 && digits.as_bytes().get(n) == Some(&b';')
}

// Repair only the bare ampersands accepted by the legacy reader. CDATA, comments
// and processing instructions keep their original contents and boundaries.
fn escaped(mut input: &str) -> String {
    let mut output = String::with_capacity(input.len());
    while let Some(index) = input.find(['<', '&']) {
        output.push_str(&input[..index]);
        input = &input[index..];
        let stop = [("<![CDATA[", "]]>"), ("<!--", "-->"), ("<?", "?>")]
            .into_iter()
            .find(|(start, _)| input.starts_with(start));
        if let Some((prefix, end)) = stop {
            let limit = input[prefix.len()..]
                .find(end)
                .map_or(input.len(), |i| i + prefix.len() + end.len());
            output.push_str(&input[..limit]);
            input = &input[limit..];
        } else {
            let ch = input.as_bytes()[0] as char;
            input = &input[1..];
            output.push(ch);
            if ch == '&' && !is_reference(input) {
                output.push_str("amp;");
            }
        }
    }
    output.push_str(input);
    output
}

fn named(n: Node<'_, '_>, key: &str) -> bool {
    n.is_element() && n.tag_name().namespace().is_none() && n.tag_name().name() == key
}

fn content(n: Node<'_, '_>) -> String {
    n.children()
        .take_while(|v| !v.is_element())
        .filter(Node::is_text)
        .filter_map(|v| v.text())
        .collect::<String>()
        .trim()
        .to_owned()
}

fn field(n: Node<'_, '_>, keys: &[&str]) -> String {
    keys.iter()
        .find_map(|key| {
            let value = match *key {
                "poster-thumb" => n
                    .children()
                    .find(|v| named(*v, "thumb") && v.attribute("aspect") == Some("poster")),
                _ => match key.split_once('/') {
                    Some((parent, child)) => n
                        .children()
                        .filter(|v| named(*v, parent))
                        .find_map(|v| v.children().find(|c| named(*c, child))),
                    None => n.children().find(|v| named(*v, key)),
                },
            }?;
            let s = content(value);
            (!s.is_empty()).then_some(s)
        })
        .unwrap_or_default()
}

pub struct Metadata {
    pub payload: String,
    pub identifiers: Vec<String>,
    pub generic: Vec<String>,
}

fn parse(input: &str) -> Result<Document<'_>, roxmltree::Error> {
    Document::parse_with_options(
        input,
        ParsingOptions {
            allow_dtd: false,
            nodes_limit: 131_072,
            ..Default::default()
        },
    )
}

pub fn document(raw: &[u8]) -> Result<Metadata, &'static str> {
    if raw.len() > 1_048_576 {
        return Err(UNSAFE);
    }
    let check: Vec<u8> = raw
        .iter()
        .filter(|&&v| v != 0)
        .map(u8::to_ascii_uppercase)
        .collect();
    if check.windows(9).any(|w| w == b"<!DOCTYPE") || check.windows(8).any(|w| w == b"<!ENTITY") {
        return Err(UNSAFE);
    }
    let input = decode(raw)?;
    let fixed;
    let doc = match parse(&input) {
        Ok(d) => d,
        Err(_) if input.contains('&') => {
            fixed = escaped(&input);
            parse(&fixed).map_err(|_| INVALID)?
        }
        Err(_) => return Err(INVALID),
    };
    let root = doc.root_element();
    if !["movie", "episodedetails", "musicvideo"]
        .iter()
        .any(|key| named(root, key))
    {
        return Err("errors.libraryNfo.notVideo");
    }
    let mut identifiers = vec![field(root, &["num"]), field(root, &["sorttitle"])];
    let mut generic = vec![field(root, &["id"])];
    for item in root.children().filter(|v| named(*v, "uniqueid")) {
        let value = content(item);
        if matches!(
            item.attribute("type")
                .unwrap_or("")
                .to_ascii_lowercase()
                .as_str(),
            "javboss" | "jav" | "javid" | "dvdid" | "num"
        ) {
            identifiers.push(value.clone());
        }
        generic.push(value);
    }
    let mut seen = HashSet::new();
    let mut genres = Vec::new();
    for key in ["genre", "tag"] {
        for value in root.children().filter(|v| named(*v, key)).map(content) {
            if !value.is_empty() && seen.insert(value.clone()) {
                genres.push(value);
            }
        }
    }
    let actors: Vec<_> = root
        .children()
        .filter(|v| named(*v, "actor"))
        .map(|n| json!({"japanese_name":field(n,&["name"])}))
        .collect();
    let payload = json!({
        "title":field(root,&["title","localtitle","name"]),
        "original_title":field(root,&["originaltitle"]), "maker":field(root,&["studio"]),
        "series":field(root,&["set/name","set","showtitle"]),
        "release_date":field(root,&["premiered","releasedate","aired"]),
        "director":field(root,&["director"]), "runtime":field(root,&["runtime"]),
        "actresses":actors,"genres":genres,"local_tags":genres,
        "nfo_kind":root.tag_name().name(),"source_generator":field(root,&["generator"]),
        "local_art":field(root,&["art/poster","poster-thumb","thumb"]),
    })
    .to_string();
    Ok(Metadata {
        payload,
        identifiers,
        generic,
    })
}

/// Names are case-folded by the directory owner. Only matching descriptions
/// cross the bridge. Never re-enumerate a remote folder per movie.
pub fn select(
    stem: &str,
    exact: bool,
    matches: Vec<String>,
    shared: bool,
    single: bool,
    numbered: bool,
) -> (Option<String>, Vec<String>) {
    let nfo = match (exact, matches.len(), shared) {
        (true, _, _) => Some(format!("{stem}.nfo")),
        (false, 1, _) => matches.into_iter().next(),
        (false, 0, true) => Some("movie.nfo".to_owned()),
        _ => None,
    };
    let mut names = vec![format!("{stem}-poster")];
    if !numbered {
        names.push(stem.to_owned());
    }
    if single {
        names.extend(["poster", "folder", "cover"].map(str::to_owned));
    }
    (nfo, names)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn repairs_only_unescaped_text() {
        let input =
            r#"<?x &?><movie><!-- & --><title>&#38; & &#x26; <![CDATA[&]]></title></movie>"#;
        let parsed = document(input.as_bytes()).unwrap();
        let value: serde_json::Value = serde_json::from_str(&parsed.payload).unwrap();
        assert_eq!(value["title"], "& & & &");
        assert!(document(b"<movie xmlns='other'/>").is_err());
        assert!(document(b"<movie><title>\xff</title></movie>").is_err());
        assert!(document(&vec![0; 1_048_577]).is_err());
        assert!(document(b"<!DOCTYPE movie><movie/>").is_err());
    }

    #[test]
    fn ambiguous_groups_do_not_inherit_movie_description() {
        for n in 0..5 {
            for exact in [true, false] {
                let (name, posters) = select("c", exact, vec!["x".into(); n], true, false, true);
                assert_eq!(
                    name.as_deref(),
                    if exact {
                        Some("c.nfo")
                    } else {
                        match n {
                            0 => Some("movie.nfo"),
                            1 => Some("x"),
                            _ => None,
                        }
                    }
                );
                assert_eq!(posters, ["c-poster"]);
            }
        }
    }
}
