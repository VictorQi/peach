//! 将原账本的 SQL 与校验值一起编入程序，不从运行目录加载脚本。
#![forbid(unsafe_code)]

use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::io::Write;
use std::path::PathBuf;
use std::{env, fs, io};

fn main() -> io::Result<()> {
    let directory = "../../migrations";
    println!("cargo:rerun-if-changed={directory}");
    let mut entries = BTreeMap::new();
    for entry in fs::read_dir(directory)? {
        let path = entry?.path();
        let Some((version, name)) = path
            .file_name()
            .and_then(|s| s.to_str())
            .and_then(|s| s.strip_suffix(".sql"))
            .and_then(|s| s.split_once('_'))
        else {
            continue;
        };
        if version.len() != 4 || !version.bytes().all(|b| b.is_ascii_digit()) {
            continue;
        }
        // 与原宿主的文本模式一致，Windows 检出不改变已登记的校验值。
        let sql = fs::read_to_string(&path)?
            .replace("\r\n", "\n")
            .replace('\r', "\n");
        let mut checksum = String::with_capacity(64);
        for byte in Sha256::digest(sql.as_bytes()) {
            use std::fmt::Write;
            write!(checksum, "{byte:02x}").map_err(io::Error::other)?;
        }
        if entries
            .insert(version.to_owned(), (name.to_owned(), sql, checksum))
            .is_some()
        {
            return Err(io::Error::other(format!("duplicate migration {version}")));
        }
    }
    if entries.is_empty() {
        return Err(io::Error::other("missing migrations"));
    }
    let out = PathBuf::from(env::var_os("OUT_DIR").ok_or_else(|| io::Error::other("OUT_DIR"))?);
    let mut file = fs::File::create(out.join("migrations.rs"))?;
    writeln!(file, "&[")?;
    for (version, (name, sql, checksum)) in entries {
        writeln!(
            file,
            "Migration {{ version: {version:?}, name: {name:?}, sql: {sql:?}, checksum: {checksum:?} }},"
        )?;
    }
    writeln!(file, "]")?;
    println!("cargo:rerun-if-changed=../../web");
    let mut files = Vec::new();
    let mut dirs = vec![PathBuf::from("../../web")];
    while let Some(dir) = dirs.pop() {
        for entry in fs::read_dir(dir)? {
            let entry = entry?;
            let path = entry.path();
            let kind = entry.file_type()?;
            if kind.is_dir() {
                dirs.push(path);
            } else if kind.is_file() {
                files.push(path);
            }
        }
    }
    files.sort();
    let mut assets = fs::File::create(out.join("assets.rs"))?;
    let mut css = fs::File::create(out.join("app.css"))?;
    writeln!(assets, "&[")?;
    for path in files {
        let name = path
            .strip_prefix("../../web")
            .map_err(io::Error::other)?
            .to_string_lossy()
            .replace('\\', "/");
        if name.starts_with("css/") && name.ends_with(".css") {
            css.write_all(&fs::read(&path)?)?;
        } else if name == "board.css" || name.starts_with("dist/") || name.starts_with("vendor/") {
            let name = format!("/{name}");
            let source = fs::canonicalize(path)?;
            writeln!(assets, "({name:?}, include_bytes!({source:?})),")?;
        }
    }
    writeln!(
        assets,
        r#"("/app.css", include_bytes!(concat!(env!("OUT_DIR"), "/app.css"))),]"#
    )
}
