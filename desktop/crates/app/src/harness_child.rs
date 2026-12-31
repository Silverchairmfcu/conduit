//! The local harness the app runs itself.
//!
//! The desktop app ships the harness shim (`harness/harness-shim` beside the
//! executable, or `Contents/Resources/harness/harness-shim` in the Mac bundle)
//! and starts it on a loopback port with a fresh bearer key. The shim speaks
//! the Hermes API server protocol (runs mode); the app saves it as an
//! API-server connection (`mode = "responses"`), so chats, tool rows and
//! approval cards all go through the existing Hermes views.
//!
//! The model endpoint, its key and the model name are the only things the user
//! gives. They are kept in `<user data>/harness/app.json` (mode 0600 on Unix)
//! so the app can start the shim again on its next launch, and handed to the
//! child through its environment. The shim binds port 0 and announces the port
//! it got on stdout (`--announce-port`), so no port is picked and released
//! first. The parent keeps the child's stdin open: the shim leaves on stdin
//! EOF (`--exit-on-stdin-eof`), that is when the app exits.
//!
//! [`start`] blocks until the shim listens (up to [`START_TIMEOUT`]): call it
//! off the UI thread.

use std::io::{BufRead, BufReader};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::mpsc;
use std::sync::{Mutex, OnceLock};
use std::time::Duration;

use serde::{Deserialize, Serialize};

/// The shim's file name in the app's resources.
pub const BIN_NAME: &str = if cfg!(windows) {
    "harness-shim.exe"
} else {
    "harness-shim"
};

/// How long the shim may take to listen. A one-file build unpacks itself
/// first, which takes a few seconds on a slow disk.
pub const START_TIMEOUT: Duration = Duration::from_secs(25);

/// What the user typed: the model endpoint (OpenAI-compatible), its key and
/// the model name the harness asks for.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct LocalModel {
    pub base_url: String,
    pub api_key: String,
    pub model: String,
}

/// What is kept between launches: the model, and the URL the last start
/// saved as the Hermes connection (so a later start only re-points that
/// connection, never one the user set up for another server).
#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct Saved {
    pub model: Option<LocalModel>,
    #[serde(default)]
    pub last_url: Option<String>,
}

/// The running shim: the URL the app connects to as a Hermes API server, and
/// the bearer key that server asks for.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Running {
    pub url: String,
    pub key: String,
}

struct ChildSlot {
    child: Child,
    /// Kept open for the life of the app: closing it makes the shim leave.
    _stdin: Option<ChildStdin>,
}

fn slot() -> &'static Mutex<Option<ChildSlot>> {
    static SLOT: OnceLock<Mutex<Option<ChildSlot>>> = OnceLock::new();
    SLOT.get_or_init(|| Mutex::new(None))
}

/// Where the bundled shim lives: beside the executable (`harness/harness-shim`),
/// in the Mac bundle's Resources, or (debug builds) the packaging output.
/// `CONDUIT_HARNESS_BIN` names another one.
pub fn shim_path() -> Option<PathBuf> {
    if let Some(p) = std::env::var_os("CONDUIT_HARNESS_BIN") {
        let p = PathBuf::from(p);
        if p.is_file() {
            return Some(p);
        }
    }
    let mut candidates: Vec<PathBuf> = Vec::new();
    if let Ok(exe) = std::env::current_exe()
        && let Some(dir) = exe.parent()
    {
        candidates.push(dir.join("harness").join(BIN_NAME));
        if let Some(contents) = dir.parent() {
            candidates.push(contents.join("Resources").join("harness").join(BIN_NAME));
        }
    }
    if cfg!(debug_assertions) {
        let manifest = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
        candidates.push(manifest.join("../../packaging/harness/dist").join(BIN_NAME));
    }
    candidates.into_iter().find(|p| p.is_file())
}

/// Where the shim keeps its own state (sessions, its RAG indexes) and the app
/// keeps [`Saved`].
pub fn harness_home() -> PathBuf {
    let base = std::env::var_os("CONDUIT_USER_DATA")
        .or_else(|| std::env::var_os("XDG_DATA_HOME"))
        .or_else(|| std::env::var_os("LOCALAPPDATA"))
        .map(PathBuf::from)
        .or_else(|| home_dir().map(|h| h.join(".local").join("share")))
        .unwrap_or_else(std::env::temp_dir);
    base.join("harness")
}

fn home_dir() -> Option<PathBuf> {
    std::env::var_os("HOME")
        .or_else(|| std::env::var_os("USERPROFILE"))
        .map(PathBuf::from)
}

/// The folder the tools work in: `~/Conduit`, made when missing. Not the home
/// folder itself, so `bash`, `write` and a folder search start somewhere
/// bounded.
pub fn work_dir() -> PathBuf {
    let dir = home_dir()
        .map(|h| h.join("Conduit"))
        .unwrap_or_else(|| harness_home().join("work"));
    let _ = std::fs::create_dir_all(&dir);
    dir
}

fn saved_path() -> PathBuf {
    harness_home().join("app.json")
}

fn load_from(path: &Path) -> Saved {
    std::fs::read(path)
        .ok()
        .and_then(|b| serde_json::from_slice(&b).ok())
        .unwrap_or_default()
}

fn save_to(path: &Path, saved: &Saved) -> std::io::Result<()> {
    if let Some(dir) = path.parent() {
        std::fs::create_dir_all(dir)?;
    }
    let tmp = path.with_extension("json.tmp");
    let data = serde_json::to_vec_pretty(saved).map_err(std::io::Error::other)?;
    {
        let mut opts = std::fs::OpenOptions::new();
        opts.write(true).create(true).truncate(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt as _;
            opts.mode(0o600);
        }
        use std::io::Write as _;
        let mut f = opts.open(&tmp)?;
        f.write_all(&data)?;
        f.sync_all()?;
    }
    std::fs::rename(&tmp, path)
}

/// What the app kept from the last setup.
pub fn load() -> Saved {
    load_from(&saved_path())
}

/// Keeps `saved` for the next launch.
pub fn save(saved: &Saved) -> std::io::Result<()> {
    save_to(&saved_path(), saved)
}

fn new_key() -> String {
    let mut bytes = [0u8; 24];
    if getrandom::fill(&mut bytes).is_ok() {
        return bytes.iter().map(|b| format!("{b:02x}")).collect();
    }
    // Never expected; still a key rather than none.
    let seed = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0)
        ^ ((std::process::id() as u128) << 32);
    format!("hkey_{seed:032x}")
}

/// The port in the shim's announcement line, `HARNESS_SHIM_PORT=<port>`.
fn parse_port(line: &str) -> Option<u16> {
    line.trim()
        .strip_prefix("HARNESS_SHIM_PORT=")?
        .parse()
        .ok()
        .filter(|p| *p != 0)
}

/// Whether a shim this app started is still running.
pub fn is_running() -> bool {
    let Ok(mut guard) = slot().lock() else {
        return false;
    };
    match guard.as_mut() {
        Some(running) => matches!(running.child.try_wait(), Ok(None)),
        None => false,
    }
}

/// Stops the shim if one is running.
pub fn stop() {
    if let Ok(mut guard) = slot().lock()
        && let Some(mut running) = guard.take()
    {
        let _ = running.child.kill();
        let _ = running.child.wait();
    }
}

/// Starts the bundled shim for `model` in `cwd`, replacing one that was
/// running, and waits until it listens. Blocks: call it off the UI thread.
pub fn start(model: &LocalModel, cwd: &Path) -> Result<Running, String> {
    let bin = shim_path().ok_or_else(|| "harness-shim is missing from this build".to_string())?;
    let key = new_key();
    stop();

    let home = harness_home();
    let _ = std::fs::create_dir_all(&home);

    let mut cmd = Command::new(&bin);
    cmd.arg("--host")
        .arg("127.0.0.1")
        .arg("--port")
        .arg("0")
        .arg("--announce-port")
        .arg("--key")
        .arg(&key)
        .arg("--cwd")
        .arg(cwd)
        .arg("--exit-on-stdin-eof")
        .env("HARNESS_BASE_URL", &model.base_url)
        .env("HARNESS_API_KEY", &model.api_key)
        .env("HARNESS_MODEL", &model.model)
        .env("HARNESS_HOME", &home)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt as _;
        // No console window for the shim on Windows.
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }

    let mut child = cmd
        .spawn()
        .map_err(|e| format!("cannot start harness-shim: {e}"))?;
    let stdin = child.stdin.take();
    let stdout = child
        .stdout
        .take()
        .ok_or_else(|| "harness-shim has no stdout".to_string())?;

    // The reader keeps draining stdout after the announcement, so the shim
    // never blocks on a full pipe.
    let (tx, rx) = mpsc::channel::<u16>();
    std::thread::spawn(move || {
        let mut sent = false;
        for line in BufReader::new(stdout).lines() {
            let Ok(line) = line else { break };
            if !sent && let Some(port) = parse_port(&line) {
                let _ = tx.send(port);
                sent = true;
            }
        }
    });

    let port = match rx.recv_timeout(START_TIMEOUT) {
        Ok(port) => port,
        Err(_) => {
            let status = child.try_wait().ok().flatten();
            let _ = child.kill();
            let _ = child.wait();
            return Err(match status {
                Some(s) => format!("harness-shim exited ({s})"),
                None => "harness-shim did not come up in time".to_string(),
            });
        }
    };

    let mut guard = slot()
        .lock()
        .map_err(|_| "harness state is locked".to_string())?;
    *guard = Some(ChildSlot {
        child,
        _stdin: stdin,
    });
    Ok(Running {
        url: format!("http://127.0.0.1:{port}"),
        key,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn key_is_24_random_bytes_in_hex() {
        let a = new_key();
        let b = new_key();
        assert_eq!(a.len(), 48);
        assert!(a.chars().all(|c| c.is_ascii_hexdigit()));
        assert_ne!(a, b);
    }

    #[test]
    fn port_announcement_is_parsed_and_zero_refused() {
        assert_eq!(parse_port("HARNESS_SHIM_PORT=41234\n"), Some(41234));
        assert_eq!(parse_port("HARNESS_SHIM_PORT=0"), None);
        assert_eq!(parse_port("HARNESS_SHIM_PORT=x"), None);
        assert_eq!(parse_port("harness shim on http://127.0.0.1:1"), None);
    }

    #[test]
    fn saved_settings_round_trip_and_missing_file_is_empty() {
        let dir = std::env::temp_dir().join(format!("conduit-harness-test-{}", new_key()));
        let path = dir.join("app.json");
        assert_eq!(load_from(&path), Saved::default());
        let saved = Saved {
            model: Some(LocalModel {
                base_url: "https://example.com/v1".into(),
                api_key: "k".into(),
                model: "m".into(),
            }),
            last_url: Some("http://127.0.0.1:4000".into()),
        };
        save_to(&path, &saved).expect("saved");
        assert_eq!(load_from(&path), saved);
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt as _;
            let mode = std::fs::metadata(&path).unwrap().permissions().mode();
            assert_eq!(mode & 0o077, 0, "only the owner may read it");
        }
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn a_broken_file_reads_as_empty() {
        let dir = std::env::temp_dir().join(format!("conduit-harness-test-{}", new_key()));
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("app.json");
        std::fs::write(&path, b"{not json").unwrap();
        assert_eq!(load_from(&path), Saved::default());
        let _ = std::fs::remove_dir_all(&dir);
    }
}
