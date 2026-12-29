//! Want list transitions and queries against migration 0042.
//! Dates use the host's local calendar day. Persisted instants stay in UTC.
pub mod sql;

pub fn valid_input(input: &str) -> bool {
    !input.trim().is_empty()
        && input.chars().take(513).count() <= 512
        && !input
            .chars()
            .any(|c| c.is_control() || matches!(c, '/' | '\\' | ':'))
}

#[derive(Debug, Clone, Copy, Eq, PartialEq)]
pub enum State {
    Wanted,
    GivenUp,
    Acquired,
}

impl State {
    pub fn parse(value: &str) -> Option<Self> {
        match value {
            "wanted" => Some(Self::Wanted),
            "given_up" => Some(Self::GivenUp),
            "acquired" => Some(Self::Acquired),
            _ => None,
        }
    }

    pub fn name(self) -> &'static str {
        match self {
            Self::Wanted => "wanted",
            Self::GivenUp => "given_up",
            Self::Acquired => "acquired",
        }
    }

    pub fn status(self, age: Option<i32>) -> (&'static str, bool) {
        let phase = match self {
            Self::Acquired => "acquired",
            _ if age.is_some_and(|days| days < 0) => "unreleased",
            Self::GivenUp => "given_up",
            Self::Wanted => "searching",
        };
        (phase, age.is_some_and(|days| days < 90))
    }
}

#[derive(Debug, Clone, Copy, Eq, PartialEq)]
pub enum Outcome {
    Found,
    Miss,
    Unavailable,
}

impl Outcome {
    pub fn parse(value: &str) -> Option<Self> {
        match value {
            "found" => Some(Self::Found),
            "none" => Some(Self::Miss),
            "error" => Some(Self::Unavailable),
            _ => None,
        }
    }
}

#[derive(Debug, Clone, Copy, Eq, PartialEq)]
pub struct Search<'a> {
    pub state: State,
    pub attempts: i64,
    pub paused: Option<&'a str>,
}

impl<'a> Search<'a> {
    pub fn record(mut self, result: Outcome, fresh: bool, limit: i64, now: &'a str) -> Self {
        if self.state == State::Acquired {
            return self;
        }
        match result {
            Outcome::Found => Self {
                state: State::Wanted,
                attempts: 0,
                paused: None,
            },
            Outcome::Miss if !fresh => {
                self.attempts = self.attempts.saturating_add(1);
                if limit > 0 && self.attempts >= limit && self.state != State::GivenUp {
                    self.state = State::GivenUp;
                    self.paused = Some(now);
                }
                self
            }
            _ => self,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn input_length_counts_characters_and_rejects_paths() {
        assert!(valid_input(&"字".repeat(512)));
        assert!(!valid_input(&"字".repeat(513)));
        for bad in ["", "\t", "a/b", "a\\b", "x:y", "a\u{0085}b", "a\u{0}"] {
            assert!(!valid_input(bad));
        }
    }

    #[test]
    fn acquisition_wins_over_future_release_and_errors_never_count() {
        for state in [State::Acquired, State::GivenUp, State::Wanted] {
            assert_eq!(
                state.status(Some(-1)).0,
                if state == State::Acquired {
                    "acquired"
                } else {
                    "unreleased"
                }
            );
            assert!(state.status(Some(89)).1);
            assert!(!state.status(Some(90)).1);
            assert!(!state.status(None).1);
            let before = Search {
                state,
                attempts: 2,
                paused: None,
            };
            for limit in [0, 1, 3, 5, 10] {
                assert_eq!(
                    before.record(Outcome::Unavailable, false, limit, "now"),
                    before
                );
                assert_eq!(before.record(Outcome::Miss, true, limit, "now"), before);
                if state == State::Acquired {
                    assert_eq!(before.record(Outcome::Found, false, limit, "now"), before);
                }
            }
        }
    }

    #[test]
    fn an_empty_search_only_pauses_once_and_a_hit_resumes() {
        for limit in [0, 1, 3, 5, 10] {
            let start = Search {
                state: State::Wanted,
                attempts: 0,
                paused: None,
            };
            let mut progress = start;
            for count in 1..=20 {
                let moment = if count == limit { "first" } else { "later" };
                progress = progress.record(Outcome::Miss, false, limit, moment);
                assert_eq!(progress.attempts, count);
                assert_eq!(
                    progress.paused,
                    (limit > 0 && count >= limit).then_some("first")
                );
                assert_eq!(progress.record(Outcome::Found, false, limit, "hit"), start);
            }
        }
    }
}
