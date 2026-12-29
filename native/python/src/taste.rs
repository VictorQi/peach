use peach_catalog::taste::{self, Dashboard, Watch, Window};
use pyo3::{
    prelude::*,
    types::{PyDict, PyList},
};
use std::collections::{BTreeMap, HashMap, HashSet};

type Obj<'py> = Bound<'py, PyAny>;
type Ref<'a, 'py> = &'a Obj<'py>;
type Dict<'py> = Bound<'py, PyDict>;

fn folded(value: Ref<'_, '_>) -> PyResult<String> {
    value.call_method0("casefold")?.extract()
}

fn read_assets(
    view: &mut Dashboard,
    db: Ref<'_, '_>,
    cut: Option<f64>,
    epoch: Ref<'_, '_>,
    excluded: HashSet<i64>,
) -> PyResult<()> {
    let mut sources = Vec::new();
    for row in db.call_method1("execute", (taste::WATCHES,))?.try_iter()? {
        let row = row?;
        if let Some(first) = cut {
            let stamp = epoch.call1((row.get_item(8)?,))?.extract::<Option<f64>>()?;
            if stamp.is_none_or(|value| value < first) {
                continue;
            }
        }
        let id = row.get_item(0)?.extract::<i64>()?;
        view.add_asset(
            id,
            Watch {
                plays: row.get_item(3)?.extract()?,
                seconds: row.get_item(4)?.extract()?,
                repeats: row.get_item(5)?.extract()?,
                rating: row.get_item(6)?.extract()?,
                feedback: row.get_item(7)?.extract()?,
                liked: row.get_item(9)?.is_truthy()?,
            },
        );
        sources.push((id, row.get_item(1)?, row.get_item(2)?));
    }
    for batch in sources.chunks(800) {
        let ids = batch.iter().map(|r| r.0).collect::<Vec<_>>();
        for row in db
            .call_method1("execute", (taste::links(ids.len()), ids))?
            .try_iter()?
        {
            let row = row?;
            let eid = row.get_item(1)?.extract::<i64>()?;
            if excluded.contains(&eid) {
                continue;
            }
            view.link(
                row.get_item(0)?.extract()?,
                eid,
                row.get_item(2)?.extract()?,
                &folded(&row.get_item(4)?)?,
                row.get_item(3)?.extract()?,
            );
        }
    }
    for (id, creator, studio) in sources {
        for (kind, value) in [("creator", creator), ("studio", studio)] {
            if value.is_truthy()? {
                let label = value.str()?.call_method0("strip")?;
                view.fallback(id, kind, &folded(&label)?, label.extract()?);
            }
        }
    }
    Ok(())
}

#[pyfunction]
pub fn taste_dashboard<'py>(
    db: Ref<'_, 'py>,
    excluded: HashSet<i64>,
    since: Option<f64>,
    exclude_disliked: bool,
    epoch: Ref<'_, 'py>,
    web: &Dict<'py>,
) -> PyResult<Dict<'py>> {
    let py = db.py();
    let mut view = Dashboard::default();
    view.exclude_disliked = exclude_disliked;
    read_assets(&mut view, db, since, epoch, excluded)?;
    for (kind, values) in web.iter() {
        let kind: &str = kind.extract()?;
        for (label, count) in values.cast::<PyDict>()?.iter() {
            view.web(
                kind,
                folded(&label)?.trim(),
                label.extract()?,
                count.extract()?,
            );
        }
    }
    let (assets, tagged, identified) = view.coverage();
    let data = PyDict::new(py);
    data.set_item("assets", assets)?;
    data.set_item("seconds", view.seconds)?;
    data.set_item("liked", view.liked)?;
    data.set_item("disliked", view.disliked)?;
    data.set_item(
        "coverage",
        BTreeMap::from([
            ("tagged", tagged),
            ("identified", identified),
            ("untagged", assets - tagged),
            ("unidentified", assets - identified),
        ]),
    )?;
    let ranks = PyDict::new(py);
    for (kind, rows) in py.detach(move || view.finish()) {
        let items = PyList::empty(py);
        for rank in rows {
            let item = PyDict::new(py);
            item.set_item("name", rank.name)?;
            item.set_item("score", rank.score)?;
            item.set_item("web_visits", rank.visits)?;
            item.set_item("peach_score", rank.peach_score)?;
            item.set_item("peach_items", rank.plays)?;
            item.set_item("entity_id", rank.id)?;
            item.set_item("representative_asset_id", rank.asset)?;
            items.append(item)?;
        }
        ranks.set_item(kind, items)?;
    }
    data.set_item("ranks", ranks)?;
    Ok(data)
}

// Counter.most_common preserves the first appearance when counts tie.
#[derive(Default)]
struct Counts(HashMap<String, (usize, usize)>);
impl Counts {
    fn add(&mut self, key: &str) {
        let order = self.0.len();
        self.0.entry(key.to_owned()).or_insert((order, 0)).1 += 1;
    }
    fn rows<'py>(self, py: Python<'py>) -> PyResult<Dict<'py>> {
        let mut rows = self.0.into_iter().collect::<Vec<_>>();
        rows.sort_unstable_by_key(|(_, v)| v.0);
        let data = PyDict::new(py);
        for (name, (_, count)) in rows {
            data.set_item(name, count)?;
        }
        Ok(data)
    }
}

#[pyfunction]
pub fn taste_window<'py>(
    visited: Ref<'_, 'py>,
    bookmarks: Ref<'_, 'py>,
    rows: Ref<'_, 'py>,
    since: Option<&str>,
) -> PyResult<Dict<'py>> {
    let py = visited.py();
    let mut window = Window::default();
    for stamp in visited.try_iter()? {
        window.visit(stamp?.extract()?, since);
    }
    let result = PyDict::new(py);
    result.set_item("visits", window.count)?;
    result.set_item("range_start", window.start)?;
    result.set_item("range_end", window.end)?;
    let mut n = 0usize;
    for timestamp in bookmarks.try_iter()? {
        if timestamp?.extract::<&str>()? >= since.unwrap_or_default() {
            n += 1;
        }
    }
    result.set_item("bookmarks", n)?;
    let mut activity = peach_catalog::stats::Activity::default();
    let mut domains = Counts::default();
    let mut marked = Counts::default();
    let mut tags = Counts::default();
    let mut marked_tags = Counts::default();
    let mut creators = Counts::default();
    let mut marked_creators = Counts::default();
    let mut categories = Counts::default();
    let mut sources: HashMap<String, Counts> = HashMap::new();
    let mut order = Vec::new();
    for row in rows.try_iter()? {
        let row = row?;
        if row.getattr("visited_at")?.extract::<&str>()? < since.unwrap_or_default() {
            continue;
        }
        let bookmark = row.getattr("bookmark")?.extract::<bool>()?;
        let domain = row.getattr("domain")?.extract::<String>()?;
        domains.add(&domain);
        if bookmark {
            marked.add(&domain);
        } else {
            let (day, hour) = row.getattr("hour")?.extract::<(u8, u8)>()?;
            activity.record(row.getattr("day")?.extract()?, day, hour);
        }
        for label in row.getattr("tags")?.try_iter()? {
            let label = label?;
            let tag = label.extract::<&str>()?;
            tags.add(tag);
            if bookmark {
                marked_tags.add(tag);
            }
        }
        for creator in row.getattr("creators")?.try_iter()? {
            let creator = creator?;
            let name = creator.extract::<&str>()?;
            creators.add(name);
            if bookmark {
                marked_creators.add(name);
            }
            let key = folded(&creator)?.trim().to_owned();
            sources
                .entry(key.clone())
                .or_insert_with(|| {
                    order.push(key);
                    Counts::default()
                })
                .add(&domain);
        }
        for category in row.getattr("categories")?.try_iter()? {
            categories.add(category?.extract()?);
        }
    }
    result.set_item("days", activity.days)?;
    result.set_item("hours", activity.hours)?;
    for (key, counts) in [
        ("tags", tags),
        ("domains", domains),
        ("creators", creators),
        ("categories", categories),
        ("bookmark_domains", marked),
        ("bookmark_tags", marked_tags),
        ("bookmark_creators", marked_creators),
    ] {
        result.set_item(key, counts.rows(py)?)?;
    }
    let by_creator = PyDict::new(py);
    for creator in order {
        if let Some(counts) = sources.remove(&creator) {
            by_creator.set_item(creator, counts.rows(py)?)?;
        }
    }
    result.set_item("creator_domains", by_creator)?;
    Ok(result)
}

use std::collections::BTreeSet;

#[derive(Default)]
struct Span {
    stamps: Window,
    days: HashSet<String>,
}
impl Span {
    fn record(&mut self, s: &str) {
        self.days.insert(s.chars().take(10).collect());
        if !s.is_empty() {
            self.stamps.visit(s, None);
        }
    }
    fn payload<'py>(&self, py: Python<'py>) -> PyResult<Dict<'py>> {
        let out = PyDict::new(py);
        out.set_item("count", self.stamps.count)?;
        out.set_item("first_at", &self.stamps.start)?;
        out.set_item("last_at", &self.stamps.end)?;
        Ok(out)
    }
}

type Visit = (String, String, String);
type Download = (String, String);
#[pyfunction]
pub fn taste_signals<'py>(
    person: bool,
    visits: Vec<Visit>,
    downloads: Vec<Download>,
    wants: Ref<'_, 'py>,
    follows: usize,
    assets: Ref<'_, 'py>,
) -> PyResult<Dict<'py>> {
    let py = assets.py();
    let result = PyDict::new(py);
    let mut browse = Span::default();
    let mut labels = BTreeSet::new();
    let mut pages = 0_usize;
    for (stamp, kind, key) in visits {
        browse.record(&stamp);
        if person && kind == "performer" {
            pages += 1;
        }
        if (person && kind == "work") || (!person && !key.is_empty()) {
            labels.insert(key);
        }
    }
    let data = browse.payload(py)?;
    if person {
        data.set_item("pages", pages)?;
        data.set_item("works", labels.len())?;
        data.set_item("days", browse.days.len())?;
    } else {
        data.set_item("sites", labels.into_iter().collect::<Vec<_>>())?;
    }
    result.set_item("browse", data)?;
    let mut download = Span::default();
    let mut keys = HashSet::new();
    for (key, stamp) in downloads {
        keys.insert(key);
        download.record(&stamp);
    }
    let data = download.payload(py)?;
    if person {
        data.set_item("works", keys.len())?;
    } else {
        data.set_item("days", download.days.len())?;
    }
    result.set_item("download", data)?;
    if person {
        result.set_item(
            "want",
            BTreeMap::from([("count", wants.extract::<usize>()?)]),
        )?;
    } else {
        let mut wanted = Span::default();
        let mut state = None;
        for row in wants.try_iter()? {
            let row = row?;
            if state.is_none() {
                state = Some(row.get_item("state")?);
            }
            wanted.record(row.get_item("created_at")?.extract()?);
        }
        let data = wanted.payload(py)?;
        data.set_item("state", state)?;
        result.set_item("want", data)?;
    }
    result.set_item("follow", BTreeMap::from([("count", follows)]))?;
    let mut seconds = 0.0_f64;
    let mut comp = 0.0_f64;
    let mut plays = 0_i128;
    let mut disliked = 0_usize;
    let mut last: Option<Obj<'py>> = None;
    for row in assets.try_iter()? {
        let row = row?;
        plays += row
            .get_item("play_count")?
            .extract::<Option<i64>>()?
            .unwrap_or_default() as i128;
        let value = row
            .get_item("play_seconds")?
            .extract::<Option<f64>>()?
            .unwrap_or_default();
        let next = seconds + value;
        comp += if seconds.abs() >= value.abs() {
            (seconds - next) + value
        } else {
            (value - next) + seconds
        };
        seconds = next;
        if row.get_item("feedback")?.eq("dislike")? {
            disliked += 1;
        }
        let stamp = row.get_item("last_played")?;
        if stamp.is_truthy()?
            && match &last {
                None => true,
                Some(old) => stamp.gt(old)?,
            }
        {
            last = Some(stamp);
        }
    }
    let watch = PyDict::new(py);
    watch.set_item("assets", assets.len()?)?;
    watch.set_item("play_count", plays)?;
    watch.set_item(
        "play_seconds",
        format!("{:.1}", seconds + comp)
            .parse::<f64>()
            .expect("decimal f64"),
    )?;
    watch.set_item("last_at", last)?;
    watch.set_item("disliked", disliked)?;
    result.set_item("watch", watch)?;
    Ok(result)
}
