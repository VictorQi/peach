//! A submission attempt may reuse the existing download task row.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Submission {
    New,
    Adopt,
    Refuse,
}
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Cancel {
    Remote,
    Local,
    Unavailable,
    Finished,
}

pub fn submission(phase: Option<&str>, blocked: bool) -> Submission {
    if blocked {
        return Submission::Refuse;
    }
    match phase {
        None | Some("cancelled" | "failed" | "stalled") => Submission::New,
        _ => Submission::Adopt,
    }
}

pub fn cancel(phase: &str, supported: bool) -> Cancel {
    match phase {
        "submitted" | "remote_running" if supported => Cancel::Remote,
        "submitted" | "remote_running" => Cancel::Unavailable,
        "remote_done" | "landed" | "submit_pending" => Cancel::Local,
        _ => Cancel::Finished,
    }
}

pub fn position(total: i64, page: i64, limit: i64) -> Option<(i64, i64)> {
    if total < 0 || page <= 0 || !(1..=500).contains(&limit) {
        return None;
    }
    let actual = page.min((total - 1).max(0) / limit + 1);
    Some((actual, (actual - 1) * limit))
}

/// Carry the suffix of a numbered publisher only when it belongs to the
/// filename's established identity. Explicit product identifiers bypass this.
pub fn filename(base: &str, candidates: &[(String, String)]) -> Option<String> {
    let mut selected = None;
    for (code, suffix) in candidates {
        let prefixed = code
            .as_bytes()
            .get(..3)
            .is_some_and(|bytes| bytes.iter().all(u8::is_ascii_digit));
        let full = if prefixed {
            format!("{code}{suffix}")
        } else {
            code.clone()
        };
        if selected.as_ref().is_some_and(|old| old != &full) {
            return None;
        }
        if code == base || full == base {
            selected = Some(full);
        } else if candidates.len() > 1 {
            return None;
        }
    }
    Some(selected.unwrap_or_else(|| base.to_owned()))
}

#[cfg(test)]
mod filename_tests {
    use super::*;
    #[test]
    fn edition_markers_do_not_override_numbered_labels() {
        for base in [
            "259LUXU-1475",
            "104DANDY-851",
            "300MIUM-1239",
            "ADN-516",
            "SSIS-950",
        ] {
            for suffix in ["", "A", "B", "C", "UC"] {
                let expected = if base.starts_with(|c: char| c.is_ascii_digit()) {
                    format!("{base}{suffix}")
                } else {
                    base.to_owned()
                };
                let row = (base.to_owned(), suffix.to_owned());
                assert_eq!(filename(base, &[row.clone(), row.clone()]), Some(expected));
                assert_eq!(
                    filename(base, &[row, ("259LUXU-1465".into(), "A".into())]),
                    None
                );
            }
        }
    }
}

const SEARCH:&str=" FROM download_task d WHERE
 (?1 = '' OR d.code LIKE ?1 ESCAPE '!' OR d.title LIKE ?1 ESCAPE '!' OR
 d.display_name LIKE ?1 ESCAPE '!' OR d.remote_name LIKE ?1 ESCAPE '!')
 AND (?2 = 0 OR (d.state IN (SELECT value FROM json_each(?3)) AND coalesce(d.failure_detail,'')<>''))";
pub const REVISION:&str="coalesce((SELECT s.id FROM download_submission s WHERE s.task_id=d.id
 AND s.outcome IN ('submitted','adopted_remote','failed','deferred') ORDER BY s.id DESC LIMIT 1),0) AS attempt_id";

pub fn list_sql() -> (String, String) {
    (
        format!("SELECT count(*){SEARCH}"),
        format!(
            "SELECT d.*,{REVISION}{SEARCH}
        AND (?4 IS NULL OR d.id<?4) ORDER BY d.id DESC LIMIT ?5 OFFSET ?6"
        ),
    )
}

pub const RETRY: &str = "UPDATE download_task SET postprocess_state=?,postprocess_detail=?,
 postprocess_detail_code=?,postprocess_detail_params=?,postprocess_retries=0,
 postprocess_run_id=NULL,postprocessed_at=NULL,next_check_at=NULL
 WHERE id=? AND state=? AND postprocess_state IN (?,?)";

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn completed_and_blocked_attempts_do_not_reach_the_remote() {
        for phase in [
            "submitted",
            "remote_running",
            "remote_done",
            "ingested",
            "submit_pending",
            "landed",
        ] {
            assert_eq!(submission(Some(phase), false), Submission::Adopt);
            assert_eq!(submission(Some(phase), true), Submission::Refuse);
        }
        assert_eq!(submission(None, false), Submission::New);
        for phase in ["cancelled", "failed", "stalled"] {
            assert_eq!(submission(Some(phase), false), Submission::New);
            assert_eq!(submission(Some(phase), true), Submission::Refuse);
            assert_eq!(cancel(phase, true), Cancel::Finished);
        }
        for phase in ["submit_pending", "remote_done", "landed"] {
            assert_eq!(cancel(phase, false), Cancel::Local);
        }
        assert_eq!(cancel("submitted", false), Cancel::Unavailable);
        assert_eq!(cancel("remote_running", true), Cancel::Remote);
    }
    #[test]
    fn paging_preserves_the_last_nonempty_page_without_overflow() {
        assert!(position(100, 1, 0).is_none());
        assert!(position(100, 0, 3).is_none());
        assert!(position(100, 1, 501).is_none());
        for limit in 1..=500 {
            for total in [0, 1, limit - 1, limit, limit + 1, 999, i64::MAX] {
                let (page, offset) = position(total, i64::MAX, limit).unwrap();
                assert!(page >= 1);
                assert!(offset < total || total == 0);
                assert!(total - offset <= limit);
            }
        }
    }
}
