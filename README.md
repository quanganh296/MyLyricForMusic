# LyricOverlay (Rust + Tauri v2)

Calm, lightweight floating lyrics, karaoke, and YouTube playlist overlay for Windows 10 / 11 — written in **Rust + Tauri v2 (WebView2)**.

## Highlights
- **Native Rust Performance**: Event-driven Windows GSMTC timeline listener (`LastUpdatedTime` compensated + `<200ms` smooth slew clock), 0% CPU when paused or hidden.
- **Live Audio Intelligence (WASAPI Loopback)**:
  - 3-band biquad DSP for live BPM & Vocal Activity Detection (`VOCAL` / `BEAT-ONLY` / `SILENT`), holding `... (Nhạc đệm) ...` during pre-rap instrumental breaks until vocals enter.
  - Automatic Remix / Speed-Up / Slowed tempo adaptation with strict `1.00x` reset on original songs.
  - Pure-Rust **AcoustID Chromaprint** audio fingerprinting (`rusty-chromaprint`) and offline **`whisper.cpp`** (`ggml-base.bin`) opening-line alignment & song identification.
- **Whole-Song Contextual LLM Translation**: Translates full lyrics cohesively via **Groq LLM** (`llama-3.3-70b-versatile`) with Romaji/Pinyin & permanent disk caching (falls back cleanly to Google Translate).
- **Calm Distraction-Free UI**: Windows DWM Acrylic frosted backdrop, 60 FPS GPU-composited lyric transitions, `Lyric | Karaoke | Video` modes, ~48px Top/Bottom Pill Dock, Ghost Mode (`WS_EX_TRANSPARENT`), fullscreen auto-hide, per-monitor memory, system volume & output switcher, Bluetooth battery readout, and 8 UI languages (`vi`, `en`, `ja`, `zh`, `ko`, `th`, `es`, `fr`).

## Build from Source (Windows)
```powershell
cd src-tauri
cargo test
cargo build --release
```
The compiled binary is produced at `src-tauri/target/release/LyricOverlay.exe`.

## Optional Local Configuration (`config.json` — git-ignored)
Personal API keys (`groq_api_key`, `acoustid_api_key`) and local binaries/models (`ggml-base.bin`, `bin/yt-dlp.exe`, `bin/whisper/Release/whisper-cli.exe`) are stored locally and ignored by Git. Configure them directly inside **Settings -> Language & API**.

