//! Plain text subtitles use the existing WebVTT conventions, including partial and out-of-order cues.
use crate::encoding::decode;
use regex_automata::meta::Regex;
use std::sync::LazyLock;

pub const MAX_INPUT: usize = 4 << 20;
const TIME: &str = r"([0-9]{1,3}):([0-5][0-9]):([0-5][0-9])[,.]([0-9]{1,3})";
static TIMESTAMP: LazyLock<Regex> = LazyLock::new(|| Regex::new(TIME).unwrap());
static CUE: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(&format!(r"{TIME}\s*-->\s*{TIME}")).unwrap());
static STYLE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\{[^}]*\}").unwrap());
static FONT: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?i)</?font[^>]*>").unwrap());

fn without(text: &str, pattern: &Regex) -> String {
    let mut out = String::with_capacity(text.len());
    let mut previous = 0;
    for m in pattern.find_iter(text) {
        out.push_str(&text[previous..m.start()]);
        previous = m.end();
    }
    out.push_str(&text[previous..]);
    out
}

fn clean(text: &str) -> String {
    without(&without(text, &STYLE), &FONT).trim().to_owned()
}

fn time(line: &str, cap: &regex_automata::util::captures::Captures, first: usize) -> String {
    let field = |i| &line[cap.get_group(i).unwrap().range()];
    let hour: u16 = field(first).parse().unwrap();
    format!(
        "{hour:02}:{}:{}.{:0<3}",
        field(first + 1),
        field(first + 2),
        field(first + 3)
    )
}

fn subrip(text: &str) -> String {
    let mut out = String::from("WEBVTT\n\n");
    let mut caps = CUE.create_captures();
    let mut lines = text.trim().lines().peekable();
    let mut first = true;
    while let Some(mut head) = lines.find(|line| !line.trim().is_empty()) {
        let mut group = lines
            .by_ref()
            .take_while(|line| !line.trim().is_empty())
            .peekable();
        if head.trim().chars().all(|c| c.is_numeric())
            && group.peek().is_some_and(|line| line.contains("-->"))
        {
            head = group.next().unwrap();
        }
        CUE.captures(head, &mut caps);
        if !caps.is_match() {
            group.for_each(drop);
            continue;
        }
        if !first {
            out.push_str("\n\n");
        }
        first = false;
        out.push_str(&time(head, &caps, 1));
        out.push_str(" --> ");
        out.push_str(&time(head, &caps, 5));
        out.push('\n');
        for (i, line) in group.enumerate() {
            if i != 0 {
                out.push('\n');
            }
            out.push_str(&clean(line));
        }
    }
    if !first {
        out.push('\n');
    }
    out
}

fn ass_time(value: &str) -> Option<String> {
    let value = value.trim();
    let normalized;
    let line = if let Some((whole, fraction)) = value.rsplit_once('.') {
        normalized = format!(
            "{whole}.{:0<2}",
            fraction.chars().take(2).collect::<String>()
        );
        normalized.as_str()
    } else {
        value
    };
    let mut caps = TIMESTAMP.create_captures();
    TIMESTAMP.captures(line, &mut caps);
    caps.is_match().then(|| time(line, &caps, 1))
}

// Only three columns matter, even when a malformed Format line contains millions of commas.
#[derive(Default)]
struct Fields {
    count: usize,
    start: Option<usize>,
    end: Option<usize>,
    text: Option<usize>,
}

impl Fields {
    fn parse(format: &str) -> Self {
        let mut columns = Self::default();
        for (index, field) in format.split(',').map(str::trim).enumerate() {
            columns.count += 1;
            if field.eq_ignore_ascii_case("start") {
                columns.start = Some(index);
            } else if field.eq_ignore_ascii_case("end") {
                columns.end = Some(index);
            } else if field.eq_ignore_ascii_case("text") {
                columns.text = Some(index);
            }
        }
        columns
    }

    fn cue(&self, row: &str) -> Option<(String, String, String)> {
        let (start, end, body) = (self.start?, self.end?, self.text?);
        let mut parts = row.splitn(self.count, ',');
        let mut fields = ["", "", ""];
        for i in 0..self.count {
            let value = parts.next()?;
            if i == start {
                fields[0] = value;
            } else if i == end {
                fields[1] = value;
            } else if i == body {
                fields[2] = value;
            }
        }
        let start = ass_time(fields[0])?;
        let end = ass_time(fields[1])?;
        let body = clean(
            &fields[2]
                .replace("\\N", "\n")
                .replace("\\n", "\n")
                .replace("\\h", " "),
        );
        (!body.is_empty()).then_some((start, end, body))
    }
}

fn dialogue(text: &str) -> String {
    let mut events = false;
    let mut fields = Fields::default();
    let mut cues = Vec::new();
    for line in text.lines().map(str::trim) {
        if line.starts_with('[') && line.ends_with(']') {
            events = line.eq_ignore_ascii_case("[events]");
            continue;
        }
        if !events {
            continue;
        }
        let (key, rest) = line.split_once(':').unwrap_or((line, ""));
        if key.eq_ignore_ascii_case("format") {
            fields = Fields::parse(rest);
        } else if key.eq_ignore_ascii_case("dialogue")
            && let Some(cue) = fields.cue(rest)
        {
            cues.push(cue);
        }
    }
    cues.sort_unstable();
    let mut out = String::from("WEBVTT\n\n");
    for (index, (start, end, body)) in cues.into_iter().enumerate() {
        if index > 0 {
            out.push('\n');
        }
        out.push_str(&start);
        out.push_str(" --> ");
        out.push_str(&end);
        out.push('\n');
        out.push_str(&body);
        out.push('\n');
    }
    out
}

pub fn convert(bytes: &[u8], format: &str) -> Option<String> {
    let decoded = decode(bytes)?;
    let text = decoded.replace("\r\n", "\n").replace('\r', "\n");
    match format {
        "srt" => Some(subrip(&text)),
        "ssa" | "ass" => Some(dialogue(&text)),
        "vtt" => {
            let body = text.trim_start_matches('\u{feff}');
            Some(if body.trim_start().starts_with("WEBVTT") {
                if body.ends_with('\n') {
                    body.to_owned()
                } else {
                    format!("{body}\n")
                }
            } else {
                format!("WEBVTT\n\n{}", body.trim_start())
            })
        }
        _ => None,
    }
}
