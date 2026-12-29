//! The player sends partial settings. Only the position has a client clock.
use serde_json::{Map, Value, json};

type Fields = Map<String, Value>;
type Result<T> = std::result::Result<T, &'static str>;

pub struct Track {
    pub key: String,
    pub name: String,
    pub text: String,
}

impl Track {
    fn parse(value: Value) -> Result<Self> {
        let Value::Object(mut row) = value else {
            return Err("invalidTrack");
        };
        let mut take = |field| match row.remove(field) {
            Some(Value::String(value)) => Ok(value),
            _ => Err("invalidTrackContent"),
        };
        let (key, name, text) = (take("key")?, take("name")?, take("text")?);
        if !(1..=1024).contains(&key.chars().count())
            || !(1..=512).contains(&name.chars().count())
            || !text.starts_with("WEBVTT")
            || text.len() > 8 * 1024 * 1024
        {
            return Err("invalidTrackContent");
        }
        Ok(Self { key, name, text })
    }
}

fn valid_style(name: &str, value: &Value) -> bool {
    let Some(value) = value.as_str() else {
        return false;
    };
    match name {
        "font" => matches!(
            value,
            "sans" | "mono" | "serif" | "mono-serif" | "casual" | "cursive" | "small-caps"
        ),
        "size" => matches!(value, "50" | "75" | "100" | "150" | "200" | "300" | "400"),
        "color" | "background" | "window" => matches!(
            value,
            "white" | "yellow" | "green" | "cyan" | "blue" | "magenta" | "red" | "black"
        ),
        "opacity" => matches!(value, "25" | "50" | "75" | "100"),
        "backgroundOpacity" | "windowOpacity" => matches!(value, "0" | "25" | "50" | "75" | "100"),
        "edge" => matches!(
            value,
            "none" | "raised" | "depressed" | "outline" | "shadow"
        ),
        _ => false,
    }
}

fn valid_position(position: &Value, now: u64) -> bool {
    position.as_object().is_some_and(|p| p.len() == 2)
        && position["seconds"]
            .as_f64()
            .is_some_and(|s| (0.0..=604800.).contains(&s))
        && position["updated_at"]
            .as_u64()
            .is_some_and(|t| t > 0 && t <= now.saturating_add(600_000))
}

fn valid_offset(key: &str, offset: &Value) -> bool {
    key.chars().count() <= 1024
        && ["file:", "subtitlecat:", "sidecar:", "native:"]
            .iter()
            .any(|p| key.starts_with(p))
        && offset
            .as_i64()
            .is_some_and(|v| (-60_000..=60_000).contains(&v))
}

fn builtin(key: &str) -> bool {
    if key.starts_with("native:") {
        return true;
    }
    let Some(id) = key.strip_prefix("sidecar:") else {
        return false;
    };
    if let Some(hash) = id.strip_prefix("local:") {
        return hash.len() == 64
            && hash
                .bytes()
                .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase());
    }
    !id.is_empty() && !id.starts_with('0') && id.bytes().all(|b| b.is_ascii_digit())
}

fn validate(p: &Fields, now: u64) -> Result<()> {
    if p.is_empty()
        || p.keys().any(|k| {
            !matches!(
                k.as_str(),
                "selected"
                    | "track"
                    | "position"
                    | "caption_style"
                    | "rotation"
                    | "rate"
                    | "quality_pixels"
                    | "subtitle_offsets"
            )
        })
    {
        return Err("invalidFields");
    }
    if p.contains_key("track") && !p.contains_key("selected") {
        return Err("chooseSubtitle");
    }
    if let Some(v) = p.get("rotation")
        && !matches!(v.as_u64(), Some(0 | 90 | 180 | 270))
    {
        return Err("invalidRotation");
    }
    if let Some(v) = p.get("rate")
        && !v.as_f64().is_some_and(|r| (0.25..=3.).contains(&r))
    {
        return Err("invalidRate");
    }
    if let Some(v) = p.get("quality_pixels")
        && !matches!(v.as_u64(), Some(0..=16384))
    {
        return Err("invalidQuality");
    }
    if let Some(v) = p.get("caption_style")
        && !v
            .as_object()
            .is_some_and(|f| f.iter().all(|(k, v)| valid_style(k, v)))
    {
        return Err("invalidCaptionStyle");
    }
    if let Some(v) = p.get("position")
        && !valid_position(v, now)
    {
        return Err("invalidPosition");
    }
    if let Some(v) = p.get("subtitle_offsets")
        && !v
            .as_object()
            .is_some_and(|f| f.iter().all(|(k, v)| valid_offset(k, v)))
    {
        return Err("invalidOffsets");
    }
    if let Some(v) = p.get("selected")
        && !v.is_null()
        && !v.as_str().is_some_and(|k| k.chars().count() <= 1024)
    {
        return Err("invalidSelection");
    }
    Ok(())
}

pub struct Patch {
    fields: Fields,
    pub track: Option<Track>,
}

impl Patch {
    pub fn parse(raw: &str, now: u64) -> Result<Self> {
        let mut fields: Fields = serde_json::from_str(raw).map_err(|_| "invalidFields")?;
        validate(&fields, now)?;
        let track = fields
            .remove("track")
            .filter(|v| !v.is_null())
            .map(Track::parse)
            .transpose()?;
        Ok(Self { fields, track })
    }

    // Resolve staleness against the latest committed manifest while the host owns the file lock.
    pub fn apply(&self, current: &str, filename: Option<&str>) -> Result<Option<String>> {
        let mut value: Fields = serde_json::from_str(current).map_err(|_| "invalidFields")?;
        let tracks = value
            .get_mut("tracks")
            .and_then(Value::as_array_mut)
            .ok_or("invalidTrack")?;
        if let Some(key) = self.fields.get("selected").and_then(Value::as_str)
            && !builtin(key)
            && !self.track.as_ref().is_some_and(|t| t.key == key)
            && !tracks.iter().any(|row| row["key"] == key)
        {
            return Err("selectionNotSaved");
        }
        if let Some(track) = &self.track {
            let file = filename.ok_or("invalidTrack")?;
            tracks.retain(|row| row["key"] != track.key);
            tracks.push(json!({"key":track.key,"name":track.name,"file":file}));
        }
        let mut changed = false;
        for (key, next) in &self.fields {
            match key.as_str() {
                "position" => {
                    let stamp = value
                        .get("position")
                        .and_then(|p| p["updated_at"].as_u64())
                        .unwrap_or(0);
                    if next["updated_at"].as_u64() <= Some(stamp) {
                        continue;
                    }
                }
                "selected" => {
                    value.insert("selection_explicit".into(), Value::Bool(true));
                }
                "caption_style" | "subtitle_offsets" => {
                    let merged = value
                        .entry(key.clone())
                        .or_insert_with(|| json!({}))
                        .as_object_mut()
                        .ok_or("invalidFields")?;
                    for (name, v) in next.as_object().ok_or("invalidFields")? {
                        if key == "subtitle_offsets" && v.as_i64() == Some(0) {
                            merged.remove(name);
                        } else {
                            merged.insert(name.clone(), v.clone());
                        }
                    }
                    changed = true;
                    continue;
                }
                _ => {}
            }
            changed = true;
            value.insert(key.clone(), next.clone());
        }
        Ok(changed.then(|| Value::Object(value).to_string()))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn replayed_positions_never_replace_the_greatest_accepted_timestamp() {
        let mut state = json!({"tracks":[],"selected":null,"selection_explicit":false}).to_string();
        let (mut seed, mut latest) = (0xFEDCBA98u32, 0u64);
        for _ in 0..4096 {
            seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
            let stamp = u64::from(seed % 5000 + 1);
            let delta = json!({"position":{"seconds": seed % 7200, "updated_at":stamp}});
            let result = Patch::parse(&delta.to_string(), 5000)
                .unwrap()
                .apply(&state, None)
                .unwrap();
            assert_eq!(result.is_some(), stamp > latest);
            if let Some(updated) = result {
                state = updated;
                latest = stamp;
            }
            let current: Value = serde_json::from_str(&state).unwrap();
            assert_eq!(current["position"]["updated_at"], latest);
        }
    }
}
