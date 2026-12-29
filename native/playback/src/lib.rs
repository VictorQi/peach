#![forbid(unsafe_code)]
//! Browser compatibility, finite VOD plans and cancellable local slices.
pub mod captions;
pub mod encoder;
pub mod encoding;
pub mod grant;
pub mod history;
pub mod hls;
pub mod ipc;
pub mod job;
pub mod loudness;
pub mod memory;
pub mod player;
pub mod segment;
pub mod tracks;

#[derive(Clone, Copy)]
pub struct Tracks<'a> {
    pub video: &'a str,
    pub pixels: &'a str,
    pub audio: &'a str,
    pub decode_order: bool,
    pub tag: &'a str,
}

#[derive(Debug, PartialEq, Eq)]
pub enum Processing {
    Copy,
    Audio,
    Transcode,
}

impl Processing {
    pub fn name(self) -> &'static str {
        match self {
            Self::Copy => "copy",
            Self::Audio => "audio",
            Self::Transcode => "transcode",
        }
    }
}

pub struct Playback {
    pub decodable: bool,
    pub compatible: bool,
    pub original: bool,
    pub remux: bool,
    pub processing: Processing,
}

pub fn capabilities(raw: &str) -> impl Iterator<Item = &str> {
    raw.split(',')
        .filter(|v| matches!(*v, "hevc" | "hevc10" | "hev1"))
}

pub fn assess(suffix: &str, tracks: Tracks<'_>, browser: &[String]) -> Playback {
    let Tracks {
        video,
        pixels,
        audio,
        decode_order,
        tag,
    } = tracks;
    let has = |name: &str| browser.iter().any(|flag| flag == name);
    let eight = matches!(pixels, "yuv420p" | "yuvj420p");
    let decodable = match video {
        "h264" => eight,
        "hevc" => {
            has("hevc")
                && !matches!(tag, "dvhe" | "dvh1")
                && (eight || pixels == "yuv420p10le" && has("hevc10"))
        }
        _ => false,
    };
    let mp4_audio = matches!(audio, "" | "aac" | "mp3");
    let ogg_audio = matches!(audio, "" | "opus" | "vorbis");
    let compatible = match suffix {
        ".mp4" | ".m4v" => {
            decodable
                && mp4_audio
                && !decode_order
                && (video != "hevc" || tag != "hev1" || has("hev1"))
        }
        ".webm" => matches!(video, "vp8" | "vp9" | "av1") && ogg_audio,
        _ => video == "theora" && ogg_audio,
    };
    let original = matches!(suffix, ".mp4" | ".m4v" | ".mkv")
        && decodable
        && !decode_order
        && (mp4_audio || ogg_audio || audio == "flac");
    let remux = decodable
        && match suffix {
            ".mp4" | ".m4v" => video == "hevc" && !decode_order && !compatible,
            ".ts" | ".m2ts" | ".mts" | ".mkv" | ".mov" | ".avi" => true,
            _ => false,
        };
    let processing = if video != "h264" || !eight || decode_order {
        Processing::Transcode
    } else if mp4_audio {
        Processing::Copy
    } else {
        Processing::Audio
    };
    Playback {
        decodable,
        compatible,
        original,
        remux,
        processing,
    }
}

#[cfg(test)]
mod tests;
