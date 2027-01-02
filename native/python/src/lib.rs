#![forbid(unsafe_code)]
mod account;
mod ai;
mod auth;
mod avatarpick;
mod backup;
mod bindings;
mod browser;
mod catalog;
mod cleanup;
mod cli;
mod credentials;
mod desktop;
mod detail;
mod diag;
mod directory;
mod dmm;
mod downloads;
mod edit;
mod entity;
mod feed_new;
mod feeds;
mod follow;
mod indexers;
mod intake;
mod jobs;
mod landing;
mod lists;
mod organize;
mod pages;
mod personal;
mod player;
mod post;
mod preview;
mod relations;
mod release;
mod releases;
mod repair;
mod resource;
mod resources;
mod resume;
mod review;
mod roots;
mod saves;
mod scan;
mod schedule;
mod scheduler;
mod scrape;
mod search;
mod service;
mod sharing;
mod sidecar;
mod stats;
mod subscriptions;
mod tags;
mod targets;
mod taste;
mod timeline;
mod upgrade;
mod versions;
mod wants;
mod work;
use peach_read::reader::{Layout, Reader, Stamp};
use peach_read::{Form, RangeError, parse};
use pyo3::exceptions::{PyIndexError, PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use pyo3::pybacked::PyBackedBytes;
use std::path::PathBuf;
use std::sync::{Mutex, MutexGuard};

type Splice = (PyBackedBytes, u64, u64, PyBackedBytes);
type FileIdentity = (u64, i128, u64, u64);

fn file_stamp(identity: FileIdentity) -> Stamp {
    let (size, modified_ns, device, inode) = identity;
    // CPython exposes the extended Windows volume serial. BY_HANDLE_FILE_INFORMATION uses its low DWORD.
    #[cfg(windows)]
    let device = device & u32::MAX as u64;
    Stamp {
        size,
        modified_ns,
        device,
        inode,
    }
}

enum State {
    Open(Reader<PyBackedBytes>),
    Closed,
}

impl State {
    fn reader(&mut self) -> PyResult<&mut Reader<PyBackedBytes>> {
        match self {
            Self::Open(reader) => Ok(reader),
            Self::Closed => Err(PyValueError::new_err("closed playback handle")),
        }
    }
}

#[pyclass(frozen, name = "Reader", module = "_peach_native")]
struct StreamFile(Mutex<State>);

impl StreamFile {
    fn lock(&self) -> PyResult<MutexGuard<'_, State>> {
        self.0
            .lock()
            .map_err(|_| PyRuntimeError::new_err("playback handle unavailable"))
    }
}

#[pymethods]
impl StreamFile {
    #[new]
    fn open(
        py: Python<'_>,
        root: PathBuf,
        relative: PathBuf,
        identity: FileIdentity,
        splice: Option<Splice>,
    ) -> PyResult<Self> {
        let stamp = file_stamp(identity);
        let layout = match splice {
            None => Layout::Direct,
            Some((prefix, start, end, suffix)) => Layout::Spliced {
                prefix,
                source: start..end,
                suffix,
            },
        };
        let reader = py.detach(move || Reader::open(&root, &relative, stamp, layout))?;
        Ok(Self(Mutex::new(State::Open(reader))))
    }

    fn seek(&self, py: Python<'_>, offset: u64) -> PyResult<u64> {
        py.detach(|| {
            self.lock()?.reader()?.seek(offset)?;
            Ok(offset)
        })
    }

    fn read(&self, py: Python<'_>, size: usize) -> PyResult<Vec<u8>> {
        py.detach(|| {
            let mut state = self.lock()?;
            let reader = state.reader()?;
            let mut result = vec![0; reader.available(size)];
            reader.fill(&mut result)?;
            Ok(result)
        })
    }

    fn close(&self, py: Python<'_>) -> PyResult<()> {
        py.detach(|| {
            *self.lock()? = State::Closed;
            Ok(())
        })
    }
}

#[pyclass(frozen, module = "_peach_native")]
struct EncoderAttempt(peach_playback::encoder::Attempt);

#[pymethods]
impl EncoderAttempt {
    #[getter]
    fn name(&self) -> &'static str {
        self.0.name
    }
    #[getter]
    fn before_input(&self) -> Vec<String> {
        self.0.before_input.clone()
    }
    #[getter]
    fn output(&self) -> Vec<String> {
        self.0.output.clone()
    }
}

#[pyclass(frozen, module = "_peach_native")]
struct Segment(peach_playback::job::Worker);

#[pymethods]
impl Segment {
    #[new]
    fn new(
        ffmpeg: PathBuf,
        source: PathBuf,
        identity: FileIdentity,
        output: PathBuf,
        window: (f64, f64),
        mode: &str,
        attempt: Option<PyRef<'_, EncoderAttempt>>,
    ) -> PyResult<Self> {
        use peach_playback::segment::{self, Mode};
        let mode = match (mode, attempt) {
            ("copy", None) => Mode::Copy,
            ("audio", None) => Mode::Audio,
            (name, Some(profile)) if name == profile.0.name && !profile.0.output.is_empty() => {
                Mode::Encode(profile.0.clone())
            }
            _ => return Err(PyValueError::new_err("unsupported HLS mode")),
        };
        peach_playback::job::Worker::segment(segment::Slice {
            ffmpeg,
            source,
            expected: file_stamp(identity),
            output,
            window,
            mode,
        })
        .map(Self)
        .ok_or_else(|| PyValueError::new_err("invalid HLS window"))
    }

    #[staticmethod]
    fn split(
        program: PathBuf,
        path: PathBuf,
        identity: FileIdentity,
        boundaries: Vec<f64>,
    ) -> Self {
        use peach_playback::job::{Request, Source, Worker};
        let input = Source {
            program,
            path,
            stamp: file_stamp(identity),
        };
        Self(Worker::new(Request::Split { input, boundaries }))
    }

    fn cancel(&self) {
        self.0.cancel()
    }

    fn run(&self, py: Python<'_>) -> PyResult<(i32, Vec<u8>)> {
        let result = py
            .detach(|| self.0.run())
            .ok_or_else(|| PyRuntimeError::new_err("HLS job already consumed"))?;
        let (code, _, log) = result?;
        Ok((code, log))
    }
}

#[pyclass(frozen, module = "_peach_native")]
struct MediaJob(peach_playback::job::Worker);

#[pymethods]
impl MediaJob {
    #[staticmethod]
    fn audio(program: PathBuf, path: PathBuf, identity: FileIdentity) -> Self {
        use peach_playback::job::{Request, Source, Worker};
        Self(Worker::new(Request::Audio(Source {
            program,
            path,
            stamp: file_stamp(identity),
        })))
    }

    #[staticmethod]
    fn loudness(program: PathBuf, path: PathBuf, identity: FileIdentity) -> Self {
        use peach_playback::job::{Request, Source, Worker};
        Self(Worker::new(Request::Loudness(Source {
            program,
            path,
            stamp: file_stamp(identity),
        })))
    }

    #[staticmethod]
    fn probe(program: PathBuf, path: PathBuf, identity: FileIdentity) -> Self {
        use peach_playback::job::{Request, Source, Worker};
        Self(Worker::new(Request::Profile(Source {
            program,
            path,
            stamp: file_stamp(identity),
        })))
    }

    #[staticmethod]
    fn packets(program: PathBuf, path: PathBuf, identity: FileIdentity) -> Self {
        use peach_playback::job::{Request, Source, Worker};
        Self(Worker::new(Request::Packets(Source {
            program,
            path,
            stamp: file_stamp(identity),
        })))
    }

    #[staticmethod]
    fn movie(
        program: PathBuf,
        path: PathBuf,
        identity: FileIdentity,
        output: PathBuf,
        tracks: (bool, bool),
        threads: u32,
        attempt: Option<PyRef<'_, EncoderAttempt>>,
    ) -> PyResult<Self> {
        use peach_playback::job::{Request, Source, Video, Worker};
        let (hevc, copy_audio) = tracks;
        let video = match attempt {
            None => Video::Copy { hevc },
            Some(profile) if !profile.0.output.is_empty() && threads > 0 => Video::Encode {
                preset: profile.0.clone(),
                threads,
            },
            Some(_) => return Err(PyValueError::new_err("invalid movie encoder")),
        };
        let input = Source {
            program,
            path,
            stamp: file_stamp(identity),
        };
        Ok(Self(Worker::new(Request::Movie {
            input,
            output,
            video,
            copy_audio,
        })))
    }

    fn cancel(&self) {
        self.0.cancel()
    }

    fn run(&self, py: Python<'_>) -> PyResult<peach_playback::job::Outcome> {
        let result = py
            .detach(|| self.0.run())
            .ok_or_else(|| PyRuntimeError::new_err("job already consumed"))?;
        Ok(result?)
    }
}

#[pyclass(frozen, module = "_peach_native")]
struct CaptionRules(peach_playback::tracks::Rules);

#[pymethods]
impl CaptionRules {
    #[new]
    fn new(
        languages: std::collections::HashMap<String, String>,
        suffixes: std::collections::HashSet<String>,
    ) -> Self {
        Self(peach_playback::tracks::Rules::new(languages, suffixes))
    }

    fn directory(
        &self,
        py: Python<'_>,
        names: Vec<String>,
        videos: Vec<String>,
    ) -> Vec<peach_playback::tracks::Match> {
        py.detach(move || self.0.directory(&names, &videos))
    }
}

type EncodedCover = (Vec<u8>, (u32, u32));

#[pymodule]
mod _peach_native {
    #[pymodule_export]
    use super::CaptionRules;
    #[pymodule_export]
    use super::account::account_action;
    #[pymodule_export]
    use super::ai::ai_access;
    #[pymodule_export]
    use super::ai::ai_attachment;
    #[pymodule_export]
    use super::ai::ai_evidence;
    #[pymodule_export]
    use super::ai::ai_filters;
    #[pymodule_export]
    use super::ai::ai_provider;
    #[pymodule_export]
    use super::ai::ai_search_mode;
    #[pymodule_export]
    use super::ai::ai_select_tags;
    #[pymodule_export]
    use super::ai::ai_translation;
    #[pymodule_export]
    use super::auth::access_consent;
    #[pymodule_export]
    use super::auth::access_lifetime;
    #[pymodule_export]
    use super::auth::access_login;
    #[pymodule_export]
    use super::auth::access_revoke;
    #[pymodule_export]
    use super::auth::access_session;
    #[pymodule_export]
    use super::auth::access_sessions;
    #[pymodule_export]
    use super::auth::access_setup;
    #[pymodule_export]
    use super::auth::access_tutorial;
    #[pymodule_export]
    use super::avatarpick::alias_plan;
    #[pymodule_export]
    use super::avatarpick::alias_write;
    #[pymodule_export]
    use super::avatarpick::avatar_asset;
    #[pymodule_export]
    use super::avatarpick::avatar_cast;
    #[pymodule_export]
    use super::avatarpick::avatar_face;
    #[pymodule_export]
    use super::avatarpick::avatar_groups;
    #[pymodule_export]
    use super::avatarpick::avatar_model;
    #[pymodule_export]
    use super::avatarpick::avatar_names;
    #[pymodule_export]
    use super::avatarpick::avatar_replace;
    #[pymodule_export]
    use super::avatarpick::avatar_square;
    #[pymodule_export]
    use super::backup::backup_history;
    #[pymodule_export]
    use super::backup::backup_name;
    #[pymodule_export]
    use super::backup::backup_plan;
    #[pymodule_export]
    use super::backup::backup_recovery;
    #[pymodule_export]
    use super::backup::backup_retention;
    #[pymodule_export]
    use super::bindings::creator_alias;
    #[pymodule_export]
    use super::bindings::creator_bind;
    #[pymodule_export]
    use super::bindings::creator_decision;
    #[pymodule_export]
    use super::bindings::creator_owners;
    #[pymodule_export]
    use super::browser::browser_dismiss;
    #[pymodule_export]
    use super::browser::browser_pair;
    #[pymodule_export]
    use super::browser::browser_queue;
    #[pymodule_export]
    use super::browser::browser_schedule;
    #[pymodule_export]
    use super::browser::browser_search;
    #[pymodule_export]
    use super::browser::browser_source;
    #[pymodule_export]
    use super::catalog::CatalogPage;
    #[pymodule_export]
    use super::catalog::catalog_choices;
    #[pymodule_export]
    use super::catalog::catalog_content;
    #[pymodule_export]
    use super::catalog::folder_index;
    #[pymodule_export]
    use super::catalog::folder_scope;
    #[pymodule_export]
    use super::catalog::library_groups;
    #[pymodule_export]
    use super::catalog::library_index;
    #[pymodule_export]
    use super::cleanup::cleanup_cache_order;
    #[pymodule_export]
    use super::cleanup::cleanup_candidates;
    #[pymodule_export]
    use super::cleanup::cleanup_delete;
    #[pymodule_export]
    use super::cleanup::cleanup_duplicates;
    #[pymodule_export]
    use super::cleanup::cleanup_link;
    #[pymodule_export]
    use super::cleanup::cleanup_link_resume;
    #[pymodule_export]
    use super::cleanup::cleanup_link_state;
    #[pymodule_export]
    use super::cleanup::cleanup_mark;
    #[pymodule_export]
    use super::cleanup::cleanup_missing;
    #[pymodule_export]
    use super::cleanup::cleanup_recheck;
    #[pymodule_export]
    use super::cleanup::cleanup_reserve;
    #[pymodule_export]
    use super::cleanup::cleanup_retention;
    #[pymodule_export]
    use super::cleanup::cleanup_selection;
    #[pymodule_export]
    use super::cli::cli_entry;
    #[pymodule_export]
    use super::cli::cli_outcome;
    #[pymodule_export]
    use super::cli::cli_process;
    #[pymodule_export]
    use super::cli::cli_progress;
    #[pymodule_export]
    use super::cli::cli_scan;
    #[pymodule_export]
    use super::credentials::source_field_edit;
    #[pymodule_export]
    use super::credentials::source_field_status;
    #[pymodule_export]
    use super::desktop::desktop_backoff;
    #[pymodule_export]
    use super::desktop::desktop_download;
    #[pymodule_export]
    use super::desktop::desktop_remaining;
    #[pymodule_export]
    use super::desktop::desktop_service;
    #[pymodule_export]
    use super::desktop::desktop_settings;
    #[pymodule_export]
    use super::desktop::desktop_startup;
    #[pymodule_export]
    use super::detail::asset_detail;
    #[pymodule_export]
    use super::detail::asset_tags;
    #[pymodule_export]
    use super::detail::discovery_candidates;
    #[pymodule_export]
    use super::detail::discovery_cohort;
    #[pymodule_export]
    use super::detail::discovery_entities;
    #[pymodule_export]
    use super::detail::discovery_library;
    #[pymodule_export]
    use super::detail::discovery_score;
    #[pymodule_export]
    use super::detail::followed_asset;
    #[pymodule_export]
    use super::detail::group_rows;
    #[pymodule_export]
    use super::detail::link_summary;
    #[pymodule_export]
    use super::detail::quality_goals;
    #[pymodule_export]
    use super::detail::queue_seed;
    #[pymodule_export]
    use super::detail::rank_discoveries;
    #[pymodule_export]
    use super::detail::rank_related;
    #[pymodule_export]
    use super::detail::related_candidates;
    #[pymodule_export]
    use super::detail::related_entities;
    #[pymodule_export]
    use super::detail::saved_sources;
    #[pymodule_export]
    use super::diag::diag_access;
    #[pymodule_export]
    use super::diag::diag_client;
    #[pymodule_export]
    use super::diag::diag_codes;
    #[pymodule_export]
    use super::diag::diag_delivery;
    #[pymodule_export]
    use super::diag::diag_edit_ignored;
    #[pymodule_export]
    use super::diag::diag_export;
    #[pymodule_export]
    use super::diag::diag_fits;
    #[pymodule_export]
    use super::diag::diag_group;
    #[pymodule_export]
    use super::diag::diag_public_images;
    #[pymodule_export]
    use super::diag::diag_retain;
    #[pymodule_export]
    use super::diag::diag_severity;
    #[pymodule_export]
    use super::diag::diag_timing;
    #[pymodule_export]
    use super::directory::directory_changes;
    #[pymodule_export]
    use super::directory::directory_conflict;
    #[pymodule_export]
    use super::directory::directory_page;
    #[pymodule_export]
    use super::directory::directory_parts;
    #[pymodule_export]
    use super::directory::directory_plan;
    #[pymodule_export]
    use super::directory::directory_rule;
    #[pymodule_export]
    use super::dmm::dmm_batch;
    #[pymodule_export]
    use super::dmm::dmm_batch_match;
    #[pymodule_export]
    use super::dmm::dmm_catalog_genres;
    #[pymodule_export]
    use super::dmm::dmm_catalog_number;
    #[pymodule_export]
    use super::dmm::dmm_catalog_page;
    #[pymodule_export]
    use super::dmm::dmm_listed;
    #[pymodule_export]
    use super::dmm::dmm_portraits;
    #[pymodule_export]
    use super::downloads::download_cancel;
    #[pymodule_export]
    use super::downloads::download_filename;
    #[pymodule_export]
    use super::downloads::download_retry;
    #[pymodule_export]
    use super::downloads::download_submission;
    #[pymodule_export]
    use super::downloads::download_tasks;
    #[pymodule_export]
    use super::edit::edit_command;
    #[pymodule_export]
    use super::edit::edit_fields;
    #[pymodule_export]
    use super::edit::edit_performer;
    #[pymodule_export]
    use super::edit::edit_restore;
    #[pymodule_export]
    use super::edit::edit_revision;
    #[pymodule_export]
    use super::edit::edit_tag;
    #[pymodule_export]
    use super::edit::edit_text;
    #[pymodule_export]
    use super::entity::entity_index;
    #[pymodule_export]
    use super::entity::entity_labels;
    #[pymodule_export]
    use super::entity::entity_latest;
    #[pymodule_export]
    use super::entity::entity_photos;
    #[pymodule_export]
    use super::entity::entity_profile;
    #[pymodule_export]
    use super::entity::entity_records;
    #[pymodule_export]
    use super::entity::entity_redirect;
    #[pymodule_export]
    use super::entity::entity_relations;
    #[pymodule_export]
    use super::entity::entity_samples;
    #[pymodule_export]
    use super::entity::entity_scope;
    #[pymodule_export]
    use super::entity::entity_shape;
    #[pymodule_export]
    use super::entity::photo_set;
    #[pymodule_export]
    use super::feed_new::feed_new_mark;
    #[pymodule_export]
    use super::feed_new::feed_new_page;
    #[pymodule_export]
    use super::feed_new::feed_new_people;
    #[pymodule_export]
    use super::feed_new::feed_new_targets;
    #[pymodule_export]
    use super::feed_new::feed_new_wants;
    #[pymodule_export]
    use super::feeds::feed_cards;
    #[pymodule_export]
    use super::feeds::feed_existing;
    #[pymodule_export]
    use super::feeds::feed_fresh;
    #[pymodule_export]
    use super::feeds::feed_seen;
    #[pymodule_export]
    use super::follow::follow_avatar_key;
    #[pymodule_export]
    use super::follow::follow_entry_key;
    #[pymodule_export]
    use super::follow::follow_order;
    #[pymodule_export]
    use super::follow::follow_post;
    #[pymodule_export]
    use super::follow::follow_posts;
    #[pymodule_export]
    use super::follow::follow_selection;
    #[pymodule_export]
    use super::follow::follow_status;
    #[pymodule_export]
    use super::follow::follow_suggestions;
    #[pymodule_export]
    use super::indexers::indexer_candidates;
    #[pymodule_export]
    use super::indexers::indexer_query;
    #[pymodule_export]
    use super::indexers::indexer_retain;
    #[pymodule_export]
    use super::intake::follow_candidates;
    #[pymodule_export]
    use super::intake::follow_change_source;
    #[pymodule_export]
    use super::intake::follow_location;
    #[pymodule_export]
    use super::intake::follow_register;
    #[pymodule_export]
    use super::intake::follow_source_keys;
    #[pymodule_export]
    use super::jobs::task_claim;
    #[pymodule_export]
    use super::jobs::task_command;
    #[pymodule_export]
    use super::jobs::task_followup;
    #[pymodule_export]
    use super::jobs::task_insert;
    #[pymodule_export]
    use super::jobs::task_intent;
    #[pymodule_export]
    use super::jobs::task_projection;
    #[pymodule_export]
    use super::jobs::task_queue;
    #[pymodule_export]
    use super::jobs::task_recovery;
    #[pymodule_export]
    use super::jobs::task_retry;
    #[pymodule_export]
    use super::jobs::task_transition;
    #[pymodule_export]
    use super::jobs::task_updates;
    #[pymodule_export]
    use super::jobs::task_window;
    #[pymodule_export]
    use super::landing::landing_main;
    #[pymodule_export]
    use super::landing::landing_status;
    #[pymodule_export]
    use super::lists::favorite_art;
    #[pymodule_export]
    use super::lists::favorite_entries;
    #[pymodule_export]
    use super::lists::favorite_identity;
    #[pymodule_export]
    use super::lists::playlist_cards;
    #[pymodule_export]
    use super::lists::playlist_detail;
    #[pymodule_export]
    use super::lists::playlist_faces;
    #[pymodule_export]
    use super::lists::playlist_selection;
    #[pymodule_export]
    use super::organize::organize_plan;
    #[pymodule_export]
    use super::organize::organize_settle;
    #[pymodule_export]
    use super::organize::organize_template;
    #[pymodule_export]
    use super::organize::organize_update;
    #[pymodule_export]
    use super::pages::pages_asset;
    #[pymodule_export]
    use super::pages::pages_bundle;
    #[pymodule_export]
    use super::pages::pages_editor;
    #[pymodule_export]
    use super::pages::pages_gzip;
    #[pymodule_export]
    use super::pages::pages_redirect;
    #[pymodule_export]
    use super::pages::pages_shell;
    #[pymodule_export]
    use super::personal::change_shortcuts;
    #[pymodule_export]
    use super::personal::playlist_write;
    #[pymodule_export]
    use super::personal::write_feedback;
    #[pymodule_export]
    use super::personal::write_history;
    #[pymodule_export]
    use super::personal::write_later;
    #[pymodule_export]
    use super::personal::write_preference;
    #[pymodule_export]
    use super::personal::write_shortcuts;
    #[pymodule_export]
    use super::player::PlayerProgress;
    #[pymodule_export]
    use super::player::external_issue;
    #[pymodule_export]
    use super::player::external_valid;
    #[pymodule_export]
    use super::player::mpv_reply;
    #[pymodule_export]
    use super::player::player_command;
    #[pymodule_export]
    use super::player::player_file;
    #[pymodule_export]
    use super::player::reveal_target;
    #[pymodule_export]
    use super::player::vlc_snapshot;
    #[pymodule_export]
    use super::post::post_activity;
    #[pymodule_export]
    use super::post::post_cover;
    #[pymodule_export]
    use super::post::post_dimensions;
    #[pymodule_export]
    use super::post::post_media_hidden;
    #[pymodule_export]
    use super::post::post_media_key;
    #[pymodule_export]
    use super::post::post_play;
    #[pymodule_export]
    use super::post::post_set_hidden;
    #[pymodule_export]
    use super::preview::preview_image;
    #[pymodule_export]
    use super::preview::preview_mp4;
    #[pymodule_export]
    use super::preview::preview_playlist_valid;
    #[pymodule_export]
    use super::preview::preview_ref;
    #[pymodule_export]
    use super::preview::preview_source;
    #[pymodule_export]
    use super::relations::edit_disposal;
    #[pymodule_export]
    use super::relations::edit_mark;
    #[pymodule_export]
    use super::relations::edit_membership;
    #[pymodule_export]
    use super::relations::edit_merge_relations;
    #[pymodule_export]
    use super::relations::edit_quality;
    #[pymodule_export]
    use super::relations::edit_recycle;
    #[pymodule_export]
    use super::relations::edit_redirect;
    #[pymodule_export]
    use super::relations::edit_revert;
    #[pymodule_export]
    use super::relations::edit_roster;
    #[pymodule_export]
    use super::release::release_alias;
    #[pymodule_export]
    use super::release::release_avbase;
    #[pymodule_export]
    use super::release::release_cids;
    #[pymodule_export]
    use super::release::release_content;
    #[pymodule_export]
    use super::release::release_dmm;
    #[pymodule_export]
    use super::release::release_fc2;
    #[pymodule_export]
    use super::release::release_filename;
    #[pymodule_export]
    use super::release::release_product;
    #[pymodule_export]
    use super::releases::discovery_active;
    #[pymodule_export]
    use super::releases::discovery_codes;
    #[pymodule_export]
    use super::releases::discovery_pending;
    #[pymodule_export]
    use super::releases::discovery_state;
    #[pymodule_export]
    use super::releases::release_compilation;
    #[pymodule_export]
    use super::releases::release_matches;
    #[pymodule_export]
    use super::releases::release_order;
    #[pymodule_export]
    use super::releases::release_unique;
    #[pymodule_export]
    use super::releases::release_unread;
    #[pymodule_export]
    use super::repair::repair_acceptable;
    #[pymodule_export]
    use super::repair::repair_current;
    #[pymodule_export]
    use super::repair::repair_decode;
    #[pymodule_export]
    use super::repair::repair_edits;
    #[pymodule_export]
    use super::repair::repair_inspect;
    #[pymodule_export]
    use super::repair::repair_rank;
    #[pymodule_export]
    use super::repair::repair_rebuild;
    #[pymodule_export]
    use super::repair::repair_references;
    #[pymodule_export]
    use super::repair::repair_replaced;
    #[pymodule_export]
    use super::repair::repair_timing;
    #[pymodule_export]
    use super::resource::resource_apply_fields;
    #[pymodule_export]
    use super::resource::resource_holders;
    #[pymodule_export]
    use super::resource::resource_listing;
    #[pymodule_export]
    use super::resource::resource_pending;
    #[pymodule_export]
    use super::resource::resource_scan_valid;
    #[pymodule_export]
    use super::resource::resource_summary;
    #[pymodule_export]
    use super::resources::resource_order;
    #[pymodule_export]
    use super::resources::resource_titles;
    #[pymodule_export]
    use super::resume::MemoryPatch;
    #[pymodule_export]
    use super::resume::play_start;
    #[pymodule_export]
    use super::resume::playback_event;
    #[pymodule_export]
    use super::resume::recent_playback;
    #[pymodule_export]
    use super::review::review_action;
    #[pymodule_export]
    use super::review::review_candidates;
    #[pymodule_export]
    use super::review::review_creator_tags;
    #[pymodule_export]
    use super::review::review_evidence;
    #[pymodule_export]
    use super::review::review_genre;
    #[pymodule_export]
    use super::review::review_landings;
    #[pymodule_export]
    use super::review::review_queues;
    #[pymodule_export]
    use super::review::review_receipt;
    #[pymodule_export]
    use super::review::review_record;
    #[pymodule_export]
    use super::review::review_requested;
    #[pymodule_export]
    use super::review::review_restore;
    #[pymodule_export]
    use super::review::review_revert;
    #[pymodule_export]
    use super::review::review_versions;
    #[pymodule_export]
    use super::roots::configure_roots;
    #[pymodule_export]
    use super::roots::legacy_roots;
    #[pymodule_export]
    use super::roots::project_roots;
    #[pymodule_export]
    use super::roots::root_positions;
    #[pymodule_export]
    use super::roots::root_steps;
    #[pymodule_export]
    use super::saves::follow_save_links;
    #[pymodule_export]
    use super::saves::follow_save_plan;
    #[pymodule_export]
    use super::saves::want_acquire;
    #[pymodule_export]
    use super::scan::scan_batch;
    #[pymodule_export]
    use super::scan::scan_closest;
    #[pymodule_export]
    use super::scan::scan_counts;
    #[pymodule_export]
    use super::scan::scan_entries;
    #[pymodule_export]
    use super::scan::scan_index;
    #[pymodule_export]
    use super::scan::scan_relocate;
    #[pymodule_export]
    use super::scan::scan_resume;
    #[pymodule_export]
    use super::scan::scan_scope;
    #[pymodule_export]
    use super::scan::scan_sidecar;
    #[pymodule_export]
    use super::scan::scan_transfer;
    #[pymodule_export]
    use super::scan::scan_unique;
    #[pymodule_export]
    use super::schedule::schedule_delay;
    #[pymodule_export]
    use super::schedule::schedule_interval;
    #[pymodule_export]
    use super::schedule::schedule_result;
    #[pymodule_export]
    use super::schedule::scheduled_sources;
    #[pymodule_export]
    use super::scheduler::scheduler_due;
    #[pymodule_export]
    use super::scheduler::scheduler_fire;
    #[pymodule_export]
    use super::scheduler::scheduler_next;
    #[pymodule_export]
    use super::scheduler::scheduler_probe;
    #[pymodule_export]
    use super::scheduler::scheduler_recovery;
    #[pymodule_export]
    use super::scrape::cover_improves;
    #[pymodule_export]
    use super::scrape::cover_member;
    #[pymodule_export]
    use super::scrape::cover_order;
    #[pymodule_export]
    use super::scrape::cover_preferred;
    #[pymodule_export]
    use super::scrape::cover_refresh;
    #[pymodule_export]
    use super::scrape::sample_candidate;
    #[pymodule_export]
    use super::scrape::sample_land;
    #[pymodule_export]
    use super::scrape::sample_original;
    #[pymodule_export]
    use super::scrape::sample_preview;
    #[pymodule_export]
    use super::scrape::sample_rows;
    #[pymodule_export]
    use super::scrape::source_budget;
    #[pymodule_export]
    use super::scrape::source_cooldown;
    #[pymodule_export]
    use super::scrape::source_order;
    #[pymodule_export]
    use super::scrape::source_plan;
    #[pymodule_export]
    use super::scrape::source_public;
    #[pymodule_export]
    use super::scrape::source_ranks;
    #[pymodule_export]
    use super::scrape::source_redirect;
    #[pymodule_export]
    use super::scrape::source_retries;
    #[pymodule_export]
    use super::search::catalog_tops;
    #[pymodule_export]
    use super::search::facet_column;
    #[pymodule_export]
    use super::search::facet_groups;
    #[pymodule_export]
    use super::search::recent_searches;
    #[pymodule_export]
    use super::search::recommend_words;
    #[pymodule_export]
    use super::search::shortcut_filters;
    #[pymodule_export]
    use super::search::suggest;
    #[pymodule_export]
    use super::service::service_bind;
    #[pymodule_export]
    use super::service::service_gated;
    #[pymodule_export]
    use super::service::service_order;
    #[pymodule_export]
    use super::service::service_proxy;
    #[pymodule_export]
    use super::service::service_ready;
    #[pymodule_export]
    use super::service::service_route;
    #[pymodule_export]
    use super::sharing::sharing_budget;
    #[pymodule_export]
    use super::sharing::sharing_cast;
    #[pymodule_export]
    use super::sharing::sharing_changes;
    #[pymodule_export]
    use super::sharing::sharing_delivery;
    #[pymodule_export]
    use super::sharing::sharing_identity;
    #[pymodule_export]
    use super::sharing::sharing_names;
    #[pymodule_export]
    use super::sharing::sharing_reserve;
    #[pymodule_export]
    use super::sharing::sharing_send;
    #[pymodule_export]
    use super::sharing::sharing_snapshot;
    #[pymodule_export]
    use super::sharing::sharing_validate;
    #[pymodule_export]
    use super::sidecar::sidecar_current;
    #[pymodule_export]
    use super::sidecar::sidecar_document;
    #[pymodule_export]
    use super::sidecar::sidecar_poster;
    #[pymodule_export]
    use super::sidecar::sidecar_select;
    #[pymodule_export]
    use super::stats::stats_coverage;
    #[pymodule_export]
    use super::stats::stats_inventory;
    #[pymodule_export]
    use super::stats::stats_playback;
    #[pymodule_export]
    use super::stats::stats_storage;
    #[pymodule_export]
    use super::subscriptions::feed_change_source;
    #[pymodule_export]
    use super::subscriptions::feed_directory;
    #[pymodule_export]
    use super::subscriptions::feed_distinct;
    #[pymodule_export]
    use super::subscriptions::feed_link_source;
    #[pymodule_export]
    use super::subscriptions::feed_recommend;
    #[pymodule_export]
    use super::subscriptions::feed_sources;
    #[pymodule_export]
    use super::tags::edit_online_tags;
    #[pymodule_export]
    use super::tags::edit_sources;
    #[pymodule_export]
    use super::tags::edit_tag_merges;
    #[pymodule_export]
    use super::tags::edit_tag_page;
    #[pymodule_export]
    use super::tags::follow_item_labels;
    #[pymodule_export]
    use super::tags::follow_roster;
    #[pymodule_export]
    use super::targets::channel_directory;
    #[pymodule_export]
    use super::targets::channel_hours;
    #[pymodule_export]
    use super::targets::channel_preferences;
    #[pymodule_export]
    use super::taste::taste_dashboard;
    #[pymodule_export]
    use super::taste::taste_signals;
    #[pymodule_export]
    use super::taste::taste_window;
    #[pymodule_export]
    use super::timeline::bif_index;
    #[pymodule_export]
    use super::timeline::bif_jpeg;
    #[pymodule_export]
    use super::timeline::preview_grid;
    #[pymodule_export]
    use super::timeline::preview_index;
    #[pymodule_export]
    use super::timeline::preview_jpeg;
    #[pymodule_export]
    use super::timeline::preview_manifest;
    #[pymodule_export]
    use super::timeline::preview_size;
    #[pymodule_export]
    use super::timeline::preview_vtt;
    #[pymodule_export]
    use super::upgrade::repair_codes;
    #[pymodule_export]
    use super::upgrade::repair_counts;
    #[pymodule_export]
    use super::upgrade::repair_items;
    #[pymodule_export]
    use super::upgrade::repair_needs_scope;
    #[pymodule_export]
    use super::upgrade::repair_probes;
    #[pymodule_export]
    use super::upgrade::repair_retry;
    #[pymodule_export]
    use super::upgrade::repair_retry_at;
    #[pymodule_export]
    use super::upgrade::repair_scope;
    #[pymodule_export]
    use super::upgrade::repair_settled;
    #[pymodule_export]
    use super::upgrade::repair_summary;
    #[pymodule_export]
    use super::versions::collection_label;
    #[pymodule_export]
    use super::versions::duration_clusters;
    #[pymodule_export]
    use super::versions::foldable_versions;
    #[pymodule_export]
    use super::versions::ordered_parts;
    #[pymodule_export]
    use super::versions::part_marker;
    #[pymodule_export]
    use super::versions::partition_versions;
    #[pymodule_export]
    use super::versions::resolution_label;
    #[pymodule_export]
    use super::versions::strip_part_tail;
    #[pymodule_export]
    use super::versions::version_label_parts;
    #[pymodule_export]
    use super::wants::want_change;
    #[pymodule_export]
    use super::wants::want_follow;
    #[pymodule_export]
    use super::wants::want_input;
    #[pymodule_export]
    use super::wants::want_list;
    #[pymodule_export]
    use super::wants::want_pending;
    #[pymodule_export]
    use super::wants::want_register;
    #[pymodule_export]
    use super::wants::want_restore;
    #[pymodule_export]
    use super::wants::want_search;
    #[pymodule_export]
    use super::wants::want_status;
    #[pymodule_export]
    use super::work::work_evidence;
    #[pymodule_export]
    use super::work::work_header;
    #[pymodule_export]
    use super::work::work_input;
    #[pymodule_export]
    use super::work::work_local;
    #[pymodule_export]
    use super::work::work_review;
    #[pymodule_export]
    use super::work::work_wanted;

    #[pyfunction]
    fn playback_gain(level: f64, peak: f64) -> f64 {
        peach_playback::loudness::gain(level, peak)
    }

    #[pyfunction]
    fn loudness_supported(data: &[u8]) -> PyResult<bool> {
        peach_playback::loudness::supported(data)
            .ok_or_else(|| pyo3::exceptions::PyValueError::new_err("invalid audio stream metadata"))
    }

    #[pyfunction]
    fn loudness_summary(stderr: &[u8]) -> PyResult<Option<(f64, f64)>> {
        peach_playback::loudness::summary(stderr).map_err(pyo3::exceptions::PyValueError::new_err)
    }

    #[pyfunction]
    fn preferred_chinese(languages: Vec<String>) -> Option<usize> {
        peach_playback::tracks::preferred_chinese(&languages)
    }

    #[pyfunction]
    fn caption_list(
        py: Python<'_>,
        root: PathBuf,
        movie: PathBuf,
        suffixes: std::collections::HashSet<String>,
    ) -> PyResult<Vec<String>> {
        Ok(py.detach(move || peach_playback::tracks::list(&root, &movie, &suffixes))?)
    }

    #[pyfunction]
    fn caption_read(py: Python<'_>, root: PathBuf, relative: PathBuf) -> PyResult<Option<Vec<u8>>> {
        Ok(py.detach(move || peach_playback::tracks::read(&root, &relative))?)
    }
    #[pymodule_export]
    use super::EncoderAttempt;
    #[pymodule_export]
    use super::MediaJob;
    #[pymodule_export]
    use super::Segment;

    #[pyfunction]
    fn encoder_attempts(
        backend: &str,
        device: &str,
        gpu_frames: bool,
        codec: &str,
        height: u32,
    ) -> PyResult<Vec<EncoderAttempt>> {
        peach_playback::encoder::attempts(backend, device, gpu_frames, codec, height)
            .map(|items| items.into_iter().map(EncoderAttempt).collect())
            .ok_or_else(|| PyValueError::new_err("unsupported encoder"))
    }
    #[pymodule_export]
    use super::StreamFile;

    #[pyfunction]
    fn software_output(height: u32) -> Vec<String> {
        peach_playback::encoder::software_output(height)
    }

    fn check_caption(bytes: &[u8]) -> PyResult<()> {
        if bytes.len() > peach_playback::captions::MAX_INPUT {
            return Err(PyValueError::new_err("subtitle too large"));
        }
        Ok(())
    }

    #[pyfunction]
    fn caption_decode(py: Python<'_>, data: PyBackedBytes) -> PyResult<Option<String>> {
        check_caption(&data)?;
        Ok(
            py.detach(move || {
                peach_playback::encoding::decode(&data).map(|text| text.into_owned())
            }),
        )
    }

    #[pyfunction]
    fn caption_vtt(
        py: Python<'_>,
        data: PyBackedBytes,
        format: String,
    ) -> PyResult<Option<String>> {
        check_caption(&data)?;
        if !matches!(format.as_str(), "srt" | "ass" | "ssa" | "vtt") {
            return Err(PyValueError::new_err("unsupported subtitle"));
        }
        Ok(py.detach(move || peach_playback::captions::convert(&data, &format)))
    }

    #[pyfunction]
    fn capabilities(raw: &str) -> Vec<&str> {
        peach_playback::capabilities(raw).collect()
    }

    #[pyfunction]
    fn playback_profile(
        suffix: &str,
        track: (&str, &str, &str, bool, &str),
        decode: Vec<String>,
    ) -> (bool, bool, bool, bool, &'static str) {
        let (video, pixels, audio, decode_order, tag) = track;
        let result = peach_playback::assess(
            suffix,
            peach_playback::Tracks {
                video,
                pixels,
                audio,
                decode_order,
                tag,
            },
            &decode,
        );
        (
            result.decodable,
            result.compatible,
            result.original,
            result.remux,
            result.processing.name(),
        )
    }

    #[pyfunction]
    #[pyo3(signature=(points,duration,target))]
    fn hls_plan(
        py: Python<'_>,
        points: Option<Vec<f64>>,
        duration: f64,
        target: f64,
    ) -> peach_playback::hls::Plan {
        py.detach(move || peach_playback::hls::plan(points.as_deref(), duration, target))
    }

    #[pyfunction]
    fn hls_playlist(py: Python<'_>, entries: Vec<(f64, String)>) -> PyResult<String> {
        py.detach(move || peach_playback::hls::playlist(&entries))
            .ok_or_else(|| PyValueError::new_err("invalid HLS playlist"))
    }

    type Versions = std::collections::BTreeMap<String, String>;

    #[pyfunction]
    fn avatar_index(py: Python<'_>, root: PathBuf) -> PyResult<(Versions, Vec<u64>)> {
        Ok(py.detach(move || peach_picture::artwork::avatar_index(&root))?)
    }

    #[pyfunction]
    fn logo_index(py: Python<'_>, root: PathBuf, builtins: PathBuf) -> PyResult<Versions> {
        Ok(py.detach(move || peach_picture::artwork::logo_index(&root, &builtins))?)
    }

    #[pyfunction]
    fn entity_image(py: Python<'_>, root: PathBuf, key: String) -> PyResult<Option<&'static str>> {
        Ok(py.detach(move || peach_picture::artwork::entity(&root, &key))?)
    }

    #[pyfunction]
    fn logo(
        py: Python<'_>,
        root: PathBuf,
        builtins: PathBuf,
        key: String,
        variant: String,
        minimum: u32,
    ) -> PyResult<Option<(PathBuf, &'static str)>> {
        Ok(py.detach(move || {
            peach_picture::artwork::logo(&root, &builtins, &key, &variant, minimum)
        })?)
    }

    #[pyfunction]
    fn inspect_avatar(py: Python<'_>, data: PyBackedBytes) -> Option<(u32, u32, &'static str)> {
        py.detach(move || peach_picture::inspect_avatar(&data))
    }

    #[pyfunction]
    fn dimensions(py: Python<'_>, data: PyBackedBytes) -> PyResult<Option<(u32, u32)>> {
        Ok(py.detach(move || peach_picture::dimensions(&data))?)
    }

    #[pyfunction]
    fn crop(
        py: Python<'_>,
        data: PyBackedBytes,
        edges: [u32; 4],
        quality: u8,
    ) -> PyResult<Option<Vec<u8>>> {
        Ok(py.detach(move || peach_picture::crop(&data, edges, quality))?)
    }

    #[pyfunction]
    fn clamp_box(width: u32, height: u32, edges: [f64; 4]) -> Option<[u32; 4]> {
        peach_picture::clamp_box(width, height, edges)
    }

    #[pyfunction]
    fn user_cover(py: Python<'_>, data: PyBackedBytes) -> PyResult<Option<super::EncodedCover>> {
        py.detach(move || peach_picture::user_cover(&data))
            .map(|value| value.map(|image| (image.data, (image.width, image.height))))
            .map_err(|err| {
                PyValueError::new_err(match err.kind() {
                    std::io::ErrorKind::FileTooLarge => "errors.itemCover.tooLarge",
                    std::io::ErrorKind::InvalidInput => "errors.itemCover.tooSmall",
                    _ => "errors.itemCover.unreadable",
                })
            })
    }

    #[pyfunction]
    fn thumbnail_limit() -> usize {
        peach_picture::MAX_BYTES
    }

    #[pyfunction]
    fn thumbnail(
        py: Python<'_>,
        data: PyBackedBytes,
        edge: u32,
        quality: Option<u8>,
    ) -> PyResult<Option<Vec<u8>>> {
        py.detach(move || peach_picture::thumbnail(&data, edge, quality))
            .map_err(|error| match error.kind() {
                std::io::ErrorKind::InvalidInput => PyValueError::new_err("thumbnail settings"),
                _ => error.into(),
            })
    }

    #[pyfunction]
    fn smb_range(value: &str, size: u64) -> PyResult<(u64, i128, u16)> {
        match peach_read::smb_range(value, size) {
            Ok(None) => Ok((0, i128::from(size) - 1, 200)),
            Ok(Some(range)) => Ok((range.start, i128::from(range.end) - 1, 206)),
            Err(_) => Err(PyValueError::new_err("range")),
        }
    }

    #[pyfunction]
    fn pointer(content: &[u8]) -> PyResult<Option<&str>> {
        peach_read::pointer(content)
            .map_err(|_| pyo3::exceptions::PyUnicodeError::new_err("invalid UTF-8"))
    }
    use super::*;

    #[pyfunction]
    fn ranges(value: &str, size: u64, limit: usize, spliced: bool) -> PyResult<Vec<(u64, u64)>> {
        let form = if spliced {
            Form::Spliced
        } else {
            Form::Regular { limit }
        };
        match parse(value, size, form) {
            Ok(windows) => Ok(windows.into_iter().map(|r| (r.start, r.end)).collect()),
            Err(RangeError::Malformed(reason)) => Err(PyValueError::new_err(reason)),
            Err(RangeError::Unsatisfiable) => Err(PyIndexError::new_err(size)),
        }
    }
}
