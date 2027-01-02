//! 独立桌面入口。只控制本次启动的 Rust 子进程。
#![cfg_attr(windows, windows_subsystem = "windows")]

#[cfg(not(windows))]
fn main() -> std::process::ExitCode {
    eprintln!("the tray is only available on Windows");
    std::process::ExitCode::FAILURE
}

#[cfg(windows)]
mod windows;

#[cfg(windows)]
fn main() -> std::process::ExitCode {
    match windows::run() {
        Ok(()) => std::process::ExitCode::SUCCESS,
        Err(error) => {
            if !std::env::args_os().any(|v| v == "--no-open") {
                rfd::MessageDialog::new()
                    .set_title("Peach")
                    .set_description(&error)
                    .set_level(rfd::MessageLevel::Error)
                    .show();
            }
            eprintln!("{error}");
            std::process::ExitCode::FAILURE
        }
    }
}
