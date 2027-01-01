//! 页面装配和静态资源协商。宿主在授权之后才提供模板、公开上下文和文件元数据。
#![forbid(unsafe_code)]

use std::fmt::Write;

pub fn editor(available: bool, local: bool) -> u16 {
    match (available, local) {
        (false, _) => 404,
        (true, false) => 403,
        (true, true) => 200,
    }
}

/// 键名固定。原始 JSON 只作为数据注入，页面内容中的尖括号不能结束脚本标签。
pub fn shell(template: &str, runtime: &str, entity: Option<&str>, editing: bool) -> String {
    let mut scripts = String::new();
    for (name, data) in [
        ("peach-client-runtime", Some(runtime)),
        ("peach-entity-shape", entity),
    ] {
        if let Some(json) = data {
            let payload = json.replace('<', "\\u003c");
            write!(
                scripts,
                r#"<script type="application/json" id="{name}">{payload}</script>"#
            )
            .expect("writing to a string");
        }
    }
    let mut html = template.to_owned();
    html.insert_str(template.find("</head>").unwrap_or(template.len()), &scripts);
    if editing {
        html = html.replacen("<body", r#"<body data-peach-copy-mode="source""#, 1);
        html = html.replace(
            "</body>",
            concat!(
                r#"<script src="/dev/copy-editor-core.js" defer></script>"#,
                r#"<script src="/dev/copy-editor.js" defer></script></body>"#,
            ),
        );
    }
    html
}

/// 只有主包的带哈希分块可以长期缓存，固定入口每次复验。
pub fn bundle(name: &str) -> Option<(&'static str, bool)> {
    match name {
        "peach-app.css" | "peach-pages.css" => Some(("text/css", false)),
        "peach-app.js" | "peach-pages.js" => Some(("text/javascript", false)),
        _ => {
            let key = name.strip_prefix("peach-app.")?.strip_suffix(".js")?;
            (!key.is_empty()
                && key
                    .bytes()
                    .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'-' | b'_')))
            .then_some(("text/javascript", true))
        }
    }
}

pub fn accepts_gzip(header: &str) -> bool {
    let mut wildcard = false;
    for token in header.split(',') {
        let mut fields = token.split(';').map(str::trim);
        let name = fields.next().unwrap_or_default();
        let explicit = name.eq_ignore_ascii_case("gzip");
        if !explicit && name != "*" {
            continue;
        }
        let accepted = fields
            .find_map(|field| {
                let (key, value) = field.split_once('=')?;
                key.trim().eq_ignore_ascii_case("q").then(|| {
                    value
                        .trim()
                        .parse::<f64>()
                        .is_ok_and(|q| q > 0.0 && q <= 1.0)
                })
            })
            .unwrap_or(true);
        if explicit {
            return accepted;
        }
        wildcard = accepted;
    }
    wildcard
}

pub fn asset(
    modified: i128,
    size: u64,
    compressible: bool,
    encoding: &str,
    immutable: bool,
) -> (bool, String, &'static str) {
    let compressed = compressible && size >= 500 && accepts_gzip(encoding);
    let suffix = if compressed { "-gz" } else { "" };
    let etag = format!(r#""peach-{modified:x}-{size:x}{suffix}""#);
    let cache = if immutable {
        "private, max-age=31536000, immutable"
    } else {
        "no-cache"
    };
    (compressed, etag, cache)
}

pub fn redirect(source: &str, destination: Option<&str>, query: &str) -> Option<String> {
    let target = match source {
        "/activity" => "/tasks",
        "/scraping" => "/sources",
        "/configuration" => "/settings/library",
        "/follow-manage" => "/subscriptions",
        "/diagnostics" => "/settings/diagnostics",
        _ => destination?,
    };
    let mut location = target.to_owned();
    if !query.is_empty() {
        location.push('?');
        location.push_str(query);
    }
    Some(location)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn shell_preserves_text_and_only_injects_fixed_keys() {
        let page = shell(
            "<head></head><body></body>",
            "{}",
            Some(r#""</script>测试""#),
            false,
        );
        assert!(page.contains(r#""\u003c/script>测试""#));
        assert_eq!(page.matches("</script>").count(), 2);
        assert!(!page.contains("copy-editor"));
        assert_eq!(editor(false, true), 404);
        assert_eq!(editor(true, false), 403);
        assert!(shell("<body></body>", "{}", None, true).contains("copy-editor-core.js"));
    }

    #[test]
    fn cache_keys_distinguish_file_versions_and_encodings() {
        let plain = asset(23, 520, true, "*;q=1, gzip;q=0", false);
        let compressed = asset(23, 520, true, "br, GZip; q=0.5", false);
        assert!(!plain.0);
        assert!(compressed.0);
        assert_ne!(plain.1, compressed.1);
        assert_ne!(plain.1, asset(24, 520, true, "identity", false).1);
        assert!(!asset(23, 499, true, "gzip", false).0);
        assert!(!asset(23, 520, false, "*", true).0);
        assert!(!accepts_gzip("gzip;q=bad, *"));
    }

    #[test]
    fn only_registered_entries_and_named_chunks_are_served() {
        assert_eq!(
            bundle("peach-app.A01_z-.js"),
            Some(("text/javascript", true))
        );
        assert_eq!(bundle("peach-pages.css"), Some(("text/css", false)));
        for file in [
            "peach-app..js",
            "peach-app.a/b.js",
            "peach-app.js.map",
            "peach-pages.a.js",
        ] {
            assert!(bundle(file).is_none());
        }
    }

    #[test]
    fn old_locations_retain_duplicate_and_encoded_parameters() {
        assert_eq!(
            redirect("/configuration", None, "a=1&a=%23").as_deref(),
            Some("/settings/library?a=1&a=%23")
        );
        assert_eq!(redirect("/unknown", None, ""), None);
    }
}
