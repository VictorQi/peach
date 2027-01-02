use std::{
    env,
    io::{self, BufRead, BufReader, Write},
    net::{Ipv4Addr, SocketAddrV4},
    os::windows::process::CommandExt,
    path::{Path, PathBuf},
    process::{Child, Command, Stdio},
    ptr,
    sync::mpsc,
    thread,
    time::{Duration, Instant},
};
use tray_icon::{
    Icon, MouseButton, TrayIconBuilder, TrayIconEvent,
    menu::{Menu, MenuEvent, MenuItem},
};
use windows_sys::Win32::UI::WindowsAndMessaging::{
    DispatchMessageW, MSG, MsgWaitForMultipleObjects, PM_REMOVE, PeekMessageW, QS_ALLINPUT,
    TranslateMessage, WM_QUIT,
};

type Result<T> = std::result::Result<T, String>;

/// 只持有本次启动的句柄。服务不按进程名或端口查杀其他实例。
struct Service {
    child: Child,
    origin: String,
}

impl Service {
    fn start(exe: &Path, data: &Path) -> Result<Self> {
        let child = Command::new(exe)
            .args(["serve", "--port", "0", "--stop-on-eof"])
            .env("PEACH_DATA_ROOT", data)
            .env_remove("PEACH_TOKEN")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .creation_flags(0x08000000)
            .spawn()
            .map_err(|_| "无法启动同目录的 peach.exe，请检查解压后的文件。")?;
        let mut service = Self {
            child,
            origin: String::new(),
        };
        let stream = service.child.stdout.take().ok_or("服务未提供状态信息。")?;
        let (tx, rx) = mpsc::channel();
        thread::spawn(move || {
            let mut reader = BufReader::new(stream);
            let mut line = String::new();
            if reader.read_line(&mut line).is_ok() {
                let _ = tx.send(line);
            }
            let _ = io::copy(&mut reader, &mut io::sink());
        });
        let line = rx
            .recv_timeout(Duration::from_secs(15))
            .map_err(|_| "本机服务启动超时。")?;
        let address = line
            .trim()
            .strip_prefix("http://")
            .and_then(|s| s.parse::<SocketAddrV4>().ok())
            .filter(|addr| addr.ip() == &Ipv4Addr::LOCALHOST && addr.port() != 0)
            .ok_or("无法启动本机服务。请检查是否已打开试用版或数据目录需要恢复。")?;
        service.origin = format!("http://{address}");
        println!("{}", service.origin);
        let _ = io::stdout().flush();
        Ok(service)
    }

    fn open(&self, path: &str) -> Result<()> {
        let url = format!("{}{path}", self.origin);
        open::that(&url).map_err(|_| format!("无法打开默认浏览器，请访问 {url}。"))
    }
}

impl Drop for Service {
    fn drop(&mut self) {
        drop(self.child.stdin.take());
        let limit = Instant::now() + Duration::from_secs(15);
        while let Ok(None) = self.child.try_wait() {
            if Instant::now() >= limit {
                let _ = self.child.kill();
                break;
            }
            thread::sleep(Duration::from_millis(30));
        }
        let _ = self.child.wait();
    }
}

fn messages() -> bool {
    let mut msg = MSG::default();
    // SAFETY: 消息来自本线程队列，MSG 在整个分派期间有效。等待时没有额外句柄。
    unsafe {
        MsgWaitForMultipleObjects(0, ptr::null(), 0, 250, QS_ALLINPUT);
        while PeekMessageW(&mut msg, ptr::null_mut(), 0, 0, PM_REMOVE) != 0 {
            if msg.message == WM_QUIT {
                return false;
            }
            TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
    }
    true
}

pub fn run() -> Result<()> {
    let mut open_window = true;
    let mut stop_on_eof = false;
    for option in env::args_os().skip(1) {
        if option == "--no-open" {
            open_window = false;
        } else if option == "--stop-on-eof" {
            stop_on_eof = true;
        } else {
            return Err("无法识别启动参数。".into());
        }
    }
    let exe = env::current_exe()
        .map_err(|_| "无法定位程序目录。")?
        .with_file_name("peach.exe");
    let data = PathBuf::from(env::var_os("LOCALAPPDATA").ok_or("无法确定本机应用数据目录。")?)
        .join("Peach Native")
        .join("peach-data");
    if !data.is_absolute() {
        return Err("本机应用数据目录无效。".into());
    }
    let mut service = Service::start(&exe, &data)?;
    let home = MenuItem::new("打开馆藏", true, None);
    let tasks = MenuItem::new("任务中心", true, None);
    let quit = MenuItem::new("退出 Peach 试用版", true, None);
    let menu = Menu::with_items(&[&home, &tasks, &quit]).map_err(|_| "无法创建托盘菜单。")?;
    let image = image::load_from_memory(include_bytes!("../../../resources/peach-logo-64.png"))
        .map_err(|_| "无法读取托盘图标。")?
        .to_rgba8();
    let (width, height) = image.dimensions();
    let icon =
        Icon::from_rgba(image.into_raw(), width, height).map_err(|_| "托盘图标格式无效。")?;
    let _tray = TrayIconBuilder::new()
        .with_tooltip("Peach · Rust 试用版")
        .with_icon(icon)
        .with_menu(Box::new(menu))
        .with_menu_on_left_click(false)
        .build()
        .map_err(|_| "无法创建系统托盘图标。")?;
    let (stop, closed) = mpsc::channel();
    if stop_on_eof {
        thread::spawn(move || {
            let _ = io::copy(&mut io::stdin().lock(), &mut io::sink());
            let _ = stop.send(());
        });
    }
    if open_window {
        service.open("/")?;
    }
    let mut failures = 0;
    let mut started = Instant::now();
    while messages() && closed.try_recv().is_err() {
        while let Ok(event) = MenuEvent::receiver().try_recv() {
            if event.id == quit.id() {
                return Ok(());
            }
            if event.id == home.id() {
                service.open("/")?;
            }
            if event.id == tasks.id() {
                service.open("/tasks")?;
            }
        }
        while let Ok(event) = TrayIconEvent::receiver().try_recv() {
            if matches!(
                event,
                TrayIconEvent::DoubleClick {
                    button: MouseButton::Left,
                    ..
                }
            ) {
                service.open("/")?;
            }
        }
        if service
            .child
            .try_wait()
            .map_err(|_| "无法检查服务状态。")?
            .is_some()
        {
            if started.elapsed() > Duration::from_secs(60) {
                failures = 0;
            }
            failures += 1;
            if failures > 2 {
                return Err("本机服务多次退出，已停止重试。".into());
            }
            thread::sleep(Duration::from_secs_f64(peach_desktop::backoff(
                failures, 0.5, 2.0,
            )));
            service = Service::start(&exe, &data)?;
            started = Instant::now();
        }
    }
    Ok(())
}
