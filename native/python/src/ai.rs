use peach_ai::{self as ai, Access, Attachment, ReviewError, SearchMode};
use pyo3::prelude::*;
use std::collections::{HashMap, HashSet};

#[pyfunction]
pub fn ai_access(origin: bool, private: bool, member: bool, shared: bool) -> &'static str {
    match ai::access(origin, private, member, shared) {
        Access::Member => "member",
        Access::Subscription => "subscription",
        Access::WrongOrigin => "api.auth.submitFromSettings",
        Access::NotPrivate => "api.aiLibrary.privateAccess",
        Access::SignIn => "api.aiLibrary.lanSignIn",
    }
}

#[pyfunction]
#[pyo3(signature=(selected, profile, default, shared))]
pub fn ai_provider(
    selected: Option<&str>,
    profile: Option<&str>,
    default: Option<&str>,
    shared: bool,
) -> Option<String> {
    ai::provider(selected, profile, default, shared)
        .ok()
        .map(str::to_owned)
}

#[pyfunction]
#[pyo3(signature=(image, video, text, limit))]
pub fn ai_attachment(image: bool, video: bool, text: Option<&str>, limit: usize) -> &'static str {
    match ai::attachment(image, video, text, limit) {
        Attachment::Absent => "absent",
        Attachment::Image => "image",
        Attachment::Video => "video",
        Attachment::Text => "text",
        Attachment::InvalidText => "invalid",
        Attachment::Multiple => "multiple",
    }
}

#[pyfunction]
pub fn ai_search_mode(enabled: bool, attached: bool) -> &'static str {
    match ai::search_mode(enabled, attached) {
        SearchMode::Model => "model",
        SearchMode::Local => "local",
        SearchMode::Disabled => "disabled",
    }
}

#[pyfunction]
pub fn ai_filters(
    fields: HashMap<String, String>,
    scope: &str,
    tags: HashSet<String>,
    states: HashSet<String>,
    languages: HashSet<String>,
    sorts: HashSet<String>,
) -> Vec<(&'static str, String)> {
    ai::filters(&fields, scope, &tags, &states, &languages, &sorts)
}

#[pyfunction]
pub fn ai_evidence(
    rows: Vec<(String, String)>,
    allowed: HashSet<String>,
    source: Option<Vec<String>>,
) -> Vec<usize> {
    ai::evidence(&rows, &allowed, source.as_deref())
}

#[pyfunction]
pub fn ai_select_tags(
    chosen: Vec<String>,
    candidates: HashSet<String>,
    existing: HashSet<String>,
) -> (&'static str, Vec<String>) {
    match ai::select(&chosen, &candidates, &existing) {
        Ok(tags) => ("ok", tags.into_iter().map(str::to_owned).collect()),
        Err(ReviewError::Invalid) => ("invalid", Vec::new()),
        Err(ReviewError::Changed) => ("changed", Vec::new()),
    }
}

#[pyfunction]
pub fn ai_translation(title: &str, summary: &str, has_title: bool, has_summary: bool) -> bool {
    ai::translation((title, summary), (has_title, has_summary))
}
