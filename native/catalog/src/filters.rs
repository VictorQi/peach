use std::collections::{BTreeSet, HashMap};

const AGENCY: &str = "EXISTS(SELECT 1 FROM asset_entity ae \
    JOIN entity_membership m ON m.member_id=ae.entity_id \
    JOIN entity agency ON agency.id=m.agency_id \
    WHERE ae.asset_id=a.id AND agency.kind='agency' \
    AND (agency.canonical_name LIKE ? OR EXISTS(SELECT 1 FROM entity_alias al \
    WHERE al.entity_id=agency.id AND al.alias LIKE ?)))";

const LIKE: &str = "(a.name LIKE ? OR a.catalog_title LIKE ? OR a.original_title LIKE ? \
    OR a.code LIKE ? OR EXISTS(\
    SELECT 1 FROM asset_entity ae JOIN entity e ON e.id=ae.entity_id \
    WHERE ae.asset_id=a.id AND e.kind IN \
    ('creator','performer','studio','series','tag') \
    AND (e.canonical_name LIKE ? \
    OR EXISTS(SELECT 1 FROM entity_alias al WHERE al.entity_id=e.id \
    AND al.alias LIKE ?) \
    OR EXISTS(SELECT 1 FROM entity_search_term st WHERE st.entity_id=e.id \
    AND st.term LIKE ?))))";
const MATCH: &str = "a.id IN (SELECT asset_id FROM asset_search WHERE asset_search MATCH ?)";
pub const BAD_VALUES: &str = "api.catalog.invalidColumnFilters";
pub const BAD_YEAR: &str = "api.catalog.invalidReleaseYear";

pub fn state(value: &str) -> Option<&'static str> {
    Some(match value {
        "fresh" => "((a.play_count IS NULL OR a.play_count=0) AND a.feedback IS NULL)",
        "played" => "(a.play_count > 0)",
        "liked" => {
            "(EXISTS(SELECT 1 FROM asset_preference p WHERE p.asset_id=a.id \
                    AND p.profile_id='local-default' AND p.liked=1))"
        }
        "dislike" => "(a.feedback='dislike')",
        "seen" => "(a.feedback='seen')",
        "flagged" => {
            "(COALESCE(a.o_count,0)>0 OR EXISTS(SELECT 1 FROM asset_preference p \
                     WHERE p.asset_id=a.id AND p.profile_id='local-default' AND p.liked=1))"
        }
        "later" => {
            "(EXISTS(SELECT 1 FROM watch_queue w WHERE w.asset_id=a.id \
                   AND w.profile_id='local-default'))"
        }
        _ => return None,
    })
}

pub fn choices(raw: &str) -> Result<Vec<&str>, &'static str> {
    let mut values = Vec::new();
    for value in raw
        .split([',', '，'])
        .map(str::trim)
        .filter(|x| !x.is_empty())
    {
        if value.chars().take(101).count() > 100 {
            return Err(BAD_VALUES);
        }
        if !values.contains(&value) {
            if values.len() == 50 {
                return Err(BAD_VALUES);
            }
            values.push(value);
        }
    }
    if values.is_empty() {
        return Err(BAD_VALUES);
    }
    Ok(values)
}

fn either(mut clauses: Vec<String>) -> String {
    if clauses.len() == 1 {
        clauses.pop().unwrap()
    } else {
        format!("({})", clauses.join(" OR "))
    }
}

#[derive(Debug, PartialEq)]
pub enum Value {
    Text(String),
    Seconds(f64),
}

#[derive(Default)]
pub struct Filter {
    pub clauses: Vec<String>,
    pub bindings: Vec<Value>,
}

pub type Args = HashMap<String, String>;

fn arg<'a>(args: &'a Args, key: &str) -> &'a str {
    args.get(key).map_or("", String::as_str)
}

fn values<'a>(args: &'a Args, key: &str) -> Result<Vec<&'a str>, &'static str> {
    let raw = arg(args, &format!("{key}_any"));
    if !raw.is_empty() {
        return choices(raw);
    }
    let value = arg(args, key);
    Ok(if value.is_empty() {
        vec![]
    } else {
        vec![value]
    })
}

// Canonical spelling, region aliases and shared ledger expressions still come
// from the host's vocabulary. The request cannot supply SQL fragments.
pub struct Vocabulary<'a> {
    pub region: &'a str,
    pub year: &'a str,
    pub jav: &'a str,
    pub portrait: &'a str,
}

impl Filter {
    fn text(&mut self, clause: &str, value: &str) {
        self.clauses.push(clause.into());
        self.bindings.push(Value::Text(value.into()));
    }

    fn include(&mut self, column: &str, values: Vec<String>) {
        if !values.is_empty() {
            self.clauses.push(format!(
                "{column} IN ({})",
                vec!["?"; values.len()].join(",")
            ));
            self.bindings.extend(values.into_iter().map(Value::Text));
        }
    }

    fn video(
        &mut self,
        args: &Args,
        vocab: Vocabulary<'_>,
        regions: Vec<String>,
    ) -> Result<(), &'static str> {
        if !arg(args, "len").is_empty() {
            self.text("a.ctx_length = ?", arg(args, "len"));
        }
        for (key, clause) in [
            ("dur_min", "a.duration >= ?"),
            ("dur_max", "a.duration <= ?"),
        ] {
            let value = arg(args, key);
            if !value.is_empty() {
                let seconds = value
                    .trim()
                    .parse::<f64>()
                    .map_err(|_| "invalid duration")?;
                self.clauses.push(clause.into());
                self.bindings.push(Value::Seconds(seconds.max(0.0)));
            }
        }
        if !arg(args, "orient").is_empty() {
            self.text("a.ctx_orient = ?", arg(args, "orient"));
        } else if arg(args, "exclude_vertical") == "1" {
            self.text(
                "(a.ctx_orient IS NULL OR a.ctx_orient <> ?)",
                vocab.portrait,
            );
        }
        self.include(vocab.region, regions);
        let raw = arg(args, "year");
        if !raw.is_empty() {
            let mut years = Vec::new();
            for year in raw.split(',').collect::<BTreeSet<_>>() {
                if year == "none" {
                    years.push(String::new());
                } else if year.len() == 4
                    && !year.starts_with('0')
                    && year.bytes().all(|b| b.is_ascii_digit())
                {
                    years.push(year.to_owned());
                } else {
                    return Err(BAD_YEAR);
                }
            }
            self.include(vocab.year, years);
        }
        if arg(args, "jav") == "1" {
            self.clauses.push(vocab.jav.into());
        }
        Ok(())
    }

    fn keyword(&mut self, term: &str, fts: bool) -> String {
        let term = term.trim();
        let (column, count) = if fts && term.chars().take(3).count() >= 3 {
            self.bindings
                .push(Value::Text(format!("\"{}\"", term.replace('"', "\"\""))));
            (MATCH, 2)
        } else {
            (LIKE, 9)
        };
        self.bindings
            .extend((0..count).map(|_| Value::Text(format!("%{term}%"))));
        format!("({column} OR {AGENCY})")
    }

    pub fn build(
        args: &Args,
        vocabulary: Vocabulary<'_>,
        regions: Vec<String>,
        fts: bool,
    ) -> Result<Self, &'static str> {
        let mut result = Self::default();
        let trash = arg(args, "state") == "trash";
        if !trash {
            result.video(args, vocabulary, regions)?;
        }
        let languages = values(args, "translation_missing")?;
        if !trash {
            let mut clauses = vec![];
            for language in languages
                .into_iter()
                .filter(|s| matches!(*s, "zh-TW" | "zh-CN" | "en"))
            {
                clauses.push("NOT EXISTS (SELECT 1 FROM asset_content_translation tr WHERE tr.asset_id=a.id AND tr.language=?)".into());
                result.bindings.push(Value::Text(language.into()));
            }
            if !clauses.is_empty() {
                result.clauses.push("a.medium='video'".into());
                result.clauses.push(either(clauses));
            }
        }
        let table = arg(args, "table_q").trim();
        if !table.is_empty() {
            let condition = result.keyword(table, fts);
            result.clauses.push(condition);
        }
        let terms = values(args, "q")?;
        if !terms.is_empty() {
            let alternatives = terms.into_iter().map(|q| result.keyword(q, fts)).collect();
            result.clauses.push(either(alternatives));
        }
        let states: Vec<_> = values(args, "state")?
            .into_iter()
            .filter_map(state)
            .map(String::from)
            .collect();
        if !states.is_empty() {
            result.clauses.push(either(states));
        }
        if !trash && arg(args, "thumb") == "1" {
            result
                .clauses
                .push("(a.snapshot_path IS NOT NULL OR a.location = 'online')".into());
        }
        Ok(result)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn generated_terms_have_one_binding_per_placeholder() {
        for i in 0..2048 {
            let input = format!("{}'\"%_SELECT探针{i}", "名".repeat(i % 12));
            let args = Args::from([
                ("q".into(), input.clone()),
                ("q_any".into(), format!("小，{input},小")),
                ("year".into(), "none,2001,2001".into()),
                ("state_any".into(), "fresh,liked,ignored".into()),
            ]);
            let vocabulary = Vocabulary {
                region: "reg",
                year: "year",
                jav: "jav",
                portrait: "portrait",
            };
            let result = Filter::build(&args, vocabulary, vec!["jp".into()], i % 2 == 0).unwrap();
            let sql = result.clauses.join(" AND ");
            assert!(!sql.contains("探针"));
            assert_eq!(sql.matches('?').count(), result.bindings.len());
        }
        assert!(choices(&"词".repeat(101)).is_err());
        assert_eq!(choices(" a, ，b,a"), Ok(vec!["a", "b"]));
    }
}
