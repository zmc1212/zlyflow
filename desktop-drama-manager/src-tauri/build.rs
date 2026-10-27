fn main() {
    tauri_build::try_build(
        tauri_build::Attributes::new().app_manifest(
            tauri_build::AppManifest::new().commands(&[
                "pick_media_files",
                "pick_media_folder",
                "pick_directory",
                "reveal_path",
                "open_path",
            ]),
        ),
    )
    .expect("failed to run tauri-build");
}
