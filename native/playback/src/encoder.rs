//! Keep decode fallbacks in the same order for whole files and seekable HLS slices.
//! Devices come from the server's encoder probes. No caller supplies FFmpeg arguments.
type Args = Vec<String>;

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct Attempt {
    pub name: &'static str,
    pub before_input: Args,
    pub output: Args,
}

impl Attempt {
    pub fn software(&self) -> bool {
        matches!(self.name, "libx264" | "d3d11va-libx264")
    }
}

fn args<const N: usize>(items: [&str; N]) -> Args {
    items.into_iter().map(str::to_owned).collect()
}

fn attempt(name: &'static str, before_input: Args, output: Args) -> Attempt {
    Attempt {
        name,
        before_input,
        output,
    }
}

#[derive(Clone, Copy)]
struct Quality {
    height: u32,
    target: &'static str,
    peak: &'static str,
    buffer: &'static str,
}

impl Quality {
    fn at(height: u32) -> Option<Self> {
        let (target, peak, buffer) = match height {
            480 => ("1500k", "2M", "4M"),
            720 => ("3M", "4M", "8M"),
            1080 => ("6M", "8M", "16M"),
            _ => return None,
        };
        Some(Self {
            height,
            target,
            peak,
            buffer,
        })
    }

    fn size(self) -> String {
        let h = self.height;
        format!("w='if(gt(iw,ih),-2,min(iw,{h}))':h='if(gt(iw,ih),min(ih,{h}),-2)'")
    }

    fn qsv(self) -> String {
        let h = self.height;
        format!(
            "w='if(gt(iw,ih),trunc(iw*min(ih,{h})/ih/2)*2,trunc(min(iw,{h})/2)*2)':h='if(gt(iw,ih),trunc(min(ih,{h})/2)*2,trunc(ih*min(iw,{h})/iw/2)*2)'"
        )
    }

    fn variable(self) -> Args {
        args(["-b:v", self.target, "-maxrate", self.peak])
    }

    fn limit(self) -> Args {
        args(["-maxrate", self.peak, "-bufsize", self.buffer])
    }
}

fn scale(cap: Option<Quality>) -> Args {
    cap.map(|q| args(["-vf", &format!("scale={}", q.size())]))
        .unwrap_or_default()
}

pub fn software_output(height: u32) -> Args {
    let cap = Quality::at(height);
    let mut output = scale(cap);
    output.extend(args([
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
    ]));
    if let Some(q) = cap {
        output.extend(q.limit());
    }
    output.extend(args(["-pix_fmt", "yuv420p"]));
    output
}

fn qsv_full(cap: Option<Quality>) -> Attempt {
    let setup = args([
        "-init_hw_device",
        "d3d11va=peach_d3d11:,vendor=0x8086",
        "-init_hw_device",
        "qsv=peach_qsv@peach_d3d11",
        "-filter_hw_device",
        "peach_qsv",
        "-hwaccel",
        "d3d11va",
        "-hwaccel_device",
        "peach_d3d11",
        "-hwaccel_output_format",
        "d3d11",
        "-extra_hw_frames",
        "16",
    ]);
    let size = cap.map(|q| format!("{}:", q.qsv())).unwrap_or_default();
    let mut out = args([
        "-vf",
        &format!("hwmap=derive_device=qsv,vpp_qsv={size}format=nv12"),
        "-c:v",
        "h264_qsv",
        "-preset",
        "veryfast",
    ]);
    out.extend(cap.map_or_else(|| args(["-global_quality", "23"]), Quality::variable));
    attempt("qsv-full", setup, out)
}

fn windows_output(amf: bool, cap: Option<Quality>) -> Args {
    let mut out = scale(cap);
    out.extend(if amf {
        args(["-c:v", "h264_amf", "-quality", "speed"])
    } else {
        args(["-c:v", "h264_qsv", "-preset", "veryfast"])
    });
    match cap {
        Some(q) => {
            if amf {
                out.extend(args(["-rc", "vbr_peak"]));
            }
            out.extend(q.variable());
        }
        None if amf => out.extend(args(["-rc", "cqp", "-qp_i", "21", "-qp_p", "21"])),
        None => out.extend(args(["-global_quality", "23"])),
    }
    out.extend(args(["-pix_fmt", "nv12"]));
    out
}

fn gpu_filter(backend: &str, cap: Option<Quality>) -> String {
    let size = cap.map(|q| format!("{}:", q.size())).unwrap_or_default();
    format!("scale_{backend}={size}format=nv12")
}

fn nvenc(decode: bool, cap: Option<Quality>) -> Vec<Attempt> {
    let mut encoding = args([
        "-c:v",
        "h264_nvenc",
        "-preset",
        "p1",
        "-tune",
        "hq",
        "-rc",
        "vbr",
        "-cq",
        "21",
        "-b:v",
        "0",
    ]);
    if let Some(q) = cap {
        encoding.extend(q.limit());
    }
    let mut options = Vec::new();
    if decode {
        let mut out = args(["-vf", &gpu_filter("cuda", cap)]);
        out.extend_from_slice(&encoding);
        options.push(attempt(
            "cuda-nvenc",
            args(["-hwaccel", "cuda", "-hwaccel_output_format", "cuda"]),
            out,
        ));
    }
    let mut out = scale(cap);
    out.extend(encoding);
    out.extend(args(["-pix_fmt", "yuv420p"]));
    options.push(attempt("nvenc", vec![], out));
    options
}

fn vaapi(device: &str, cap: Option<Quality>) -> Vec<Attempt> {
    let mut encoding = args(["-c:v", "h264_vaapi"]);
    if let Some(q) = cap {
        encoding.extend(args(["-rc_mode", "VBR"]));
        encoding.extend(q.variable());
    } else {
        encoding.extend(args(["-qp", "21"]));
    }
    let mut frames = args(["-vf", &gpu_filter("vaapi", cap)]);
    frames.extend_from_slice(&encoding);
    let scale = cap
        .map(|q| format!("scale={},", q.size()))
        .unwrap_or_default();
    let mut upload = args(["-vf", &format!("{scale}format=nv12,hwupload")]);
    upload.extend(encoding);
    vec![
        attempt(
            "vaapi",
            args([
                "-vaapi_device",
                device,
                "-hwaccel",
                "vaapi",
                "-hwaccel_device",
                device,
                "-hwaccel_output_format",
                "vaapi",
            ]),
            frames,
        ),
        attempt("vaapi-encode", args(["-vaapi_device", device]), upload),
    ]
}

fn videotoolbox(codec: &str, cap: Option<Quality>) -> Vec<Attempt> {
    let mut out = scale(cap);
    out.extend(args([
        "-c:v",
        "h264_videotoolbox",
        "-allow_sw",
        "0",
        "-b:v",
        cap.map_or("6M", |q| q.target),
        "-pix_fmt",
        "yuv420p",
    ]));
    let mut options = Vec::new();
    if matches!(codec, "h264" | "hevc" | "av1" | "prores") {
        let mut before = args(["-hwaccel", "videotoolbox"]);
        if codec == "av1" {
            before.extend(args(["-c:v", "av1"]));
        }
        options.push(attempt("videotoolbox", before, out.clone()));
    }
    options.push(attempt("videotoolbox-encode", vec![], out));
    options
}

pub fn attempts(
    backend: &str,
    device: &str,
    gpu_frames: bool,
    codec: &str,
    height: u32,
) -> Option<Vec<Attempt>> {
    let cap = Quality::at(height);
    // VC-1/WMV can silently yield green frames with hardware decoding.
    let decode = matches!(codec, "h264" | "hevc" | "vp9" | "av1");
    match backend {
        "d3d11va" => Some(vec![attempt(
            "d3d11va",
            args(["-init_hw_device", "d3d11va"]),
            vec![],
        )]),
        "nvenc" => Some(nvenc(decode, cap)),
        "videotoolbox" => Some(videotoolbox(codec, cap)),
        "vaapi" => Some(vaapi(device, cap)),
        "amf" | "qsv" | "software" => {
            let (plain, accelerated, out) = match backend {
                "amf" => ("amf", "d3d11va-amf", windows_output(true, cap)),
                "qsv" => ("qsv", "d3d11va-qsv", windows_output(false, cap)),
                _ => ("libx264", "d3d11va-libx264", software_output(height)),
            };
            let mut options = Vec::new();
            if decode && backend == "qsv" && gpu_frames {
                options.push(qsv_full(cap));
            }
            let try_decode = match backend {
                "amf" => !device.is_empty(),
                "qsv" => true,
                _ => gpu_frames,
            };
            if decode && try_decode {
                let mut init = args(["-hwaccel", "d3d11va"]);
                if backend == "amf" {
                    init.extend(args(["-hwaccel_device", device]));
                }
                options.push(attempt(accelerated, init, out.clone()));
            }
            options.push(attempt(plain, vec![], out));
            Some(options)
        }
        _ => None,
    }
}
