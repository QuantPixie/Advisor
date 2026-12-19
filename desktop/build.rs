fn main() {
    println!("cargo:rerun-if-changed=runtime-manifest.json");
    let manifest = std::fs::read_to_string("runtime-manifest.json").unwrap_or_default();
    // A source checkout can open a remote dashboard without downloading build assets.
    let target = std::path::PathBuf::from(std::env::var_os("OUT_DIR").unwrap());
    std::fs::write(target.join("components.json"), manifest).unwrap();
    let commands = tauri_build::AppManifest::new().commands(&["preferences", "connect", "cancel"]);
    tauri_build::try_build(tauri_build::Attributes::new().app_manifest(commands)).unwrap();
}
