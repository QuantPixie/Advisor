use std::{
    fs::{File, OpenOptions},
    io::{BufRead, BufReader, Read},
    path::{Path, PathBuf},
    process::{Child, Command, Stdio},
    sync::{Arc, Mutex},
    thread,
    time::{Duration, Instant},
};

use fs2::FileExt;
use reqwest::{blocking::Client, redirect::Policy};
use serde_json::Value;

use crate::runtime::{self, Component, ManifestSet, Result, ToolPaths};

const PORT_LINE: &str = "ADVISOR_DESKTOP_PORT=";
const READY_TIMEOUT: Duration = Duration::from_secs(30);
const STOP_TIMEOUT: Duration = Duration::from_secs(30);
const TAIL_MAX_BYTES: usize = 4500;

#[derive(Default)]
struct Output {
    port: Option<u16>,
    tail: Vec<u8>,
}

impl Output {
    fn record(&mut self, mut content: &[u8]) {
        if content.len() > TAIL_MAX_BYTES {
            content = &content[content.len() - TAIL_MAX_BYTES..];
        }
        let combined = self.tail.len() + content.len();
        if combined > TAIL_MAX_BYTES {
            self.tail.drain(..combined - TAIL_MAX_BYTES);
        }
        self.tail.extend_from_slice(content);
    }

    fn observe(&mut self, line: &[u8], examine_port: bool) {
        if examine_port && self.port.is_none() {
            self.port = std::str::from_utf8(line)
                .ok()
                .and_then(|line| line.trim_end_matches(['\n', '\r']).strip_prefix(PORT_LINE))
                .and_then(|digits| {
                    digits
                        .bytes()
                        .all(|digit| digit.is_ascii_digit())
                        .then(|| digits.parse::<u16>().ok())
                        .flatten()
                })
                .filter(|port| *port > 0);
        }
        self.record(line);
    }
}

fn pipe(input: impl Read + Send + 'static, output: Arc<Mutex<Output>>, observe_port: bool) {
    thread::spawn(move || {
        let mut reader = BufReader::new(input);
        let mut buffer = Vec::new();
        loop {
            buffer.clear();
            if !matches!(reader.read_until(b'\n', &mut buffer), Ok(1..)) {
                return;
            }
            if let Ok(mut output) = output.lock() {
                output.observe(&buffer, observe_port);
            }
        }
    });
}

pub struct Backend {
    child: Option<Child>,
    output: Arc<Mutex<Output>>,
    lock: Option<File>,
}

impl Backend {
    pub fn launch(
        runtime: &Path,
        directory: &Path,
        previous_port: u16,
        tools: &ToolPaths,
    ) -> Result<Self> {
        Self::launch_inner(runtime, directory, previous_port, tools, false)
    }

    fn launch_inner(
        runtime: &Path,
        directory: &Path,
        previous_port: u16,
        tools: &ToolPaths,
        demo: bool,
    ) -> Result<Self> {
        runtime::private_directory(directory).map_err(|error| error.to_string())?;
        let lock = OpenOptions::new()
            .write(true)
            .create(true)
            .truncate(false)
            .open(directory.join(".advisor-desktop.lock"))
            .map_err(|error| error.to_string())?;
        FileExt::try_lock_exclusive(&lock)
            .map_err(|_| "Local Advisor is already running for this data directory.")?;
        let mut command = Command::new(runtime::python(runtime));
        runtime::silent(&mut command);
        command
            .args(["-I", "-u", "-B"])
            .arg(runtime.join("runner.py"))
            .env("ADVISOR_HOST", "127.0.0.1")
            .env("ADVISOR_PORT", previous_port.to_string())
            .env("ADVISOR_DATA_DIR", directory)
            .env("ADVISOR_PUBLIC_URL", "")
            .env("ADVISOR_PASSWORD", "")
            .env("NO_COLOR", "1")
            .current_dir(directory)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        for (key, root) in [
            ("ADVISOR_DESKTOP_CODEX", &tools.codex),
            ("ADVISOR_DESKTOP_OPENCODEX", &tools.opencodex),
        ] {
            if let Some(root) = root {
                command.env(key, root);
            } else {
                command.env_remove(key);
            }
        }
        if demo {
            command.env("ADVISOR_DEMO", "1");
        }
        let mut child = command
            .spawn()
            .map_err(|error| format!("Could not start local Advisor. {error}"))?;
        let output = Arc::new(Mutex::new(Output::default()));
        if let Some(stdout) = child.stdout.take() {
            pipe(stdout, Arc::clone(&output), true);
        }
        if let Some(stderr) = child.stderr.take() {
            pipe(stderr, Arc::clone(&output), false);
        }
        Ok(Self {
            child: Some(child),
            output,
            lock: Some(lock),
        })
    }

    pub fn tail(&self) -> String {
        self.output
            .lock()
            .map(|output| String::from_utf8_lossy(&output.tail).trim().into())
            .unwrap_or_default()
    }

    pub fn poll(&mut self) -> Option<i32> {
        match self.child.as_mut()?.try_wait() {
            Ok(None) => None,
            Ok(Some(status)) => Some(status.code().unwrap_or(-1)),
            Err(_) => Some(-1),
        }
    }

    pub fn ready(&mut self) -> Result<String> {
        let client = loopback_client()?;
        let deadline = Instant::now() + READY_TIMEOUT;
        while Instant::now() < deadline {
            if let Some(code) = self.poll() {
                return Err(format!("Local Advisor exited ({code})."));
            }
            let port = self.output.lock().ok().and_then(|output| output.port);
            if let Some(port) = port {
                let origin = format!("http://127.0.0.1:{port}");
                let response = client
                    .get(format!("{origin}/api/session"))
                    .send()
                    .and_then(|response| response.error_for_status())
                    .and_then(|response| response.json::<Value>());
                if response.ok().is_some_and(|session| {
                    session.get("build").is_some_and(Value::is_string)
                        && session.get("authenticated").is_some_and(Value::is_boolean)
                }) && self.poll().is_none()
                {
                    return Ok(origin);
                }
            }
            thread::sleep(Duration::from_millis(150));
        }
        Err("Local Advisor did not become ready within 30 seconds.".into())
    }

    pub fn stop(&mut self) -> Result<()> {
        if let Some(child) = &mut self.child {
            shutdown(child)?;
        }
        Ok(())
    }
}

impl Drop for Backend {
    fn drop(&mut self) {
        let (Some(mut child), Some(lock)) = (self.child.take(), self.lock.take()) else {
            return;
        };
        child.stdin.take();
        if matches!(child.try_wait(), Ok(Some(_))) {
            return;
        }
        // An error path can discard the service before the UI adopts it. Reap it without
        // blocking the caller and retain the lock until its original process exits.
        let _ = thread::Builder::new()
            .name("advisor-backend-cleanup".into())
            .spawn(move || {
                let _guard = lock;
                let _ = shutdown(&mut child);
            });
    }
}

fn shutdown(child: &mut Child) -> Result<()> {
    child.stdin.take();
    let deadline = Instant::now() + STOP_TIMEOUT;
    loop {
        if child
            .try_wait()
            .map_err(|error| error.to_string())?
            .is_some()
        {
            return Ok(());
        }
        if Instant::now() >= deadline {
            if let Err(error) = child.kill() {
                // The child can exit between try_wait and the signal.
                if child.try_wait().ok().flatten().is_none() {
                    return Err(error.to_string());
                }
            }
            child.wait().map_err(|error| error.to_string())?;
            return Ok(());
        }
        thread::sleep(Duration::from_millis(100));
    }
}

fn loopback_client() -> Result<Client> {
    Client::builder()
        .no_proxy()
        .timeout(Duration::from_secs(1))
        .redirect(Policy::none())
        .build()
        .map_err(|error| error.to_string())
}

pub fn legacy_profile() -> Option<PathBuf> {
    // Use the previous desktop's per-user path for new installs as well. This avoids copying
    // databases or connection files during upgrades and leaves the existing data in place.
    Some(dirs::config_dir()?.join("QuantPixie Advisor"))
}

pub fn smoke(manifests: &ManifestSet, archive_directory: &Path) -> Result<()> {
    use std::sync::atomic::AtomicBool;
    let temporary = tempfile::Builder::new()
        .prefix("qp-local-smoke-")
        .tempdir()
        .map_err(|error| error.to_string())?;
    let cache = temporary.path().join("runtime");
    let data = temporary.path().join("advisor-data");
    let cancel = AtomicBool::new(false);
    for component in [Component::Runtime, Component::Opencodex, Component::Codex] {
        let manifest = manifests.get(component);
        runtime::install(
            &cache,
            manifest,
            Some(&archive_directory.join(runtime::archive_name(manifest)?)),
            &cancel,
            |_| {},
            false,
        )?;
    }
    let runtime =
        runtime::installed(&cache, &manifests.runtime)?.ok_or("Missing smoke runtime.")?;
    if runtime.join("site-packages").join("codex_cli_bin").exists() {
        return Err("The optional Codex CLI was included in the base runtime.".into());
    }
    let tools = runtime::cached_tools(&cache, manifests);
    let cli = tools.codex.as_ref().ok_or("Missing smoke Codex CLI.")?;
    let ocx = tools.opencodex.as_ref().ok_or("Missing smoke OpenCodex.")?;
    let mut python = Command::new(runtime::python(&runtime));
    runtime::silent(&mut python);
    let verified = python
        .args(["-I", "-B", "-c"])
        .arg(concat!(
            "import os, sys\nfrom pathlib import Path\n",
            "sys.path.insert(0, sys.argv[1])\n",
            "from advisor import codexrun\nfrom advisor.opencodex import Opencodex\n",
            "assert not codexrun.available()\nsys.path.insert(1, sys.argv[2])\n",
            "assert codexrun.available()\nos.environ['ADVISOR_DESKTOP_OPENCODEX'] = sys.argv[3]\n",
            "assert Opencodex(Path.cwd(), {'mode': 'standalone', 'port': 0})._desktop_command()\n",
        ))
        .arg(runtime.join("site-packages"))
        .arg(cli)
        .arg(ocx)
        .current_dir(temporary.path())
        .status()
        .map_err(|error| error.to_string())?;
    if !verified.success() {
        return Err("The model tools did not integrate with Advisor.".into());
    }
    let client = loopback_client()?;
    let mut backend = Backend::launch_inner(&runtime, &data, 0, &ToolPaths::default(), true)?;
    let origin = match backend.ready() {
        Ok(origin) => origin,
        Err(error) => {
            let log = backend.tail();
            let _ = backend.stop();
            return Err(format!("{error}\n{log}"));
        }
    };
    let result: Result<()> = (|| {
        let dashboard = client
            .get(&origin)
            .send()
            .and_then(|response| response.error_for_status())
            .and_then(|response| response.text())
            .map_err(|error| error.to_string())?;
        if !dashboard.contains("QuantPixie Advisor") {
            return Err("Local Advisor did not serve its dashboard.".into());
        }
        let status: Value = client
            .get(format!("{origin}/api/status"))
            .send()
            .and_then(|response| response.error_for_status())
            .and_then(|response| response.json())
            .map_err(|error| error.to_string())?;
        if status["data_mode"] != "simulated" {
            return Err("The smoke service did not start in simulated mode.".into());
        }
        if Backend::launch_inner(&runtime, &data, 0, &tools, true).is_ok() {
            return Err("A duplicate desktop writer was permitted.".into());
        }
        Ok(())
    })();
    let stopped = backend.stop();
    let exit = backend.poll();
    let log = backend.tail();
    drop(backend);
    result?;
    stopped?;
    if exit != Some(0) || client.get(format!("{origin}/api/session")).send().is_ok() {
        return Err(format!("Local Advisor did not shut down cleanly. {log}"));
    }
    let port = origin
        .rsplit(':')
        .next()
        .and_then(|item| item.parse().ok())
        .ok_or("Invalid origin.")?;
    let mut restarted = Backend::launch_inner(&runtime, &data, port, &tools, true)?;
    let ready = restarted.ready();
    stopped_cleanly(&mut restarted)?;
    if ready? != origin {
        return Err("Local Advisor did not reuse its port on restart.".into());
    }
    println!("Local Advisor installed all three components, served demo data, rejected a duplicate writer, and shut down and restarted.");
    Ok(())
}

fn stopped_cleanly(backend: &mut Backend) -> Result<()> {
    backend.stop()?;
    if backend.poll() != Some(0) {
        return Err(format!(
            "Local Advisor did not shut down cleanly. {}",
            backend.tail()
        ));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    #[test]
    fn handshake_accepts_only_one_valid_port_from_stdout() {
        let mut output = Output::default();
        for (line, from_stdout) in [
            ("ADVISOR_DESKTOP_PORT=5000\r\n", false),
            ("ADVISOR_DESKTOP_PORT=99999\n", true),
            ("prefix: ADVISOR_DESKTOP_PORT=5000\n", true),
            ("ADVISOR_DESKTOP_PORT=+5000\n", true),
            ("ADVISOR_DESKTOP_PORT=0\n", true),
        ] {
            output.observe(line.as_bytes(), from_stdout);
            assert_eq!(output.port, None);
        }
        output.observe(b"ADVISOR_DESKTOP_PORT=34567\r\n", true);
        output.observe(b"ADVISOR_DESKTOP_PORT=12345\n", true);
        assert_eq!(output.port, Some(34567));
    }

    #[test]
    fn startup_log_stays_bounded() {
        let mut output = Output::default();
        output.record(&vec![b'a'; 5000]);
        output.record(b"reason");
        assert_eq!(output.tail.len(), TAIL_MAX_BYTES);
        assert!(output.tail.ends_with(b"reason"));
    }

    #[cfg(unix)]
    #[test]
    fn dropped_backend_keeps_the_data_lock_through_shutdown() {
        use std::os::unix::fs::PermissionsExt;
        let temporary = tempfile::tempdir().unwrap();
        let runtime = temporary.path().join("runtime");
        let data = temporary.path().join("data");
        let program = runtime::python(&runtime);
        fs::create_dir_all(program.parent().unwrap()).unwrap();
        fs::write(&program, "#!/bin/sh\nread request\nsleep 1\n").unwrap();
        fs::set_permissions(&program, fs::Permissions::from_mode(0o755)).unwrap();
        let tools = ToolPaths::default();
        let backend = Backend::launch(&runtime, &data, 0, &tools).unwrap();
        drop(backend);
        assert!(Backend::launch(&runtime, &data, 0, &tools).is_err());
        let deadline = Instant::now() + Duration::from_secs(5);
        loop {
            if let Ok(mut next) = Backend::launch(&runtime, &data, 0, &tools) {
                next.stop().unwrap();
                break;
            }
            assert!(
                Instant::now() < deadline,
                "cleanup did not release the data lock"
            );
            thread::sleep(Duration::from_millis(50));
        }
    }

    #[test]
    #[ignore = "requires built component archives and an available loopback port"]
    fn real_components_smoke() {
        let desktop = Path::new(env!("CARGO_MANIFEST_DIR"));
        let manifests = runtime::parse_manifest(
            &fs::read_to_string(desktop.join("runtime-manifest.json")).unwrap(),
            env!("CARGO_PKG_VERSION"),
        )
        .unwrap();
        smoke(&manifests, &desktop.join("runtime-assets")).unwrap();
    }
}
