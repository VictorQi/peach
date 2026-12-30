//! An explicitly saved post may reuse an existing asset. Never replace an asset's path.
use std::collections::{BTreeMap, BTreeSet};

pub const TARGETS: &str = "SELECT i.id, s.enabled, i.asset_id, a.id, a.disposal IS NOT NULL, \
 coalesce(length(i.url),0)>0, found.id, found.disposal IS NOT NULL, \
 s.provider,s.ref,i.external_id,i.hidden_media_json IS NOT NULL \
 FROM follow_item i JOIN follow_source s ON s.id=i.source_id \
 LEFT JOIN asset a ON a.id=i.asset_id \
 LEFT JOIN asset found ON i.asset_id IS NULL AND found.location='online' AND found.path=i.url \
 WHERE i.id IN (SELECT value FROM json_each(?))";

pub const ATTACH: &str = "UPDATE follow_item SET status='saved',asset_id=link.value \
 FROM json_each(?1) AS link WHERE follow_item.id=CAST(link.key AS INTEGER) \
 AND (follow_item.asset_id IS NULL OR (follow_item.asset_id=link.value AND follow_item.status<>'saved'))";

pub const ACQUIRE: &str = "UPDATE want_item SET state='acquired',acquired_asset_id=winner.value,
    acquired_at=?2,acquired_source=?3,acquired_batch=?4,updated_at=?2
    FROM json_each(?1) AS winner WHERE want_item.id=CAST(winner.key AS INTEGER)
    AND want_item.state<>'acquired' RETURNING id";

pub struct Target {
    pub id: i64,
    pub enabled: bool,
    pub linked: Option<i64>,
    pub existing: Option<i64>,
    pub removed: bool,
    pub has_url: bool,
    pub matched: Option<i64>,
    pub withdrawn: bool,
}

#[derive(Debug, PartialEq, Eq)]
pub enum Rejection {
    Unavailable,
    MissingUrl,
}

impl Target {
    fn select(self) -> Result<Option<i64>, Rejection> {
        if !self.enabled {
            return Err(Rejection::Unavailable);
        }
        if let Some(id) = self.linked {
            return if self.existing == Some(id) && !self.removed {
                Ok(Some(id))
            } else {
                Err(Rejection::Unavailable)
            };
        }
        if !self.has_url {
            return Err(Rejection::MissingUrl);
        }
        if self.withdrawn {
            return Err(Rejection::Unavailable);
        }
        Ok(self.matched)
    }
}

pub fn plan(ids: &[i64], rows: Vec<Target>) -> Result<Vec<Option<i64>>, Rejection> {
    let wanted: BTreeSet<_> = ids.iter().copied().collect();
    if ids.is_empty()
        || ids.len() > 1000
        || ids.len() != wanted.len()
        || ids.len() != rows.len()
        || ids.iter().any(|id| *id <= 0)
    {
        return Err(Rejection::Unavailable);
    }
    let mut choices = BTreeMap::new();
    for row in rows {
        if !wanted.contains(&row.id) || choices.insert(row.id, row.select()?).is_some() {
            return Err(Rejection::Unavailable);
        }
    }
    ids.iter()
        .map(|id| choices.remove(id).ok_or(Rejection::Unavailable))
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    fn existing(id: i64) -> Target {
        Target {
            id,
            enabled: true,
            linked: Some(7),
            existing: Some(7),
            removed: false,
            has_url: true,
            matched: None,
            withdrawn: false,
        }
    }
    #[test]
    fn decide_all_targets_in_request_order_before_writing() {
        let matched = Target {
            linked: None,
            existing: None,
            matched: Some(4),
            ..existing(2)
        };
        let fresh = Target {
            linked: None,
            existing: None,
            ..existing(3)
        };
        assert_eq!(
            plan(&[3, 2, 1], vec![existing(1), matched, fresh]),
            Ok(vec![None, Some(4), Some(7)])
        );
        assert_eq!(
            plan(&[1, 1], vec![existing(1), existing(1)]),
            Err(Rejection::Unavailable)
        );
        assert_eq!(
            plan(&[1, 2], vec![existing(1), existing(1)]),
            Err(Rejection::Unavailable)
        );
        assert_eq!(
            plan(&[1, 2], vec![existing(1)]),
            Err(Rejection::Unavailable)
        );
        assert_eq!(
            plan(
                &[1],
                vec![Target {
                    linked: None,
                    has_url: false,
                    ..existing(1)
                }]
            ),
            Err(Rejection::MissingUrl)
        );
    }
    #[test]
    fn stale_links_and_soft_deletes_cannot_reactivate_a_record() {
        for stale in [
            Target {
                enabled: false,
                ..existing(1)
            },
            Target {
                existing: None,
                ..existing(1)
            },
            Target {
                removed: true,
                ..existing(1)
            },
            Target {
                linked: None,
                matched: Some(2),
                withdrawn: true,
                ..existing(1)
            },
        ] {
            assert_eq!(
                plan(&[1, 2], vec![stale, existing(2)]),
                Err(Rejection::Unavailable)
            );
        }
        let ids: Vec<i64> = (1..=1000).collect();
        assert_eq!(
            plan(&ids, ids.iter().rev().copied().map(existing).collect()).unwrap(),
            vec![Some(7); 1000]
        );
    }
}
