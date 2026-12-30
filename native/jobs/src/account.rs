//! User-initiated changes to the download account.
//! The native boundary receives only action and lifecycle flags.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Decision {
    Apply,
    Keep,
    CancelFirst,
    ReadOnly,
    Busy,
    Changed,
    Invalid,
}

pub fn action(
    command: &str,
    writable: bool,
    waiting: bool,
    pending: bool,
    current: bool,
) -> Decision {
    use Decision::*;
    if !writable {
        return ReadOnly;
    }
    match command {
        "cancel" | "finish" if !current => Changed,
        "cancel" => Apply,
        "window" if waiting => Keep,
        "window" if pending => Busy,
        "window" => Apply,
        "login" if pending || waiting => Busy,
        "login" => Apply,
        "finish" if !pending => Changed,
        "finish" => Apply,
        "logout" if waiting => CancelFirst,
        "logout" => Apply,
        _ => Invalid,
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    use Decision::*;

    #[test]
    fn no_writes_on_a_read_only_device_or_from_an_expired_request() {
        for command in ["window", "login", "cancel", "logout", "finish"] {
            for pending in [true, false] {
                for waiting in [true, false] {
                    assert_eq!(action(command, false, waiting, pending, true), ReadOnly);
                    for stale in ["finish", "cancel"] {
                        assert_eq!(action(stale, true, waiting, pending, false), Changed);
                    }
                }
            }
        }
        assert_eq!(action("finish", true, false, false, true), Changed);
        assert_eq!(action("finish", true, false, true, true), Apply);
    }

    #[test]
    fn duplicate_requests_do_not_start_competing_interactions() {
        assert_eq!(action("window", true, true, false, true), Keep);
        assert_eq!(action("window", true, false, true, true), Busy);
        assert_eq!(action("login", true, true, false, true), Busy);
        assert_eq!(action("login", true, false, true, true), Busy);
        assert_eq!(action("logout", true, true, false, true), CancelFirst);
        assert_eq!(action("logout", true, false, true, true), Apply);
        assert_eq!(action("other", true, false, false, true), Invalid);
    }
}
