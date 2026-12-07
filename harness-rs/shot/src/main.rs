//! sc-shot: the strict reviewers' eyes, and the code checker's. Renders a page in a hidden WebView2 window (never
//! shown on screen, and not a browser profile that can sign in to anything), waits for it to settle, and saves how it
//! looks as a PNG. It also reports the page's runtime errors and simple layout checks (content sticking out of the
//! window, overlapping text, low-contrast text, broken images, a blank page) as JSON on stdout.
//!
//!   sc-shot <page.html|http://...> <out.png> [--width 960] [--height 640] [--wait-ms 1200] [--timeout-s 30]
//!           [--eval script.js --after-ms 800] [--steps steps.json] [--profile DIR]
//!
//! --steps runs a list of steps once the page has loaded, then shoots as usual: `{"wait": ms}`, `{"shot": "a.png"}`,
//! `{"eval": "js expression", "as": "name"}` (the expression's value is reported under `results.name`). That's how
//! the code checker takes two screenshots apart in time, measures the page, presses Start, and looks again.
//! The page can't open windows, show alert boxes, download, or navigate to another site.

use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

use tao::dpi::LogicalSize;
use tao::event::Event;
use tao::event_loop::{ControlFlow, EventLoopBuilder, EventLoopProxy};
use tao::window::WindowBuilder;
use webview2_com::CallDevToolsProtocolMethodCompletedHandler;
use windows::core::{HSTRING, PCWSTR};
use wry::{NewWindowResponse, PageLoadEvent, WebContext, WebViewBuilder, WebViewBuilderExtWindows, WebViewExtWindows};

enum Ev {
    Loaded,
    Act,
    Shoot,
    Probe(String),
    Shot(Result<String, String>),
    Step(usize),
    StepShot(usize, Result<String, String>),
    StepEval(usize, String),
    Timeout,
}

#[derive(Debug, PartialEq)]
enum Step {
    Wait(u64),
    Shot(PathBuf),
    Eval(String, String),
}

/// wry's own defaults, plus: keep timers and animation running even though the window is never shown, so a check
/// sees an animated page move between two screenshots.
const BROWSER_ARGS: &str = "--disable-features=msWebOOUI,msPdfOOUI,msSmartScreenProtection,CalculateNativeWinOcclusion \
--disable-background-timer-throttling --disable-renderer-backgrounding --disable-backgrounding-occluded-windows";

/// Installed before the page's own scripts: collects errors the page throws or logs and what it was refused, and
/// turns alert/confirm/prompt/print into no-ops (they'd open a dialog).
const HOOK: &str = r#"(()=>{window.__scErrors=[];window.__scBlocked=[];const push=m=>{try{if(window.__scErrors.length<50)window.__scErrors.push(String(m).slice(0,300))}catch(e){}};
window.addEventListener('error',e=>push((e.message||('failed to load '+((e.target&&(e.target.src||e.target.href))||'a resource')))+(e.filename?' ('+e.filename.split('/').pop()+':'+e.lineno+')':'')),true);
window.addEventListener('unhandledrejection',e=>push('unhandled promise rejection: '+((e.reason&&e.reason.message)||e.reason)));
document.addEventListener('securitypolicyviolation',e=>{if(window.__scBlocked.length<50)window.__scBlocked.push(String(e.blockedURI||e.violatedDirective))});
const ce=console.error;console.error=function(...a){push(a.map(x=>x&&x.message?x.message:String(x)).join(' '));return ce.apply(console,a)};
const ca=console.assert;console.assert=function(c,...a){if(!c)push('Assertion failed: '+a.map(String).join(' '));return ca.apply(console,[c,...a])};
window.alert=()=>{};window.confirm=()=>false;window.prompt=()=>null;window.print=()=>{};})();"#;

/// Run after the page settles: what a person would notice at a glance, measured.
const PROBE: &str = r#"(()=>{const W=innerWidth,H=innerHeight,issues=[],de=document.documentElement;
const cv=document.createElement('canvas');cv.width=cv.height=1;const cx=cv.getContext('2d',{willReadFrequently:true});
const lum=c=>{if(!c||c==='transparent')return null;cx.clearRect(0,0,1,1);cx.fillStyle='rgba(0,0,0,0)';cx.fillStyle=c;cx.fillRect(0,0,1,1);const d=cx.getImageData(0,0,1,1).data;const [r,g,b]=[d[0],d[1],d[2]].map(v=>{v/=255;return v<=0.03928?v/12.92:Math.pow((v+0.055)/1.055,2.4)});return {l:0.2126*r+0.7152*g+0.0722*b,a:d[3]/255}};
const bg=el=>{for(let e=el;e;e=e.parentElement){const c=getComputedStyle(e).backgroundColor;const L=lum(c);if(L&&L.a>0.5)return L.l}return 1};
if(de.scrollWidth>W+4)issues.push('the page is wider than the window ('+de.scrollWidth+'px > '+W+'px): it scrolls sideways');
const all=document.body?[...document.body.querySelectorAll('*')].slice(0,4000):[];let visible=0;const texts=[];
for(const el of all){const cs=getComputedStyle(el);if(cs.display==='none'||cs.visibility==='hidden'||+cs.opacity===0)continue;const r=el.getBoundingClientRect();if(r.width<2||r.height<2)continue;visible++;
const name='<'+el.tagName.toLowerCase()+(el.id?'#'+el.id:'')+(el.className&&typeof el.className==='string'?'.'+el.className.trim().split(/\s+/)[0]:'')+'>';
if(r.right>W+8||r.left<-8)issues.push(name+' sticks out of the window sideways');
if(el.tagName==='IMG'&&el.complete&&el.naturalWidth===0)issues.push('an image failed to load: '+(el.getAttribute('src')||'').slice(0,80));
const own=[...el.childNodes].some(n=>n.nodeType===3&&n.textContent.trim().length>1);
if(own){const t=el.textContent.trim().replace(/\s+/g,' ').slice(0,40);texts.push({el,r,t});
if(el.scrollWidth>el.clientWidth+2&&(cs.overflow==='hidden'||cs.overflowX==='hidden'))issues.push('text is cut off: "'+t+'"');
const fg=lum(cs.color),b=bg(el);if(fg&&fg.a>0.5){const hi=Math.max(fg.l,b),lo=Math.min(fg.l,b),ratio=(hi+0.05)/(lo+0.05);if(ratio<3)issues.push('hard to read (contrast '+ratio.toFixed(1)+':1): "'+t+'"')}}}
for(let i=0;i<texts.length&&i<300;i++)for(let j=i+1;j<texts.length&&j<300;j++){const a=texts[i],b=texts[j];if(a.el.contains(b.el)||b.el.contains(a.el))continue;
const x=Math.min(a.r.right,b.r.right)-Math.max(a.r.left,b.r.left),y=Math.min(a.r.bottom,b.r.bottom)-Math.max(a.r.top,b.r.top);if(x>4&&y>4)issues.push('text overlaps: "'+a.t+'" and "'+b.t+'"')}
const canvases=[...document.querySelectorAll('canvas')].filter(c=>{const r=c.getBoundingClientRect();return r.width>20&&r.height>20});
if(visible===0)issues.push('nothing visible on the page (it is blank)');
return JSON.stringify({title:document.title,visible,canvases:canvases.length,issues:[...new Set(issues)].slice(0,30),errors:(window.__scErrors||[]).slice(0,20),blocked:(window.__scBlocked||[]).slice(0,20)});})()"#;

fn file_url(p: &Path) -> String {
    let s = p.to_string_lossy().replace('\\', "/");
    let s = s.strip_prefix("//?/").unwrap_or(&s).to_string();
    let mut out = String::from("file:///");
    for c in s.trim_start_matches('/').chars() {
        match c {
            ' ' => out.push_str("%20"),
            '#' => out.push_str("%23"),
            '%' => out.push_str("%25"),
            '?' => out.push_str("%3F"),
            c => out.push(c),
        }
    }
    out
}

fn b64decode(s: &str) -> Result<Vec<u8>, String> {
    let val = |c: u8| -> Option<u32> {
        Some(match c {
            b'A'..=b'Z' => c - b'A',
            b'a'..=b'z' => c - b'a' + 26,
            b'0'..=b'9' => c - b'0' + 52,
            b'+' => 62,
            b'/' => 63,
            _ => return None,
        } as u32)
    };
    let bytes: Vec<u8> = s.bytes().filter(|b| !b.is_ascii_whitespace() && *b != b'=').collect();
    let mut out = Vec::with_capacity(bytes.len() * 3 / 4);
    for chunk in bytes.chunks(4) {
        let mut n = 0u32;
        for (i, &c) in chunk.iter().enumerate() {
            n |= val(c).ok_or("bad base64")? << (18 - 6 * i);
        }
        out.push((n >> 16) as u8);
        if chunk.len() > 2 {
            out.push((n >> 8) as u8);
        }
        if chunk.len() > 3 {
            out.push(n as u8);
        }
    }
    Ok(out)
}

fn parse_steps(text: &str) -> Result<Vec<Step>, String> {
    let v: serde_json::Value = serde_json::from_str(text).map_err(|e| format!("steps: {e}"))?;
    let list = v.as_array().ok_or("steps must be a JSON list")?;
    if list.len() > 60 {
        return Err("at most 60 steps".into());
    }
    list.iter()
        .map(|s| {
            if let Some(ms) = s.get("wait").and_then(|x| x.as_u64()) {
                Ok(Step::Wait(ms.min(20_000)))
            } else if let Some(p) = s.get("shot").and_then(|x| x.as_str()) {
                Ok(Step::Shot(PathBuf::from(p)))
            } else if let Some(js) = s.get("eval").and_then(|x| x.as_str()) {
                Ok(Step::Eval(js.to_string(), s.get("as").and_then(|x| x.as_str()).unwrap_or("").to_string()))
            } else {
                Err(format!("unknown step: {s}"))
            }
        })
        .collect()
}

/// Where the page may go: the same site it started on (a local app's other pages), or nowhere for a file.
fn may_navigate(start: &str, to: &str) -> bool {
    if to.starts_with("about:") || to.starts_with("data:") || to.starts_with("blob:") {
        return true;
    }
    let origin = |u: &str| -> String {
        let (scheme, rest) = u.split_once("://").unwrap_or(("", u));
        format!("{scheme}://{}", rest.split('/').next().unwrap_or(""))
    };
    if start.starts_with("file:") {
        return to.split('#').next() == start.split('#').next();
    }
    origin(start) == origin(to)
}

fn png_from(json: &str) -> Result<Vec<u8>, String> {
    let v: serde_json::Value = serde_json::from_str(json).unwrap_or_default();
    let png = b64decode(v["data"].as_str().unwrap_or(""))?;
    if png.len() < 100 {
        return Err("the screenshot came back empty".into());
    }
    Ok(png)
}

fn capture(webview: &wry::WebView, proxy: EventLoopProxy<Ev>, make: Box<dyn Fn(Result<String, String>) -> Ev>) -> Result<(), String> {
    let handler = CallDevToolsProtocolMethodCompletedHandler::create(Box::new(move |result: windows::core::Result<()>, json: String| {
        let _ = proxy.send_event(make(result.map(|_| json).map_err(|e| e.to_string())));
        Ok(())
    }));
    let (method, params) = (HSTRING::from("Page.captureScreenshot"), HSTRING::from(r#"{"format":"png","fromSurface":true}"#));
    let core = webview.webview();
    unsafe { core.CallDevToolsProtocolMethod(PCWSTR(method.as_ptr()), PCWSTR(params.as_ptr()), &handler) }.map_err(|e| e.to_string())
}

fn fail(msg: &str) -> ! {
    println!("{}", serde_json::json!({"ok": false, "error": msg}));
    std::process::exit(1)
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let flag = |name: &str, default: u64| -> u64 { args.iter().position(|a| a == name).and_then(|i| args.get(i + 1)).and_then(|v| v.parse().ok()).unwrap_or(default) };
    let text_flag = |name: &str| -> Option<&String> { args.iter().position(|a| a == name).and_then(|i| args.get(i + 1)) };
    let plain: Vec<&String> = args.iter().enumerate().filter(|(i, a)| !a.starts_with("--") && (*i == 0 || !args[i - 1].starts_with("--"))).map(|(_, a)| a).collect();
    if plain.len() < 2 {
        fail("usage: sc-shot <page.html|http://...> <out.png> [--width 960] [--height 640] [--wait-ms 1200] [--timeout-s 30] [--eval script.js] [--after-ms 800] [--steps steps.json] [--profile DIR]");
    }
    let out = PathBuf::from(plain[1]);
    // A web address (a local app, for UI checks) or a file.
    let url = if plain[0].starts_with("http://") || plain[0].starts_with("https://") {
        plain[0].clone()
    } else {
        let page = PathBuf::from(plain[0]);
        file_url(&page.canonicalize().unwrap_or_else(|e| fail(&format!("{}: {e}", page.display()))))
    };
    // Optional: a script to run once the page has settled (open a menu, type something), then shoot after --after-ms.
    let act = text_flag("--eval").map(|f| std::fs::read_to_string(f).unwrap_or_else(|e| fail(&format!("{f}: {e}"))));
    let steps = match text_flag("--steps") {
        Some(f) => parse_steps(&std::fs::read_to_string(f).unwrap_or_else(|e| fail(&format!("{f}: {e}")))).unwrap_or_else(|e| fail(&e)),
        None => Vec::new(),
    };
    let after_ms = flag("--after-ms", 800).min(20_000);
    let (width, height) = (flag("--width", 960).clamp(200, 3840), flag("--height", 640).clamp(200, 2160));
    let (wait_ms, timeout_s) = (flag("--wait-ms", 1200).min(20_000), flag("--timeout-s", 30).clamp(5, 120));
    let started = Instant::now();

    let event_loop = EventLoopBuilder::<Ev>::with_user_event().build();
    let proxy = event_loop.create_proxy();
    let window = WindowBuilder::new()
        .with_title("sc-shot")
        .with_visible(false)
        .with_inner_size(LogicalSize::new(width as f64, height as f64))
        .build(&event_loop)
        .unwrap_or_else(|e| fail(&format!("couldn't make the window: {e}")));
    // A caller that wants a clean slate (no storage left by an earlier page) passes its own empty folder.
    let profile = text_flag("--profile").map(PathBuf::from).unwrap_or_else(|| std::env::temp_dir().join("sc-shot-webview2"));
    let mut context = WebContext::new(Some(profile));
    let loaded = proxy.clone();
    let start_url = url.clone();
    let webview = WebViewBuilder::new_with_web_context(&mut context)
        .with_url(url)
        .with_initialization_script(HOOK)
        .with_additional_browser_args(BROWSER_ARGS)
        .with_new_window_req_handler(|_, _| NewWindowResponse::Deny)
        .with_navigation_handler(move |to| may_navigate(&start_url, &to))
        .with_download_started_handler(|_, _| false)
        .with_on_page_load_handler(move |e, _| {
            if matches!(e, PageLoadEvent::Finished) {
                let _ = loaded.send_event(Ev::Loaded);
            }
        })
        .build(&window)
        .unwrap_or_else(|e| fail(&format!("couldn't start WebView2: {e}")));
    // Guards: shoot anyway if the page never finishes loading; give up at the time limit.
    let (late, guard) = (proxy.clone(), proxy.clone());
    std::thread::spawn(move || {
        std::thread::sleep(Duration::from_secs(timeout_s.saturating_sub(4).max(3)));
        let _ = late.send_event(Ev::Shoot);
        std::thread::sleep(Duration::from_secs(4));
        let _ = guard.send_event(Ev::Timeout);
    });
    let (mut began, mut shooting) = (false, false);
    let mut probe = String::from("{}");
    let mut results = serde_json::Map::new();
    let (mut shots, mut step_errors): (Vec<String>, Vec<String>) = (Vec::new(), Vec::new());
    event_loop.run(move |event, _, flow| {
        *flow = ControlFlow::Wait;
        let Event::UserEvent(ev) = event else { return };
        match ev {
            Ev::Loaded if !began => {
                began = true;
                if !steps.is_empty() {
                    let _ = proxy.send_event(Ev::Step(0));
                    return;
                }
                let p = proxy.clone();
                let next = if act.is_some() { Ev::Act } else { Ev::Shoot };
                std::thread::spawn(move || {
                    std::thread::sleep(Duration::from_millis(wait_ms));
                    let _ = p.send_event(next);
                });
            }
            Ev::Loaded => {}
            Ev::Act => {
                if let Some(js) = &act {
                    let _ = webview.evaluate_script(js);
                }
                let p = proxy.clone();
                std::thread::spawn(move || {
                    std::thread::sleep(Duration::from_millis(after_ms));
                    let _ = p.send_event(Ev::Shoot);
                });
            }
            Ev::Step(_) if shooting => {}
            Ev::Step(i) => match steps.get(i) {
                None => {
                    let _ = proxy.send_event(Ev::Shoot);
                }
                Some(Step::Wait(ms)) => {
                    let (p, ms) = (proxy.clone(), *ms);
                    std::thread::spawn(move || {
                        std::thread::sleep(Duration::from_millis(ms));
                        let _ = p.send_event(Ev::Step(i + 1));
                    });
                }
                Some(Step::Shot(_)) => {
                    if let Err(e) = capture(&webview, proxy.clone(), Box::new(move |r| Ev::StepShot(i, r))) {
                        let _ = proxy.send_event(Ev::StepShot(i, Err(e)));
                    }
                }
                Some(Step::Eval(js, _)) => {
                    let p = proxy.clone();
                    if webview
                        .evaluate_script_with_callback(js, move |s| {
                            let _ = p.send_event(Ev::StepEval(i, s));
                        })
                        .is_err()
                    {
                        let _ = proxy.send_event(Ev::StepEval(i, "null".into()));
                    }
                }
            },
            Ev::StepShot(i, r) => {
                if let Some(Step::Shot(path)) = steps.get(i) {
                    match r.and_then(|json| png_from(&json)).and_then(|png| std::fs::write(path, png).map_err(|e| format!("{}: {e}", path.display()))) {
                        Ok(()) => shots.push(path.display().to_string()),
                        Err(e) => step_errors.push(format!("step {i}: {e}")),
                    }
                }
                let _ = proxy.send_event(Ev::Step(i + 1));
            }
            Ev::StepEval(i, s) => {
                if let Some(Step::Eval(_, name)) = steps.get(i) {
                    if !name.is_empty() {
                        results.insert(name.clone(), serde_json::from_str(&s).unwrap_or(serde_json::Value::Null));
                    }
                }
                let _ = proxy.send_event(Ev::Step(i + 1));
            }
            Ev::Shoot if !shooting => {
                shooting = true;
                let p = proxy.clone();
                if webview
                    .evaluate_script_with_callback(PROBE, move |s| {
                        let _ = p.send_event(Ev::Probe(s));
                    })
                    .is_err()
                {
                    let _ = proxy.send_event(Ev::Probe("\"{}\"".into()));
                }
            }
            Ev::Shoot => {}
            Ev::Probe(s) => {
                // The script's value comes back JSON-encoded: a string holding our JSON.
                probe = serde_json::from_str::<String>(&s).unwrap_or_else(|_| "{}".into());
                if let Err(e) = capture(&webview, proxy.clone(), Box::new(Ev::Shot)) {
                    fail(&format!("the screenshot call failed: {e}"));
                }
            }
            Ev::Shot(Err(e)) => fail(&format!("the screenshot failed: {e}")),
            Ev::Shot(Ok(json)) => {
                let png = png_from(&json).unwrap_or_else(|e| fail(&e));
                if let Err(e) = std::fs::write(&out, &png) {
                    fail(&format!("{}: {e}", out.display()));
                }
                let mut report: serde_json::Value = serde_json::from_str(&probe).unwrap_or_default();
                report["ok"] = serde_json::json!(true);
                report["loaded"] = serde_json::json!(began);
                report["png"] = serde_json::json!(out.display().to_string());
                report["png_bytes"] = serde_json::json!(png.len());
                report["width"] = serde_json::json!(width);
                report["height"] = serde_json::json!(height);
                report["ms"] = serde_json::json!(started.elapsed().as_millis() as u64);
                if !steps.is_empty() {
                    report["results"] = serde_json::Value::Object(std::mem::take(&mut results));
                    report["shots"] = serde_json::json!(shots);
                    report["step_errors"] = serde_json::json!(step_errors);
                }
                println!("{report}");
                *flow = ControlFlow::ExitWithCode(0);
            }
            Ev::Timeout => fail("the page didn't render in time"),
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn base64_and_urls() {
        assert_eq!(b64decode("aGVsbG8gd29ybGQ=").unwrap(), b"hello world");
        assert_eq!(b64decode("YQ==").unwrap(), b"a");
        assert!(b64decode("@@@").is_err());
        assert_eq!(file_url(Path::new(r"C:\Users\x\My Page#1.html")), "file:///C:/Users/x/My%20Page%231.html");
    }

    #[test]
    fn steps_parse() {
        let s = parse_steps(r#"[{"wait":1200},{"shot":"a.png"},{"eval":"1+1","as":"two"},{"wait":99999}]"#).unwrap();
        assert_eq!(s[0], Step::Wait(1200));
        assert_eq!(s[1], Step::Shot(PathBuf::from("a.png")));
        assert_eq!(s[2], Step::Eval("1+1".into(), "two".into()));
        assert_eq!(s[3], Step::Wait(20_000), "waits are capped");
        assert!(parse_steps(r#"[{"jump":1}]"#).is_err());
        assert!(parse_steps(r#"{"wait":1}"#).is_err());
    }

    #[test]
    fn pages_stay_put() {
        let file = "file:///C:/t/app.html";
        assert!(may_navigate(file, "file:///C:/t/app.html#top"));
        assert!(may_navigate(file, "about:blank"));
        assert!(!may_navigate(file, "file:///C:/Windows/win.ini"));
        assert!(!may_navigate(file, "https://example.com/"));
        let app = "http://127.0.0.1:8124/";
        assert!(may_navigate(app, "http://127.0.0.1:8124/settings"));
        assert!(!may_navigate(app, "https://login.microsoftonline.com/"));
    }
}
