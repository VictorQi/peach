//! Local and online tag decisions. Text keys already follow Peach's NFKC, HTML and case folding.
use std::collections::{BTreeMap, BTreeSet, HashSet};

pub struct Tag {
    pub name: String,
    pub folded: String,
    pub key: String,
    pub id: String,
    pub category: String,
    pub uses: i64,
    pub hidden: bool,
    pub blocked: bool,
    pub aliases: Vec<String>,
}

pub struct Filter<'a> {
    pub state: &'a str,
    pub query: &'a str,
    pub category: &'a str,
    pub cloud: bool,
    pub order: &'a str,
    pub offset: usize,
    pub limit: usize,
}

pub type Page = (Vec<usize>, usize, Vec<(String, usize)>);
pub fn page(rows: &[Tag], filter: Filter<'_>) -> Page {
    let mut selected = Vec::new();
    let mut categories = Vec::<(String, usize)>::new();
    let mut cat_positions = BTreeMap::new();
    for (index, row) in rows.iter().enumerate() {
        let visible = match filter.state {
            "hidden" => row.hidden,
            "blocked" => row.blocked,
            "active" => !row.blocked && !row.hidden,
            _ => false,
        };
        if !visible
            || (!row.key.contains(filter.query)
                && !row.aliases.iter().any(|a| a.contains(filter.query)))
        {
            continue;
        }
        let position = cat_positions.entry(&row.category).or_insert_with(|| {
            categories.push((row.category.clone(), 0));
            categories.len() - 1
        });
        categories[*position].1 += 1;
        if matches!(filter.category, "" | "all") || row.category == filter.category {
            selected.push(index);
        }
    }
    selected.sort_by(|&a, &b| {
        let (x, y) = (&rows[a], &rows[b]);
        let names = (&x.folded, &x.name).cmp(&(&y.folded, &y.name));
        let count = x.uses.cmp(&y.uses);
        let order = match filter.order {
            "name-desc" => names.reverse(),
            "name-asc" => names,
            "count-desc" => count.reverse().then(names),
            "count-asc" => count.then(names),
            _ => std::cmp::Ordering::Equal,
        };
        order
            .then_with(|| {
                if filter.cloud {
                    count.reverse()
                } else {
                    std::cmp::Ordering::Equal
                }
            })
            .then_with(|| (&x.key, &x.name, &x.id).cmp(&(&y.key, &y.name, &y.id)))
    });
    let total = selected.len();
    let indices = selected
        .into_iter()
        .skip(filter.offset)
        .take(filter.limit)
        .collect();
    (indices, total, categories)
}

pub fn merges(
    groups: Vec<Vec<i64>>,
    ranks: BTreeMap<i64, (bool, i64)>,
    preferred: Option<i64>,
) -> Option<Vec<(i64, i64)>> {
    let mut moves = Vec::new();
    let mut seen = HashSet::new();
    for group in groups {
        if group.len() < 2
            || group
                .iter()
                .any(|id| !ranks.contains_key(id) || !seen.insert(*id))
        {
            return None;
        }
        let target = if let Some(id) = preferred {
            if !group.contains(&id) {
                return None;
            }
            id
        } else {
            *group.iter().min_by_key(|id| {
                let (canonical, uses) = ranks[id];
                (!canonical, std::cmp::Reverse(uses), **id)
            })?
        };
        for id in group {
            if id != target {
                moves.push((id, target));
            }
        }
    }
    Some(moves)
}

pub type OnlineTag = (String, Vec<String>, Vec<String>, Vec<String>);
pub fn merge_online(
    target: OnlineTag,
    others: Vec<OnlineTag>,
) -> (Vec<String>, Vec<String>, Vec<String>) {
    let (_, members, aliases, scopes) = target;
    let mut names = BTreeSet::from_iter(aliases);
    let mut members = BTreeSet::from_iter(members);
    let mut scopes = BTreeSet::from_iter(scopes);
    for (name, keys, aliases, blocked) in others {
        members.extend(keys);
        names.insert(name);
        names.extend(aliases);
        scopes.extend(blocked);
    }
    (
        members.into_iter().collect(),
        names.into_iter().collect(),
        scopes.into_iter().collect(),
    )
}

/// Identity is unique across a saved file. Creating at len() is distinct from replacing a missing id.
pub fn source_index(
    ids: &[String],
    chosen: &str,
    deleting: bool,
    limit: usize,
) -> Result<usize, &'static str> {
    if ids.len() > limit || ids.iter().collect::<HashSet<_>>().len() != ids.len() {
        return Err("errors.customMetadata.invalidSavedConfig");
    }
    if !chosen.is_empty() {
        return ids
            .iter()
            .position(|id| id == chosen)
            .ok_or("errors.customMetadata.sourceMissing");
    }
    if deleting {
        return Err("errors.customMetadata.chooseSource");
    }
    if ids.len() == limit {
        return Err("errors.customMetadata.tooManySources");
    }
    Ok(ids.len())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn canonical_first_then_larger_count_then_lower_id_regardless_of_input_order() {
        for flags in 0..8 {
            for seed in 0..27 {
                let ranks: BTreeMap<i64, _> = (1..=3)
                    .map(|id| {
                        (
                            id,
                            (
                                flags & (1 << (id - 1)) != 0,
                                seed / 3_i64.pow(id as u32 - 1) % 3,
                            ),
                        )
                    })
                    .collect();
                let group = vec![3, 1, 2];
                let moves = merges(vec![group.clone()], ranks.clone(), None).unwrap();
                let winner = moves[0].1;
                assert_eq!(moves.len(), 2);
                for (from, to) in moves {
                    assert_eq!(to, winner);
                    assert!(
                        ranks[&winner] > ranks[&from]
                            || (ranks[&winner] == ranks[&from] && winner < from)
                    );
                }
                assert!(merges(vec![group], ranks, Some(5)).is_none());
            }
        }
    }
    #[test]
    fn custom_sources_never_replace_a_different_id() {
        for size in 0..=12 {
            let mut ids: Vec<_> = (0..size).map(|id| id.to_string()).collect();
            assert_eq!(source_index(&ids, "", false, 12).is_ok(), size < 12);
            assert!(source_index(&ids, "", true, 12).is_err());
            for (position, id) in ids.iter().enumerate() {
                assert_eq!(source_index(&ids, id, false, 12), Ok(position));
            }
            ids.extend(["double".into(), "double".into()]);
            assert!(source_index(&ids, "double", true, 12).is_err());
        }
    }
}
