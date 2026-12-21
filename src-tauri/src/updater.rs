use crate::config::{AppConfig, APP_VERSION, GITHUB_REPO};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::fs;
use std::path::{Path, PathBuf};

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ReleaseInfo {
    pub tag_name: String,
    pub notes: String,
    pub exe_url: String,
    pub exe_name: String,
    pub sha_url: Option<String>,
    pub html_url: String,
    pub is_newer: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct UpdateCheckOutcome {
    pub status: String, // "up_to_date" | "available" | "not_modified" | "error"
    pub current_version: String,
    pub release: Option<ReleaseInfo>,
    pub message: String,
}

/// Parses version tags such as `v1.0.0-Rust`, `v1.0.1`, `1.2.3`.
/// Returns `(major, minor, patch, is_rust_tagged)`.
pub fn parse_semver(tag: &str) -> Option<(u32, u32, u32, bool)> {
    let trimmed = tag.trim().trim_start_matches(['v', 'V']);
    let lower = trimmed.to_lowercase();
    let is_rust = lower.contains("-rust");
    let core = trimmed.split('-').next().unwrap_or("");
    let parts: Vec<&str> = core.split('.').collect();
    if parts.len() < 2 {
        return None;
    }
    let major = parts[0].parse::<u32>().ok()?;
    let minor = parts[1].parse::<u32>().ok()?;
    let patch = parts.get(2).and_then(|s| s.parse::<u32>().ok()).unwrap_or(0);
    Some((major, minor, patch, is_rust))
}

/// Returns true if `remote_tag` is newer than `current_tag`.
/// Handles the initial `v1.0.0-Rust` -> `v1.0.1` transition cleanly:
/// `(1,0,0)` with `-Rust` is older than `(1,0,0)` final or `(1,0,1)`.
pub fn is_newer_version(remote_tag: &str, current_tag: &str) -> bool {
    let Some((rm, rn, rp, r_rust)) = parse_semver(remote_tag) else {
        return false;
    };
    let Some((cm, cn, cp, c_rust)) = parse_semver(current_tag) else {
        return true;
    };
    if (rm, rn, rp) != (cm, cn, cp) {
        return (rm, rn, rp) > (cm, cn, cp);
    }
    // Same numeric version: non-suffixed release is considered newer than `-Rust` pre-suffix
    c_rust && !r_rust
}

pub fn cleanup_old_binaries(base_dir: &Path) {
    for name in ["LyricOverlay.exe.old", "LyricOverlay.exe.new", "LyricNow.exe.old"] {
        let p = base_dir.join(name);
        if p.exists() {
            let _ = fs::remove_file(&p);
        }
    }
    let stage = base_dir.join("update_stage");
    if stage.exists() {
        let _ = fs::remove_dir_all(&stage);
    }
}

fn parse_release_json(json: &serde_json::Value) -> Option<ReleaseInfo> {
    let tag_name = json.get("tag_name")?.as_str()?.trim().to_string();
    let notes = json
        .get("body")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let html_url = json
        .get("html_url")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();

    let assets = json.get("assets")?.as_array()?;
    let mut exe_url = String::new();
    let mut exe_name = String::new();
    let mut sha_url: Option<String> = None;

    for asset in assets {
        let name = asset.get("name").and_then(|v| v.as_str()).unwrap_or("");
        let dl = asset
            .get("browser_download_url")
            .and_then(|v| v.as_str())
            .unwrap_or("");
        let low = name.to_lowercase();
        // Only accept LyricOverlay Rust binaries (prevents downgrading/clashing with legacy Python LyricNow.exe)
        if low == "lyricoverlay.exe" || (low.starts_with("lyricoverlay") && low.ends_with(".exe")) {
            exe_url = dl.to_string();
            exe_name = name.to_string();
        } else if low == "sha256sums.txt" || low.ends_with(".sha256") {
            sha_url = Some(dl.to_string());
        }
    }

    if exe_url.is_empty() {
        return None;
    }

    let is_newer = is_newer_version(&tag_name, APP_VERSION);
    Some(ReleaseInfo {
        tag_name,
        notes,
        exe_url,
        exe_name,
        sha_url,
        html_url,
        is_newer,
    })
}

/// Checks GitHub Releases using ETag / If-None-Match to avoid unauthenticated rate limits.
pub async fn check_for_updates(
    client: &reqwest::Client,
    cfg: &mut AppConfig,
) -> UpdateCheckOutcome {
    let url = format!("https://api.github.com/repos/{GITHUB_REPO}/releases/latest");
    let mut req = client
        .get(&url)
        .header("Accept", "application/vnd.github+json")
        .header("User-Agent", format!("LyricOverlay/{APP_VERSION}"));

    if !cfg.updater_etag.trim().is_empty() {
        req = req.header("If-None-Match", cfg.updater_etag.trim());
    }

    let resp = match req.send().await {
        Ok(r) => r,
        Err(e) => {
            return UpdateCheckOutcome {
                status: "error".to_string(),
                current_version: APP_VERSION.to_string(),
                release: None,
                message: e.to_string(),
            };
        }
    };

    if resp.status().as_u16() == 304 {
        if let Some(cached) = &cfg.updater_cached_release {
            if let Some(rel) = parse_release_json(cached) {
                if rel.is_newer {
                    return UpdateCheckOutcome {
                        status: "available".to_string(),
                        current_version: APP_VERSION.to_string(),
                        release: Some(rel),
                        message: "Update available (cached ETag)".to_string(),
                    };
                }
            }
        }
        return UpdateCheckOutcome {
            status: "not_modified".to_string(),
            current_version: APP_VERSION.to_string(),
            release: None,
            message: "Up to date".to_string(),
        };
    }

    if !resp.status().is_success() {
        return UpdateCheckOutcome {
            status: "error".to_string(),
            current_version: APP_VERSION.to_string(),
            release: None,
            message: format!("HTTP {}", resp.status()),
        };
    }

    if let Some(etag) = resp.headers().get("etag").and_then(|v| v.to_str().ok()) {
        cfg.updater_etag = etag.to_string();
    }

    let json = match resp.json::<serde_json::Value>().await {
        Ok(v) => v,
        Err(e) => {
            return UpdateCheckOutcome {
                status: "error".to_string(),
                current_version: APP_VERSION.to_string(),
                release: None,
                message: e.to_string(),
            };
        }
    };

    cfg.updater_cached_release = Some(json.clone());

    match parse_release_json(&json) {
        Some(rel) if rel.is_newer => UpdateCheckOutcome {
            status: "available".to_string(),
            current_version: APP_VERSION.to_string(),
            release: Some(rel),
            message: "New version available".to_string(),
        },
        Some(rel) => UpdateCheckOutcome {
            status: "up_to_date".to_string(),
            current_version: APP_VERSION.to_string(),
            release: Some(rel),
            message: "Already on latest version".to_string(),
        },
        None => UpdateCheckOutcome {
            status: "up_to_date".to_string(),
            current_version: APP_VERSION.to_string(),
            release: None,
            message: "No LyricOverlay.exe asset in latest release".to_string(),
        },
    }
}

pub fn extract_expected_sha256(sums_text: &str, exe_name: &str) -> Option<String> {
    let target = exe_name.to_lowercase();
    for line in sums_text.lines() {
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        let parts: Vec<&str> = trimmed.split_whitespace().collect();
        if parts.len() >= 2 {
            let hash = parts[0].trim().to_lowercase();
            let fname = parts[1].trim_start_matches('*').to_lowercase();
            if hash.len() == 64 && hash.chars().all(|c| c.is_ascii_hexdigit()) {
                if fname == target || fname.ends_with(&format!("/{target}")) || fname.ends_with("lyricoverlay.exe") {
                    return Some(hash);
                }
            }
        } else if parts.len() == 1 && parts[0].len() == 64 && parts[0].chars().all(|c| c.is_ascii_hexdigit()) {
            return Some(parts[0].to_lowercase());
        }
    }
    None
}

/// Downloads the release binary, verifies SHA-256 (when `SHA256SUMS.txt` is published),
/// and performs safe Windows rename-swap. Returns the staged/applied executable path.
pub async fn download_and_stage_update(
    client: &reqwest::Client,
    base_dir: &Path,
    release: &ReleaseInfo,
    apply_immediately: bool,
) -> Result<PathBuf, String> {
    let stage_dir = base_dir.join("update_stage");
    fs::create_dir_all(&stage_dir).map_err(|e| e.to_string())?;
    let staged_exe = stage_dir.join(&release.exe_name);

    let bytes = client
        .get(&release.exe_url)
        .header("User-Agent", format!("LyricOverlay/{APP_VERSION}"))
        .send()
        .await
        .map_err(|e| format!("Download failed: {e}"))?
        .error_for_status()
        .map_err(|e| format!("Download HTTP error: {e}"))?
        .bytes()
        .await
        .map_err(|e| format!("Read stream failed: {e}"))?;

    if bytes.len() < 512_000 {
        return Err("Downloaded binary is unexpectedly small; aborting update.".to_string());
    }

    // Verify SHA-256 if SHA256SUMS.txt is attached
    if let Some(sha_url) = &release.sha_url {
        let sums = client
            .get(sha_url)
            .header("User-Agent", format!("LyricOverlay/{APP_VERSION}"))
            .send()
            .await
            .map_err(|e| format!("Failed to fetch SHA256SUMS.txt: {e}"))?
            .text()
            .await
            .map_err(|e| format!("Failed to read SHA256SUMS.txt: {e}"))?;

        if let Some(expected) = extract_expected_sha256(&sums, &release.exe_name) {
            let mut hasher = Sha256::new();
            hasher.update(&bytes);
            let actual = hex::encode(hasher.finalize());
            if actual != expected {
                return Err(format!(
                    "SHA-256 mismatch! expected={expected}, actual={actual}"
                ));
            }
        }
    }

    fs::write(&staged_exe, &bytes).map_err(|e| format!("Write staged exe failed: {e}"))?;

    if apply_immediately {
        apply_staged_update(&staged_exe)?;
    }

    Ok(staged_exe)
}

/// Safe Windows rename-swap: Windows permits renaming a running `.exe` even while mapped.
pub fn apply_staged_update(staged_exe: &Path) -> Result<PathBuf, String> {
    if !staged_exe.exists() {
        return Err("Staged update executable not found".to_string());
    }
    let current_exe = std::env::current_exe().map_err(|e| e.to_string())?;
    let backup_exe = current_exe.with_extension("exe.old");
    if backup_exe.exists() {
        let _ = fs::remove_file(&backup_exe);
    }
    fs::rename(&current_exe, &backup_exe)
        .map_err(|e| format!("Rename current exe failed: {e}"))?;
    if let Err(e) = fs::copy(staged_exe, &current_exe) {
        // Rollback cleanly if copy fails
        let _ = fs::rename(&backup_exe, &current_exe);
        return Err(format!("Install new exe failed: {e}"));
    }
    let _ = fs::remove_file(staged_exe);
    Ok(current_exe)
}

