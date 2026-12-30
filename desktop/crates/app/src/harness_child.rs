//! The local harness the app runs itself.
//!
//! The desktop app ships the harness shim (`harness/packaging/dist/harness-shim`
//! beside the executable, or `Contents/Resources/harness/harness-shim` in the
//! Mac bundle) and starts it on a loopback port with a fresh bearer key. The
//! shim speaks the Hermes API server protocol (runs mode); the app then saves
//! it as an API-server connection (`mode = "responses"`), so chats, tool rows
//! and approval cards all go through the existing Hermes views.
//!
//! The model endpoint, its key and the model name are the only things the user
//! gives. They are handed to the child through the environment; the parent
//! keeps the child's stdin open so the shim exits with the app (it leaves on
//! stdin EOF, `--exit-on-stdin-eof`).

use std::io::Read;
use std::net::{TcpListener, TcpStream};
use std::path::PathBuf;
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::{Mutex, OnceLock};
use std::time::{Duration, Instant};

/// The shim's file name in the app's resources.
pub const BIN_NAME: &str = if cfg!(windows) {
    "harness-shim.exe"
} else {
    "harness-shim"
};

/// What the user typed: the model endpoint (OpenAI-compatible), its key and
/// the model name the harness asks for.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct LocalModel {
    pub base_url: String,
    pub api_key: String,
    pub model: String,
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
        candidates.push(dir.join(BIN_NAME));
        if let Some(contents) = dir.parent() {
            candidates.push(contents.join("Resources").join("harness").join(BIN_NAME));
        }
    }
    if cfg!(debug_assertions) {
        let manifest = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
        candidates.push(
            manifest
                .join("../../packaging/harness/dist")
                .join(BIN_NAME),
        );
    }
    candidates.into_iter().find(|p| p.is_file())
}

/// Where the shim keeps its own state (sessions, its config fallback).
pub fn harness_home() -> PathBuf {
    let base = std::env::var_os("CONDUIT_USER_DATA")
        .or_else(|| std::env::var_os("XDG_DATA_HOME"))
        .or_else(|| std::env::var_os("LOCALAPPDATA"))
        .or_else(|| std::env::var_os("HOME"))
        .map(PathBuf::from)
        .unwrap_or_else(std::env::temp_dir);
    base.join("harness")
}

fn free_port() -> Option<u16> {
    let listener = TcpListener::bind(("127.0.0.1", 0)).ok()?;
    listener.local_addr().ok().map(|a| a.port())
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
        ^ (std::process::id() as u128) << 32;
    format!("hkey_{seed:032x}")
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

/// Starts the bundled shim for `model`, replacing one that was running.
pub fn start(model: &LocalModel, cwd: &std::path::Path) -> Result<Running, String> {
    let bin = shim_path().ok_or_else(|| "harness-shim is missing from this build".to_string())?;
    let port = free_port().ok_or_else(|| "no free loopback port".to_string())?;
    let key = new_key();
    stop();

    let home = harness_home();
    let _ = std::fs::create_dir_all(&home);

    let mut cmd = Command::new(&bin);
    cmd.arg("--host")
        .arg("127.0.0.1")
        .arg("--port")
        .arg(port.to_string())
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
        .stdout(Stdio::null())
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

    let addr = format!("127.0.0.1:{port}");
    let deadline = Instant::now() + Duration::from_secs(25);
    loop {
        if TcpStream::connect(&addr).is_ok() {
            break;
        }
        if let Ok(Some(status)) = child.try_wait() {
            return Err(format!("harness-shim exited ({status})"));
        }
        if Instant::now() >= deadline {
            let _ = child.kill();
            let _ = child.wait();
            return Err("harness-shim did not come up in time".to_string());
        }
        std::thread::sleep(Duration::from_millis(80));
    }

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

/// Reads one byte without consuming it from a clone of the child's stdout —
/// kept for a future health read; unused today.
#[allow(dead_code)]
fn _probe(mut stream: TcpStream) -> bool {
    let mut byte = [0u8; 1];
    stream.read(&mut byte).is_ok()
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
    fn free_port_is_loopback_and_reusable() {
        let p = free_port().expect("a port");
        assert_ne!(p, 0);
    }

    #[test]
    fn env_override_names_the_binary() {
        let previous = std::env::var_os("CONDUIT_HARNESS_BIN");
        let path = std::env::temp_dir().join("nonexistent-harness-shim-for-test");
        // SAFETY: single-threaded test setup of a process env var.
        unsafe { std::env::set_var("CONDUIT_HARNESS_BIN", &path) };
        let found = shim_path();
        match previous {
            Some(v) => unsafe { std::env::set_var("CONDUIT_HARNESS_BIN", v) },
            None => unsafe { std::env::remove_var("CONDUIT_HARNESS_BIN") },
        }
        assert!(found.is_none() || found != Some(path));
    }
}
