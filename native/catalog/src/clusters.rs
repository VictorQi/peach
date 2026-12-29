use super::parts::{File, marker};
use std::collections::HashMap;

#[derive(Clone, Copy, Default)]
struct Span(Option<(f64, f64)>);
impl Span {
    fn add(&mut self, duration: f64) {
        if duration > 0.0 {
            self.0 = Some(match self.0 {
                Some((lo, hi)) => (lo.min(duration), hi.max(duration)),
                None => (duration, duration),
            });
        }
    }
    fn fits(self) -> bool {
        self.0
            .is_none_or(|(lo, hi)| hi - lo <= 15.0f64.max(hi * 0.10))
    }
}

fn find(home: &mut [usize], mut ix: usize) -> usize {
    while home[ix] != ix {
        home[ix] = home[home[ix]];
        ix = home[ix];
    }
    ix
}

// Match like-named copies without letting a file of unknown length join two
// incompatible releases. Each set keeps its observed range of durations.
fn combine(files: &[File], clusters: Vec<Vec<usize>>) -> Vec<Vec<usize>> {
    let mut home: Vec<_> = (0..clusters.len()).collect();
    let mut first = HashMap::new();
    let mut durations: HashMap<&str, Span> = HashMap::new();
    let mut spans = vec![Span::default(); clusters.len()];
    for (ix, group) in clusters.iter().enumerate() {
        for &i in group {
            let f = &files[i];
            spans[ix].add(f.seconds);
            durations.entry(&f.stem).or_default().add(f.seconds);
        }
    }
    for (ix, group) in clusters.iter().enumerate() {
        let missing = spans[ix].0.is_none();
        for &i in group {
            let name = files[i].stem.as_str();
            if name.is_empty() {
                continue;
            }
            let earlier = *first.entry(name).or_insert(ix);
            let (a, b) = (find(&mut home, earlier), find(&mut home, ix));
            if a == b || (missing && !durations[name].fits()) {
                continue;
            }
            let mut merged = spans[a];
            if let Some((lo, hi)) = spans[b].0 {
                merged.add(lo);
                merged.add(hi);
            }
            if merged.fits() {
                home[b] = a;
                spans[a] = merged;
            }
        }
    }
    let mut result = vec![Vec::new(); clusters.len()];
    for (ix, group) in clusters.into_iter().enumerate() {
        result[find(&mut home, ix)].extend(group);
    }
    result.into_iter().filter(|g| !g.is_empty()).collect()
}

pub fn clusters(files: &[File], input: &[usize]) -> Vec<Vec<usize>> {
    let mut known: Vec<_> = input
        .iter()
        .copied()
        .filter(|&i| files[i].seconds > 0.0)
        .collect();
    known.sort_by(|&a, &b| files[a].seconds.total_cmp(&files[b].seconds));
    let mut groups: Vec<Vec<usize>> = Vec::new();
    let mut labels: Vec<String> = Vec::new();
    let mut start = 0;
    for i in known {
        let part = marker(&files[i].name);
        let mut chosen = None;
        for (j, group) in groups.iter().enumerate().skip(start) {
            let reference = files[group[0]].seconds;
            if files[i].seconds - reference > 15.0f64.max(reference * 0.005) {
                start = j + 1;
                continue;
            }
            if part.is_empty() || labels[j].is_empty() || labels[j] == part {
                chosen = Some(j);
                break;
            }
        }
        if let Some(j) = chosen {
            groups[j].push(i);
            if !part.is_empty() {
                labels[j] = part;
            }
        } else {
            groups.push(vec![i]);
            labels.push(part);
        }
    }
    groups.extend(
        input
            .iter()
            .copied()
            .filter(|&i| files[i].seconds <= 0.0 || files[i].seconds.is_nan())
            .map(|i| vec![i]),
    );
    combine(files, groups)
}
