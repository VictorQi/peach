//! File organization uses the approved catalog values and the existing ledger path spelling.
use std::collections::{BTreeSet, HashMap};

pub const UPDATE: &str =
    "UPDATE asset SET path=?,name=? WHERE id=? AND path=? AND disposal IS NULL";

#[derive(Debug, Default, PartialEq)]
pub struct Render {
    pub template: String,
    pub text: String,
    pub missing: BTreeSet<String>,
}

#[derive(Debug, PartialEq)]
pub struct TemplateError(pub &'static str, pub String);

fn error(code: &'static str) -> TemplateError {
    TemplateError(code, String::new())
}

#[derive(Default)]
struct Group {
    text: String,
    missing: bool,
}

/// Field values have already been normalized as single components by the host's
/// Unicode rules. A missing field suppresses only its immediate optional group.
pub fn render(
    template: &str,
    directory: bool,
    fields: &HashMap<String, String>,
) -> Result<Render, TemplateError> {
    if template.chars().count() > 300 {
        return Err(error("tooLong"));
    }
    let mut rendered = Render::default();
    let mut stack = Vec::<Group>::new();
    let mut current = Group::default();
    let mut chars = template.chars().peekable();
    while let Some(ch) = chars.next() {
        if matches!(ch, '{' | '}' | '[' | ']') && chars.peek() == Some(&ch) {
            chars.next();
            current.text.push(ch);
            continue;
        }
        match ch {
            '{' => {
                let mut name = String::new();
                loop {
                    match chars.next() {
                        Some('}') => break,
                        Some(c) => name.push(c),
                        None => return Err(error("unclosedPlaceholder")),
                    }
                }
                let key = match name.trim() {
                    "number" => "code",
                    key => key,
                };
                let value = fields
                    .get(key)
                    .ok_or_else(|| TemplateError("unknownPlaceholder", key.to_owned()))?;
                if value.is_empty() {
                    current.missing = true;
                    if stack.is_empty() {
                        rendered.missing.insert(key.to_owned());
                    }
                }
                current.text.push_str(value);
            }
            '[' => stack.push(std::mem::take(&mut current)),
            ']' => {
                let mut parent = stack.pop().ok_or_else(|| error("unopenedGroup"))?;
                if !current.missing {
                    parent.text.push_str(&current.text);
                }
                current = parent;
            }
            '\\' => current.text.push('/'),
            c => current.text.push(c),
        }
    }
    if !stack.is_empty() {
        return Err(error("unclosedGroup"));
    }
    let normalized = template.replace('\\', "/");
    if normalized.starts_with("//") || normalized.chars().nth(1) == Some(':') {
        return Err(error("driveLetter"));
    }
    if normalized.starts_with('/') {
        return Err(error("leadingSeparator"));
    }
    if !directory && normalized.contains('/') {
        return Err(error("separatorInFilename"));
    }
    for part in normalized.split('/') {
        match part.trim() {
            "." | ".." => return Err(error("dotSegment")),
            "" if directory && !normalized.is_empty() => return Err(error("emptyLevel")),
            _ => {}
        }
    }
    rendered.template = normalized;
    rendered.text = current.text;
    Ok(rendered)
}

pub enum Candidate {
    Outside,
    Offline,
    Missing,
    Target {
        path: String,
        folded: String,
        same_drive: bool,
        same_directory: bool,
    },
}

pub struct File {
    pub id: i64,
    pub source: String,
    pub folded: String,
    pub candidate: Candidate,
}

#[derive(Debug, PartialEq)]
pub enum Action {
    Unchanged,
    Rename,
    Move,
    Skip(&'static str),
}

#[derive(Debug)]
pub struct Row {
    pub id: i64,
    pub source: String,
    pub target: String,
    pub action: Action,
}

/// Resolve claims in ledger order. A skipped file retains its old name.
pub fn plan(files: Vec<File>, mut claimed: HashMap<String, i64>, max_path: usize) -> Vec<Row> {
    files
        .into_iter()
        .map(|file| {
            let mut target = String::new();
            let action = match file.candidate {
                Candidate::Offline => Action::Skip("offline"),
                Candidate::Outside => Action::Skip("outsideRoot"),
                Candidate::Missing => Action::Skip("missingField"),
                Candidate::Target {
                    path,
                    folded,
                    same_drive,
                    same_directory,
                } => {
                    target = path;
                    if target == file.source {
                        Action::Unchanged
                    } else if !same_drive {
                        Action::Skip("crossVolume")
                    } else if target.chars().count() > max_path {
                        Action::Skip("tooLong")
                    } else if claimed.get(&folded).is_some_and(|&id| id != file.id) {
                        Action::Skip("targetExists")
                    } else {
                        claimed.remove(&file.folded);
                        claimed.insert(folded, file.id);
                        if same_directory {
                            Action::Rename
                        } else {
                            Action::Move
                        }
                    }
                }
            };
            Row {
                id: file.id,
                source: file.source,
                target,
                action,
            }
        })
        .collect()
}

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Ledger {
    Source,
    Target,
    Changed,
}

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Evidence {
    Missing,
    Same,
    Other,
    Unstamped,
}

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Step {
    RecordIntent,
    Rename,
    Commit,
    Complete,
    Missing,
    Changed,
    Unverified,
}

/// Commit a previously interrupted move only if its destination can be
/// identified. Never turn a foreign file at the same path into a successful retry.
pub fn settle(ledger: Ledger, pending: bool, source: Evidence, target: Evidence) -> Step {
    match ledger {
        Ledger::Changed => Step::Changed,
        Ledger::Target => match target {
            Evidence::Same | Evidence::Unstamped => Step::Complete,
            Evidence::Other => Step::Unverified,
            Evidence::Missing => Step::Changed,
        },
        Ledger::Source => match source {
            Evidence::Other => Step::Unverified,
            Evidence::Missing if !pending => Step::Missing,
            Evidence::Missing if target == Evidence::Same => Step::Commit,
            Evidence::Missing => Step::Unverified,
            Evidence::Same | Evidence::Unstamped if pending => Step::Rename,
            Evidence::Same | Evidence::Unstamped => Step::RecordIntent,
        },
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_interrupted_move_requires_matching_destination_evidence() {
        use Evidence::*;
        for target in [Missing, Same, Other, Unstamped] {
            for source in [Missing, Same, Other, Unstamped] {
                for pending in [false, true] {
                    assert_eq!(
                        settle(Ledger::Changed, pending, source, target),
                        Step::Changed
                    );
                    let step = settle(Ledger::Source, pending, source, target);
                    assert_eq!(
                        step == Step::Commit,
                        pending && source == Missing && target == Same
                    );
                    if source == Other {
                        assert_eq!(step, Step::Unverified);
                    }
                    if target == Other {
                        assert_eq!(
                            settle(Ledger::Target, pending, source, target),
                            Step::Unverified
                        );
                    }
                }
            }
        }
    }

    #[test]
    fn optional_groups_and_escaping_are_bounded() {
        let fields = HashMap::from([
            ("code".into(), "A-1".into()),
            ("title".into(), String::new()),
        ]);
        assert_eq!(
            render("{number}[ {title}][[ok]]", false, &fields)
                .unwrap()
                .text,
            "A-1[ok]"
        );
        for i in 0..=320 {
            let input = "[x".repeat(i);
            if i > 0 {
                assert!(render(&input, true, &fields).is_err());
            }
            if i <= 100 {
                assert_eq!(
                    render(&"[x]".repeat(i), false, &fields).unwrap().text,
                    "x".repeat(i)
                );
            }
        }
    }

    #[test]
    fn only_a_committed_claim_can_free_a_previous_name() {
        let file = |id: i64, target: &str| File {
            id,
            source: id.to_string(),
            folded: id.to_string(),
            candidate: Candidate::Target {
                path: target.into(),
                folded: target.into(),
                same_drive: true,
                same_directory: false,
            },
        };
        let rows = plan(
            vec![file(1, "2"), file(2, "0"), file(3, "2"), file(4, "1")],
            (1..=4).map(|i| (i.to_string(), i)).collect(),
            240,
        );
        assert_eq!(rows[0].action, Action::Skip("targetExists"));
        assert_eq!(rows[1].action, Action::Move);
        assert_eq!(rows[2].action, Action::Move);
        assert_eq!(rows[3].action, Action::Skip("targetExists"));
    }
}
