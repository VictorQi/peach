//! Strict caption decoding. The browser encodings include extensions beyond the original codecs.
use encoding_rs::{BIG5, Encoding, GBK, SHIFT_JIS};
use std::borrow::Cow;

fn unicode(bytes: &[u8]) -> Option<String> {
    for (bom, little) in [([255, 254, 0, 0], true), ([0, 0, 254, 255], false)] {
        if let Some(raw) = bytes.strip_prefix(&bom) {
            let (units, rest) = raw.as_chunks::<4>();
            if !rest.is_empty() {
                return None;
            }
            return units
                .iter()
                .map(|&unit| {
                    char::from_u32(if little {
                        u32::from_le_bytes(unit)
                    } else {
                        u32::from_be_bytes(unit)
                    })
                })
                .collect();
        }
    }
    let (encoding, offset) = Encoding::for_bom(bytes)?;
    encoding
        .decode_without_bom_handling_and_without_replacement(&bytes[offset..])
        .map(Cow::into_owned)
}

pub fn decode(bytes: &[u8]) -> Option<Cow<'_, str>> {
    if bytes.len() > crate::captions::MAX_INPUT {
        return None;
    }
    if let Ok(text) = std::str::from_utf8(bytes) {
        return Some(Cow::Borrowed(text.strip_prefix('\u{feff}').unwrap_or(text)));
    }
    if let Some(text) = unicode(bytes) {
        return Some(Cow::Owned(text));
    }
    for encoding in [Legacy::Gbk, Legacy::Big5, Legacy::ShiftJis] {
        if let Some(text) = encoding.decode(bytes) {
            return Some(Cow::Owned(text));
        }
    }
    None
}

#[derive(Clone, Copy)]
enum Legacy {
    Gbk,
    Big5,
    ShiftJis,
}

impl Legacy {
    fn decode(self, bytes: &[u8]) -> Option<String> {
        let decoder = match self {
            Self::Gbk => GBK,
            Self::Big5 => BIG5,
            Self::ShiftJis => SHIFT_JIS,
        };
        let mut out = String::new();
        let mut start = 0;
        let mut i = 0;
        while i < bytes.len() {
            let first = bytes[i];
            if first < 0x80 || matches!(self, Self::ShiftJis) && (0xa1..=0xdf).contains(&first) {
                i += 1;
                continue;
            }
            let last = *bytes.get(i + 1)?;
            if !self.assigned(first, last) {
                return None;
            }
            if let Some(ch) = self.compatibility(u16::from_be_bytes([first, last])) {
                out.push_str(
                    &decoder
                        .decode_without_bom_handling_and_without_replacement(&bytes[start..i])?,
                );
                out.push(ch);
                start = i + 2;
            }
            i += 2;
        }
        let tail = decoder.decode_without_bom_handling_and_without_replacement(&bytes[start..])?;
        if start == 0 {
            return Some(tail.into_owned());
        }
        out.push_str(&tail);
        Some(out)
    }

    // Assigned double-byte ranges of the three strict codecs. Unassigned bytes try the next
    // encoding. In particular a GBK private-use decoding must not hide a traditional Chinese track.
    fn assigned(self, first: u8, last: u8) -> bool {
        match self {
            Self::Gbk => match first {
                0x81..=0xa0 | 0xb0..=0xd6 | 0xd8..=0xf7 => {
                    matches!(last, 0x40..=0x7e | 0x80..=0xfe)
                }
                0xa1 | 0xa3 => matches!(last, 0xa1..=0xfe),
                0xa2 => matches!(last, 0xa1..=0xaa | 0xb1..=0xe2 | 0xe5..=0xee | 0xf1..=0xfc),
                0xa4 => matches!(last, 0xa1..=0xf3),
                0xa5 => matches!(last, 0xa1..=0xf6),
                0xa6 => {
                    matches!(last, 0xa1..=0xb8 | 0xc1..=0xd8 | 0xe0..=0xeb | 0xee..=0xf2 | 0xf4..=0xf5)
                }
                0xa7 => matches!(last, 0xa1..=0xc1 | 0xd1..=0xf1),
                0xa8 => {
                    matches!(last, 0x40..=0x7e | 0x80..=0x95 | 0xa1..=0xbb | 0xbd..=0xbe | 0xc0 | 0xc5..=0xe9)
                }
                0xa9 => {
                    matches!(last, 0x40..=0x57 | 0x59..=0x5a | 0x5c | 0x60..=0x7e | 0x80..=0x88 | 0x96 | 0xa4..=0xef)
                }
                0xaa..=0xaf | 0xf8..=0xfd => matches!(last, 0x40..=0x7e | 0x80..=0xa0),
                0xd7 => matches!(last, 0x40..=0x7e | 0x80..=0xf9),
                0xfe => matches!(last, 0x40..=0x4f),
                _ => false,
            },
            Self::Big5 => match first {
                0xa1..=0xa2 | 0xa4..=0xc6 | 0xc9..=0xf8 => {
                    matches!(last, 0x40..=0x7e | 0xa1..=0xfe)
                }
                0xa3 => matches!(last, 0x40..=0x7e | 0xa1..=0xbf),
                0xc7 => matches!(last, 0x40..=0x7e | 0xa1..=0xfc),
                0xf9 => matches!(last, 0x40..=0x7e | 0xa1..=0xd5),
                _ => false,
            },
            Self::ShiftJis => match first {
                0x81 => {
                    matches!(last, 0x40..=0x7e | 0x80..=0xac | 0xb8..=0xbf | 0xc8..=0xce | 0xda..=0xe8 | 0xf0..=0xf7 | 0xfc)
                }
                0x82 => matches!(last, 0x4f..=0x58 | 0x60..=0x79 | 0x81..=0x9a | 0x9f..=0xf1),
                0x83 => matches!(last, 0x40..=0x7e | 0x80..=0x96 | 0x9f..=0xb6 | 0xbf..=0xd6),
                0x84 => matches!(last, 0x40..=0x60 | 0x70..=0x7e | 0x80..=0x91 | 0x9f..=0xbe),
                0x88 => matches!(last, 0x9f..=0xfc),
                0x89..=0x97 | 0x99..=0x9f | 0xe0..=0xe9 => {
                    matches!(last, 0x40..=0x7e | 0x80..=0xfc)
                }
                0x98 => matches!(last, 0x40..=0x72 | 0x9f..=0xfc),
                0xea => matches!(last, 0x40..=0x7e | 0x80..=0xa4),
                _ => false,
            },
        }
    }

    // Original Big5 and Shift_JIS differ from the web mappings for punctuation and kana.
    fn compatibility(self, pair: u16) -> Option<char> {
        char::from_u32(match self {
            Self::Gbk => return None,
            Self::Big5 => match pair {
                0xa145 => 0x2022,
                0xa14e => 0xff64,
                0xa1c2 => 0x203e,
                0xa1e3 => 0x223c,
                0xa1f2 => 0x2641,
                0xa1f3 => 0x2609,
                0xa241 => 0xff0f,
                0xa242 => 0xff3c,
                0xa244 => 0xa5,
                0xa246..=0xa247 => 0xa2 + u32::from(pair - 0xa246),
                0xc6a1 => 0x30fe,
                0xc6a2..=0xc6a3 => 0x309d + u32::from(pair - 0xc6a2),
                0xc6a4 => 0x3005,
                0xc6a5..=0xc6f7 => 0x3041 + u32::from(pair - 0xc6a5),
                0xc6f8..=0xc6fe => 0x30a1 + u32::from(pair - 0xc6f8),
                0xc740..=0xc77e => 0x30a8 + u32::from(pair - 0xc740),
                0xc7a1..=0xc7b0 => 0x30e7 + u32::from(pair - 0xc7a1),
                0xc7b1..=0xc7b2 => 0x414 + u32::from(pair - 0xc7b1),
                0xc7b3 => 0x401,
                0xc7b4..=0xc7ba => 0x416 + u32::from(pair - 0xc7b4),
                0xc7bb..=0xc7cd => 0x423 + u32::from(pair - 0xc7bb),
                0xc7ce => 0x451,
                0xc7cf..=0xc7e8 => 0x436 + u32::from(pair - 0xc7cf),
                0xc7e9..=0xc7f2 => 0x2460 + u32::from(pair - 0xc7e9),
                0xc7f3..=0xc7fc => 0x2474 + u32::from(pair - 0xc7f3),
                _ => return None,
            },
            Self::ShiftJis => match pair {
                0x8160 => 0x301c,
                0x8161 => 0x2016,
                0x817c => 0x2212,
                0x8191..=0x8192 => 0xa2 + u32::from(pair - 0x8191),
                0x81ca => 0xac,
                _ => return None,
            },
        })
    }
}
