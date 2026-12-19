use std::{
    fs::{self, File, OpenOptions},
    io::{self, Read, Write},
    path::{Path, PathBuf},
    process::{Command, Stdio},
    sync::atomic::{AtomicBool, Ordering},
    thread,
    time::{Duration, Instant},
};

use fs2::FileExt;
use reqwest::{
    blocking::{Client, Response},
    header::LOCATION,
    redirect::Policy,
    Url,
};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

pub type Result<T> = std::result::Result<T, String>;

pub fn private_directory(path: &Path) -> io::Result<()> {
    let mut builder = fs::DirBuilder::new();
    builder.recursive(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::DirBuilderExt;
        builder.mode(0o700);
    }
    builder.create(path)
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Component {
    Runtime,
    Opencodex,
    Codex,
}

impl Component {
    fn asset_label(self) -> &'static str {
        match self {
            Self::Runtime => "Runtime",
            Self::Opencodex => "OpenCodex",
            Self::Codex => "Codex",
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Manifest {
    pub kind: Component,
    pub schema: u32,
    pub target: String,
    pub version: String,
    pub sha256: String,
    pub bytes: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ManifestSet {
    pub runtime: Manifest,
    pub opencodex: Manifest,
    pub codex: Manifest,
}

impl ManifestSet {
    pub fn get(&self, kind: Component) -> &Manifest {
        match kind {
            Component::Runtime => &self.runtime,
            Component::Opencodex => &self.opencodex,
            Component::Codex => &self.codex,
        }
    }
}

#[derive(Debug, Clone, Copy, Serialize)]
pub struct Progress {
    pub stage: &'static str,
    pub percentage: Option<u8>,
}

#[derive(Debug, Default)]
pub struct ToolPaths {
    pub opencodex: Option<PathBuf>,
    pub codex: Option<PathBuf>,
}

pub fn host_target() -> &'static str {
    if cfg!(all(target_os = "macos", target_arch = "aarch64")) {
        "darwin-arm64"
    } else if cfg!(all(target_os = "macos", target_arch = "x86_64")) {
        "darwin-x64"
    } else if cfg!(all(target_os = "windows", target_arch = "x86_64")) {
        "win32-x64"
    } else if cfg!(all(target_os = "linux", target_arch = "x86_64")) {
        "linux-x64"
    } else {
        "unsupported"
    }
}

fn valid_version(version: &str) -> bool {
    let (base, suffix) = version.split_once('-').unwrap_or((version, ""));
    let items: Vec<_> = base.split('.').collect();
    items.len() == 3
        && items
            .iter()
            .all(|part| !part.is_empty() && part.bytes().all(|c| c.is_ascii_digit()))
        && (!version.contains('-') || !suffix.is_empty())
        && suffix
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || c == b'.' || c == b'-')
}

fn validate(manifest: &Manifest, version: &str, kind: Component) -> Result<()> {
    if host_target() == "unsupported"
        || manifest.schema != 1
        || manifest.kind != kind
        || manifest.target != host_target()
        || manifest.version != version
        || !valid_version(version)
        || manifest.sha256.len() != 64
        || !manifest
            .sha256
            .bytes()
            .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
        || manifest.bytes == 0
        || manifest.bytes > 1024 * 1024 * 1024
    {
        return Err("The local component manifest does not match this app.".into());
    }
    Ok(())
}

pub fn parse_manifest(json: &str, app_version: &str) -> Result<ManifestSet> {
    let manifests: ManifestSet = serde_json::from_str(json)
        .map_err(|error| format!("The local component manifest could not be read. {error}"))?;
    for kind in [Component::Runtime, Component::Opencodex, Component::Codex] {
        validate(manifests.get(kind), app_version, kind)?;
    }
    Ok(manifests)
}

fn asset_url(manifest: &Manifest) -> Result<Url> {
    Url::parse(&format!(
        "https://github.com/QuantPixie/Advisor/releases/download/desktop-v{}/{}",
        manifest.version,
        archive_name(manifest)?,
    ))
    .map_err(|error| error.to_string())
}

pub fn archive_name(manifest: &Manifest) -> Result<String> {
    validate(manifest, &manifest.version, manifest.kind)?;
    Ok(format!(
        "QuantPixie-Advisor-{}-{}-{}-{}.tar.gz",
        manifest.kind.asset_label(),
        manifest.target,
        manifest.version,
        &manifest.sha256[..16],
    ))
}

fn trusted_url(url: &Url) -> bool {
    url.scheme() == "https"
        && url.port().is_none()
        && url.username().is_empty()
        && url.password().is_none()
        && matches!(
            url.host_str(),
            Some(
                "github.com"
                    | "release-assets.githubusercontent.com"
                    | "objects.githubusercontent.com"
            )
        )
}

fn canceled(cancel: &AtomicBool) -> Result<()> {
    if cancel.load(Ordering::Relaxed) {
        Err("Component installation was canceled.".into())
    } else {
        Ok(())
    }
}

fn download(manifest: &Manifest, cancel: &AtomicBool) -> Result<Response> {
    let client = Client::builder()
        .redirect(Policy::none())
        .connect_timeout(Duration::from_secs(15))
        // This is the blocking client's per-operation timeout. A stalled response cannot
        // indefinitely delay cancellation, and the install loop bounds total elapsed time.
        .timeout(Duration::from_secs(20))
        .build()
        .map_err(|error| error.to_string())?;
    let mut url = asset_url(manifest)?;
    for _ in 0..5 {
        canceled(cancel)?;
        if !trusted_url(&url) {
            return Err("The component download was redirected to an unexpected address.".into());
        }
        let response = client
            .get(url.clone())
            .send()
            .map_err(|error| format!("Component download failed. {}", error.without_url()))?;
        if response.status().is_redirection() {
            if let Some(next) = response.headers().get(LOCATION) {
                url = url
                    .join(next.to_str().map_err(|error| error.to_string())?)
                    .map_err(|error| error.to_string())?;
                continue;
            }
        }
        if response.status() == reqwest::StatusCode::OK {
            return Ok(response);
        }
        return Err(format!(
            "Component download returned HTTP {}.",
            response.status()
        ));
    }
    Err("Too many component download redirects.".into())
}

pub fn python(root: &Path) -> PathBuf {
    if cfg!(windows) {
        root.join("python").join("python.exe")
    } else {
        root.join("python").join("bin").join("python3")
    }
}

fn layout(kind: Component, root: &Path) -> (PathBuf, Option<PathBuf>) {
    match kind {
        Component::Runtime => (python(root), Some(root.join("runner.py"))),
        Component::Codex => (
            root.join("codex_cli_bin")
                .join("bin")
                .join(if cfg!(windows) { "codex.exe" } else { "codex" }),
            None,
        ),
        Component::Opencodex => (
            root.join("bin")
                .join(if cfg!(windows) { "bun.exe" } else { "bun" }),
            Some(
                root.join("node_modules")
                    .join("@bitkyc08")
                    .join("opencodex")
                    .join("src")
                    .join("cli")
                    .join("index.ts"),
            ),
        ),
    }
}

fn component_path(cache: &Path, manifest: &Manifest) -> PathBuf {
    cache.join(&manifest.sha256[..16])
}

pub fn installed(cache: &Path, manifest: &Manifest) -> Result<Option<PathBuf>> {
    validate(manifest, &manifest.version, manifest.kind)?;
    let root = component_path(cache, manifest);
    match fs::read_to_string(root.join(".runtime-sha256")) {
        Ok(marker) if marker.trim() == manifest.sha256 => {
            let (program, entry) = layout(manifest.kind, &root);
            Ok(
                (program.is_file() && entry.as_ref().is_none_or(|path| path.is_file()))
                    .then_some(root),
            )
        }
        Ok(_) => Ok(None),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(error) => Err(error.to_string()),
    }
}

pub fn cached_tools(cache: &Path, manifests: &ManifestSet) -> ToolPaths {
    ToolPaths {
        opencodex: installed(cache, &manifests.opencodex).ok().flatten(),
        codex: installed(cache, &manifests.codex).ok().flatten(),
    }
}

pub fn silent(command: &mut Command) {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
    }
    #[cfg(not(windows))]
    let _ = command;
}

fn verify(kind: Component, root: &Path, scratch: &Path, cancel: &AtomicBool) -> Result<()> {
    let (executable, entry) = layout(kind, root);
    let mut command = Command::new(executable);
    silent(&mut command);
    if kind == Component::Runtime {
        command.args(["-I", "-B"]);
    }
    if let Some(file) = entry {
        command.arg(file);
    }
    command
        .arg(if kind == Component::Runtime {
            "--verify"
        } else {
            "--version"
        })
        .current_dir(root)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::from(
            File::create(scratch.join("verify.log")).map_err(|error| error.to_string())?,
        ));
    if kind != Component::Runtime {
        for key in [
            "HOME",
            "USERPROFILE",
            "APPDATA",
            "LOCALAPPDATA",
            "XDG_CONFIG_HOME",
            "XDG_DATA_HOME",
            "CODEX_HOME",
            "OPENCODEX_HOME",
        ] {
            command.env(key, scratch);
        }
    }
    let mut child = command
        .spawn()
        .map_err(|error| format!("Component could not run. {error}"))?;
    let deadline = Instant::now() + Duration::from_secs(60);
    loop {
        if cancel.load(Ordering::Relaxed) || Instant::now() >= deadline {
            let _ = child.kill();
            let _ = child.wait();
            canceled(cancel)?;
            return Err("Component verification timed out.".into());
        }
        match child.try_wait() {
            Ok(Some(status)) if status.success() => return Ok(()),
            Ok(Some(status)) => {
                let log = fs::read(scratch.join("verify.log")).unwrap_or_default();
                let text = String::from_utf8_lossy(&log[log.len().saturating_sub(1200)..]);
                return Err(format!(
                    "Component verification failed ({status}). {}",
                    text.trim()
                ));
            }
            Ok(None) => thread::sleep(Duration::from_millis(50)),
            Err(error) => {
                let _ = child.kill();
                let _ = child.wait();
                return Err(error.to_string());
            }
        }
    }
}

pub fn install(
    cache: &Path,
    manifest: &Manifest,
    archive_path: Option<&Path>,
    cancel: &AtomicBool,
    mut report: impl FnMut(Progress),
    replace: bool,
) -> Result<PathBuf> {
    validate(manifest, &manifest.version, manifest.kind)?;
    canceled(cancel)?;
    private_directory(cache).map_err(|error| error.to_string())?;
    let lock = OpenOptions::new()
        .write(true)
        .create(true)
        .truncate(false)
        .open(cache.join(format!(".install-{}.lock", &manifest.sha256[..16])))
        .map_err(|error| error.to_string())?;
    FileExt::try_lock_exclusive(&lock).map_err(|_| "This component is already being installed.")?;
    if !replace {
        if let Some(root) = installed(cache, manifest)? {
            return Ok(root);
        }
    }
    let scratch = tempfile::Builder::new()
        .prefix(".install-")
        .tempdir_in(cache)
        .map_err(|error| error.to_string())?;
    let archive = scratch.path().join("component.tar.gz");
    let stage = if archive_path.is_some() {
        "reading"
    } else {
        "downloading"
    };
    report(Progress {
        stage,
        percentage: Some(0),
    });
    let mut input: Box<dyn Read> = if let Some(file) = archive_path {
        Box::new(File::open(file).map_err(|error| error.to_string())?)
    } else {
        Box::new(download(manifest, cancel)?)
    };
    let mut output = File::create(&archive).map_err(|error| error.to_string())?;
    let mut received = 0;
    let mut last = 0;
    let mut buffer = [0_u8; 64 * 1024];
    let mut digest = Sha256::new();
    let deadline = Instant::now() + Duration::from_secs(15 * 60);
    loop {
        canceled(cancel)?;
        if Instant::now() >= deadline {
            return Err("Component download or archive read timed out.".into());
        }
        let read = input.read(&mut buffer);
        canceled(cancel)?;
        let count = read.map_err(|error| error.to_string())?;
        if count == 0 {
            break;
        }
        received += count as u64;
        if received > manifest.bytes {
            return Err("Component archive has the wrong size.".into());
        }
        output
            .write_all(&buffer[..count])
            .map_err(|error| error.to_string())?;
        digest.update(&buffer[..count]);
        let progress = (received * 100 / manifest.bytes) as u8;
        if progress != last {
            last = progress;
            report(Progress {
                stage,
                percentage: Some(progress),
            });
        }
    }
    drop(output);
    if received != manifest.bytes || format!("{:x}", digest.finalize()) != manifest.sha256 {
        return Err("Component archive did not match the expected size and SHA-256.".into());
    }
    report(Progress {
        stage: "verifying",
        percentage: None,
    });
    let root = scratch.path().join("files");
    fs::create_dir(&root).map_err(|error| error.to_string())?;
    unpack(&archive, &root, cancel)?;
    verify(manifest.kind, &root, scratch.path(), cancel)?;
    canceled(cancel)?;
    fs::write(
        root.join(".runtime-sha256"),
        format!("{}\n", manifest.sha256),
    )
    .map_err(|error| error.to_string())?;
    let current = component_path(cache, manifest);
    if current.exists() {
        let backup = scratch.path().join("previous");
        fs::rename(&current, &backup).map_err(|error| error.to_string())?;
        if let Err(error) = fs::rename(&root, &current) {
            let _ = fs::rename(backup, &current);
            return Err(error.to_string());
        }
    } else {
        fs::rename(root, &current).map_err(|error| error.to_string())?;
    }
    Ok(current)
}

fn unpack(archive: &Path, root: &Path, cancel: &AtomicBool) -> Result<()> {
    let file = File::open(archive).map_err(|error| error.to_string())?;
    let mut entries = tar::Archive::new(flate2::read::GzDecoder::new(file));
    for entry in entries.entries().map_err(|error| error.to_string())? {
        canceled(cancel)?;
        // The digest was verified before extraction; unpack_in also refuses paths outside root.
        let extracted = entry
            .and_then(|mut entry| entry.unpack_in(root))
            .map_err(|error| format!("Component archive could not be extracted. {error}"))?;
        if !extracted {
            return Err("Component archive contains an invalid path.".into());
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn manifest(kind: Component, bytes: &[u8]) -> Manifest {
        Manifest {
            kind,
            schema: 1,
            target: host_target().into(),
            version: "1.2.3".into(),
            sha256: format!("{:x}", Sha256::digest(bytes)),
            bytes: bytes.len() as u64,
        }
    }

    #[test]
    fn manifest_binds_platform_version_kind_length_and_digest() {
        let original = manifest(Component::Runtime, b"data");
        let manifests = ManifestSet {
            runtime: original.clone(),
            opencodex: manifest(Component::Opencodex, b"ocx"),
            codex: manifest(Component::Codex, b"cli"),
        };
        let json = serde_json::to_string(&manifests).unwrap();
        assert!(parse_manifest(&json, "1.2.3").is_ok());
        assert!(parse_manifest(&json, "9.9.9").is_err());
        assert!(validate(&original, "1.2.3", Component::Codex).is_err());
        let malformed = Manifest {
            target: "other".into(),
            ..original.clone()
        };
        assert!(validate(&malformed, "1.2.3", Component::Runtime).is_err());
        let malformed = Manifest {
            bytes: u64::MAX,
            ..original.clone()
        };
        assert!(validate(&malformed, "1.2.3", Component::Runtime).is_err());
        let malformed = Manifest {
            sha256: "z".repeat(64),
            ..original
        };
        assert!(validate(&malformed, "1.2.3", Component::Runtime).is_err());
    }

    #[test]
    fn release_redirects_stay_on_known_https_hosts() {
        assert!(trusted_url(
            &asset_url(&manifest(Component::Runtime, b"data")).unwrap()
        ));
        assert!(trusted_url(
            &Url::parse("https://release-assets.githubusercontent.com/file").unwrap()
        ));
        for invalid in [
            "http://github.com/download",
            "https://github.com.attacker.example/download",
            "https://evil@github.com/download",
            "https://github.com:444/download",
        ] {
            assert!(!trusted_url(&Url::parse(invalid).unwrap()));
        }
    }

    #[test]
    fn wrong_hash_or_canceled_install_never_publishes() {
        let directory = tempfile::tempdir().unwrap();
        let cache = directory.path().join("cache");
        let archive = directory.path().join("input.tar.gz");
        fs::write(&archive, b"data").unwrap();
        let manifest = manifest(Component::Runtime, b"fake");
        let cancel = AtomicBool::new(false);
        let error = install(&cache, &manifest, Some(&archive), &cancel, |_| {}, false).unwrap_err();
        assert!(error.contains("SHA-256"));
        assert!(installed(&cache, &manifest).unwrap().is_none());
        cancel.store(true, Ordering::Relaxed);
        let error = install(&cache, &manifest, Some(&archive), &cancel, |_| {}, false).unwrap_err();
        assert!(error.contains("canceled"));
        assert!(fs::read_dir(&cache)
            .unwrap()
            .all(|file| !file.unwrap().path().is_dir()));
    }

    #[cfg(unix)]
    #[test]
    fn verified_archive_is_reusable_and_failed_repair_keeps_existing_runtime() {
        let temporary = tempfile::tempdir().unwrap();
        let cache = temporary.path().join("cache");
        let archive = temporary.path().join("runtime.tar.gz");
        let source = [
            ("python/bin/python3", &b"#!/bin/sh\nexit 0\n"[..]),
            ("runner.py", &b"unused test runner\n"[..]),
        ];
        let mut builder = tar::Builder::new(flate2::write::GzEncoder::new(
            File::create(&archive).unwrap(),
            flate2::Compression::fast(),
        ));
        for (path, data) in source {
            let mut header = tar::Header::new_gnu();
            header.set_size(data.len() as u64);
            header.set_mode(0o755);
            header.set_cksum();
            builder.append_data(&mut header, path, data).unwrap();
        }
        builder.into_inner().unwrap().finish().unwrap();
        let manifest = manifest(Component::Runtime, &fs::read(&archive).unwrap());
        let cancel = AtomicBool::new(false);
        let first = install(&cache, &manifest, Some(&archive), &cancel, |_| {}, false).unwrap();
        assert_eq!(installed(&cache, &manifest).unwrap(), Some(first.clone()));
        fs::write(&archive, b"invalid replacement").unwrap();
        assert_eq!(
            install(&cache, &manifest, None, &cancel, |_| {}, false).unwrap(),
            first
        );
        assert!(install(&cache, &manifest, Some(&archive), &cancel, |_| {}, true).is_err());
        assert_eq!(installed(&cache, &manifest).unwrap(), Some(first));
    }
}
