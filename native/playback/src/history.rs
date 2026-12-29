//! Play starts refresh the catalog once. Heartbeats touch only the progress columns of migration 0054.
pub const START: &str =
    "UPDATE asset SET play_count=COALESCE(play_count,0)+1, last_played=? WHERE id=?";
pub const PREVIOUS: &str = "SELECT play_seconds,max_reached,seek_count FROM asset WHERE id=?";
pub const SAVE: &str = "UPDATE asset SET play_seconds=?, leave_ratio=COALESCE(?,leave_ratio), \
    max_reached=?, seek_count=?, last_played=? WHERE id=?";

pub struct Progress {
    pub seconds: f64,
    pub maximum: f64,
    pub seeks: i64,
}

pub struct Heartbeat {
    pub position: f64,
    pub duration: f64,
    pub delta: f64,
    pub ended: bool,
    pub seeks: i64,
}

pub struct Update {
    pub progress: Progress,
    pub ratio: Option<f64>,
    pub real: Option<f64>,
}

impl Progress {
    pub fn advance(self, event: Heartbeat) -> Option<Update> {
        let Heartbeat {
            position,
            duration,
            delta,
            ended,
            seeks,
        } = event;
        if position < 0.
            || duration < 0.
            || ![position, duration, delta, self.seconds, self.maximum]
                .into_iter()
                .all(f64::is_finite)
        {
            return None;
        }
        let seconds = self.seconds + delta.max(0.);
        let ratio = if ended {
            Some(1.)
        } else {
            (duration > 0.).then(|| (position / duration).min(1.))
        };
        let real = (duration > 0.).then(|| seconds / duration);
        if !seconds.is_finite() || real.is_some_and(|r| !r.is_finite()) {
            return None;
        }
        Some(Update {
            ratio,
            real,
            progress: Progress {
                seconds,
                maximum: self.maximum.max(ratio.unwrap_or(0.)),
                seeks: self.seeks.checked_add(seeks.max(0))?,
            },
        })
    }
}

pub fn recent(region: &str, posts: &str) -> (String, String) {
    (
        format!(
            "SELECT a.id,a.name,a.catalog_title,a.original_title,a.creator,a.studio,a.code,a.region,a.snapshot_path,\
        a.release_date,a.duration,a.leave_ratio,{region} AS effective_region \
        FROM asset a WHERE medium='video' \
        AND disposal IS NULL AND COALESCE(location,'')<>'online' AND last_played IS NOT NULL \
        ORDER BY CAST(last_played AS REAL) DESC LIMIT 16"
        ),
        format!(
            "{posts} JOIN follow_playback fp ON fp.follow_item_id=i.id ORDER BY fp.last_played DESC LIMIT 12"
        ),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn seeking_back_never_loses_high_water_or_adds_a_negative_duration() {
        let mut state = Progress {
            seconds: 0.,
            maximum: 0.,
            seeks: 0,
        };
        for n in 0..4096 {
            let event = Heartbeat {
                position: f64::from(n * 19 % 503),
                duration: f64::from(n % 401),
                delta: f64::from(n % 5 - 2),
                seeks: i64::from(n % 3 - 1),
                ended: n % 109 == 108,
            };
            let (seconds, maximum, seeks) = (state.seconds, state.maximum, state.seeks);
            let update = state.advance(event).unwrap();
            state = update.progress;
            assert!(state.maximum >= maximum && state.maximum <= 1.);
            assert!(state.seconds >= seconds && state.seeks >= seeks);
            assert_eq!(update.real.is_none(), n % 401 == 0);
        }
    }
}
