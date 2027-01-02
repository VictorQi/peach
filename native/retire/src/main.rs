//! 独立的 Peach 入口。仅按显式命令运行，不启动旧版宿主。
#![forbid(unsafe_code)]

mod access;
mod catalog;
mod jobs;
mod ledger;
mod library;
mod playback;
mod preferences;
mod recovery;
mod scanner;
mod settings;
mod setup;
mod web;

use clap::{Parser, ValueEnum};
use std::{path::PathBuf, process::ExitCode};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error + Send + Sync>>;

#[derive(Parser)]
#[command(name = "peach")]
enum Command {
    /// Run the local Peach service
    Serve {
        #[arg(long, default_value = "127.0.0.1")]
        host: String,
        #[arg(long, default_value_t = 8900)]
        port: u16,
        #[arg(long)]
        db: Option<PathBuf>,
        /// Stop when the supervising process closes the input pipe
        #[arg(long)]
        stop_on_eof: bool,
    },
    /// Inspect or apply SQLite migrations
    Migrate {
        #[arg(value_enum, default_value_t = Action::Status)]
        action: Action,
        #[arg(long)]
        db: Option<PathBuf>,
        #[arg(long)]
        yes: bool,
    },
}

#[derive(Clone, Copy, ValueEnum, PartialEq)]
enum Action {
    Status,
    Upgrade,
}

fn run() -> Result<()> {
    let command = Command::parse();
    let settings = settings::Settings::load()?;
    match command {
        Command::Serve {
            host,
            port,
            db,
            stop_on_eof,
        } => {
            let path = db.unwrap_or_else(|| settings.database());
            web::serve(settings, path, &host, port, stop_on_eof)
        }
        Command::Migrate { action, db, yes } => {
            let path = db.unwrap_or_else(|| settings.database());
            ledger::migrate(&settings, &path, action, yes)
        }
    }
}

fn main() -> ExitCode {
    match run() {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("{error}");
            ExitCode::FAILURE
        }
    }
}
