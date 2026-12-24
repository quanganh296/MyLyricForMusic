import { I18N, LANG_NAMES, tr } from "./i18n.js";

const { invoke } = window.__TAURI__.core;
const { listen } = window.__TAURI__.event;

// ============================================================================
// Application Reactive State
// ============================================================================

const state = {
  config: null,
  playlists: { playlists: [], active_playlist_id: null, active_index: 0 },
  capabilities: null,
  audio: null,
  batteries: [],
  track: null,
  lyrics: null,
  translation: null,
  ghostMode: false,
  debugHud: false,
  windowMaximized: false,
  isPlaying: false,
  position: 0,
  lrcTime: 0,
  lastTickPerfMs: 0,
  duration: 0,
  playbackRate: 1.0,
  tempoScale: 1.0,
  activeLineIdx: -2,
  lineStartSec: 0,
  lineSpanSec: 3.0,
  wordIdx: -1,
  lineProgress: 0,
  breakHold: false,
  pendingRelease: null,
  mandatoryUpdateActive: false,
  hlsInstance: null,
  internalVideoActive: false,
  internalVolume: 100,
  internalMuted: false,
  mirrorVideoActive: false,
  mirrorEmbedActive: false,
  mirrorEmbedLastSync: 0,
  mirrorEmbedLastPos: 0,
  mirrorVideoTrackKey: "",
};

// Persistent DOM elements mapped by lyric line index for smooth 60fps CSS transform glides!
const renderedLineEls = new Map();

const $ = (id) => document.getElementById(id);

function showToast(msg, ms = 2200) {
  const el = $("toast");
  el.textContent = msg;
  el.classList.add("visible");
  clearTimeout(el._timer);
  el._timer = setTimeout(() => el.classList.remove("visible"), ms);
}

function fmtTime(sec) {
  if (!Number.isFinite(sec) || sec < 0) return "0:00";
  const s = Math.floor(sec);
  const m = Math.floor(s / 60);
  const r = s % 60;
  return `${m}:${r < 10 ? "0" : ""}${r}`;
}

function lang() {
  return state.config?.app_lang || "vi";
}

// ============================================================================
// Localization & Visual Theme Application
// ============================================================================

function applyI18n() {
  const l = lang();
  document.querySelectorAll("[data-i18n]").forEach((el) => {
    const key = el.getAttribute("data-i18n");
    if (key) el.textContent = tr(l, key);
  });
  document.querySelectorAll("[data-i18n-placeholder]").forEach((el) => {
    const key = el.getAttribute("data-i18n-placeholder");
    if (key) el.setAttribute("placeholder", tr(l, key));
  });
}

function computeResponsiveFontMetrics({ stageW, stageH, baseFont, hasSub, hasRom, lineMode, isPill }) {
  const userScale = Math.max(0.6, Math.min(2.0, (baseFont || 21) / 21));

  if (isPill) {
    const pillFont = Math.max(13, Math.min(21, Math.round(16 * userScale)));
    return { fontSize: pillFont, stepY: Math.round(pillFont * 2.4) };
  }

  const w = Math.max(180, stageW || window.innerWidth || 640);
  const h = Math.max(52, stageH || Math.max(80, (window.innerHeight || 280) - 106));

  // Smooth proportional scaling across all window sizes:
  // compact (~300px) -> ~16-18px | default (~650px) -> ~20-21px | maximized (1920px) -> ~46-60px
  const fromW = 9 + w * 0.036;
  const fromH = 13.5 + h * 0.044;
  let autoBase = Math.min(fromW, fromH);

  if (lineMode === 0) autoBase *= 1.10;
  else if (lineMode === 1) autoBase *= 1.04;

  if (hasSub) {
    autoBase *= hasRom ? 0.85 : 0.90;
  }

  const scaled = autoBase * userScale;
  const maxByW = Math.max(14, w / 8.5);
  const maxByH = Math.max(13, h / (hasSub ? (hasRom ? 5.2 : 4.2) : (lineMode === 0 ? 2.0 : 2.8)));
  const fontSize = Math.round(Math.max(12, Math.min(84, maxByW, maxByH, scaled)) * 10) / 10;

  let stepY;
  if (hasSub) {
    const mult = hasRom ? 4.9 : 4.45;
    const minClear = fontSize * (hasRom ? 3.8 : 3.25);
    stepY = Math.round(Math.max(minClear, Math.min(fontSize * mult, h * 0.39)));
  } else {
    const rawStep = fontSize * 2.55;
    stepY = Math.round(Math.max(fontSize * 1.9, Math.min(rawStep, h * 0.34)));
  }

  return { fontSize, stepY };
}

function updateResponsiveTypography() {
  const cfg = state.config;
  if (!cfg) return;
  const stage = $("lyric-stage");
  const root = document.documentElement;
  const isPill = cfg.dock_mode === "top" || cfg.dock_mode === "bottom";
  const b = state.translation;
  const hasRom = Boolean(
    b && cfg.enable_romanization && (b.romanizations || []).some((s) => s && s.trim().length > 0)
  );
  const hasTrans = Boolean(
    b && cfg.enable_translation && (b.translations || []).some((s) => s && s.trim().length > 0)
  );
  const hasSub = hasRom || hasTrans;

  const { fontSize, stepY } = computeResponsiveFontMetrics({
    stageW: stage?.clientWidth || 0,
    stageH: stage?.clientHeight || 0,
    baseFont: cfg.font_size || 21,
    hasSub,
    hasRom,
    lineMode: cfg.line_mode ?? 2,
    isPill,
  });

  root.style.setProperty("--font-size", `${fontSize}px`);
  root.style.setProperty("--step-y", `${stepY}px`);
}

function applyMaximizedUI(isMax) {
  state.windowMaximized = !!isMax;
  $("app-shell")?.classList.toggle("maximized", state.windowMaximized);
  $("icon-win-max")?.classList.toggle("hidden", state.windowMaximized);
  $("icon-win-restore")?.classList.toggle("hidden", !state.windowMaximized);
  requestAnimationFrame(updateResponsiveTypography);
}

function applyVisualConfig() {
  const cfg = state.config;
  if (!cfg) return;
  const root = document.documentElement;
  root.style.setProperty("--font-family", `"${cfg.font_family || "Segoe UI"}", system-ui, sans-serif`);
  root.style.setProperty("--color-highlight", cfg.color_highlight || "#eef2f7");
  root.style.setProperty("--color-accent", cfg.color_accent || "#7dd3fc");
  root.style.setProperty("--bg-alpha", String(Math.max(0.25, Math.min(0.95, cfg.bg_opacity ?? 0.84))));

  const shell = $("app-shell");
  shell.classList.toggle("always-top-bar", !!cfg.always_show_controls);
  shell.classList.toggle("dock-pill", cfg.dock_mode === "top" || cfg.dock_mode === "bottom");

  // Segmented mode buttons (sync BOTH main top bar & compact hamburger menu!)
  document.querySelectorAll("#mode-segmented .seg-btn, #menu-mode-segmented .seg-btn").forEach((btn) => {
    btn.classList.toggle("active", Number(btn.dataset.mode) === cfg.display_mode);
  });

  // Alignment & line count classes
  const stage = $("lyric-stage");
  stage.classList.remove("align-center", "align-left", "align-right", "line-mode-0", "line-mode-1", "line-mode-2");
  stage.classList.add(
    cfg.align_mode === 1 ? "align-left" : cfg.align_mode === 2 ? "align-right" : "align-center"
  );
  stage.classList.add(`line-mode-${cfg.line_mode ?? 2}`);

  // Video split pane visibility
  const showVideo = cfg.display_mode === 1 || (cfg.display_mode === 3 && cfg.karaoke_show_video);
  $("video-pane").classList.toggle("hidden", !showVideo);

  // Overflow menu badges
  $("mb-trans").textContent = cfg.enable_translation ? "ON" : "OFF";
  $("mb-rom").textContent = cfg.enable_romanization ? "ON" : "OFF";

  // Refresh translation / romanization text visibility, responsive typography & active Karaoke mode immediately!
  refreshTranslationBindings();
  updateResponsiveTypography();
  requestAnimationFrame(updateResponsiveTypography);
  updateKaraokeVisual(state.activeLineIdx, state.lineProgress, state.wordIdx, state.lrcTime);
}

// ============================================================================
// Smooth 60fps Apple Music-Style Lyric Stack Renderer
// ============================================================================

function clearLyricViewport() {
  const vp = $("lyric-viewport");
  vp.innerHTML = "";
  renderedLineEls.clear();
  state.activeLineIdx = -2;
}

function createLineElement(idx) {
  const line = state.lyrics?.lines?.[idx];
  const el = document.createElement("div");
  el.className = "lyric-item slot-enter";
  el.dataset.idx = String(idx);

  const main = document.createElement("div");
  main.className = "line-main";
  main.textContent = line ? line.text : "";

  const rom = document.createElement("div");
  rom.className = "line-romaji";

  const trans = document.createElement("div");
  trans.className = "line-trans";

  el.append(main, rom, trans);
  applyLineExtras(idx, el);
  return el;
}

function applyLineExtras(idx, el) {
  const cfg = state.config;
  const bundle = state.translation;
  const romEl = el.querySelector(".line-romaji");
  const transEl = el.querySelector(".line-trans");
  if (!romEl || !transEl) return;

  const romText = cfg?.enable_romanization && bundle?.romanizations?.[idx] ? bundle.romanizations[idx] : "";
  const trText = cfg?.enable_translation && bundle?.translations?.[idx] ? bundle.translations[idx] : "";

  romEl.textContent = romText;
  romEl.classList.toggle("has-text", Boolean(romText));
  transEl.textContent = trText;
  transEl.classList.toggle("has-text", Boolean(trText));
}

function refreshTranslationBindings() {
  const cfg = state.config;
  const b = state.translation;
  const hasSub =
    Boolean(
      b &&
        ((cfg?.enable_translation && (b.translations || []).some((s) => s && s.trim().length > 0)) ||
          (cfg?.enable_romanization && (b.romanizations || []).some((s) => s && s.trim().length > 0)))
    );
  $("lyric-stage").classList.toggle("has-subtitles", hasSub);
  for (const [idx, el] of renderedLineEls.entries()) {
    applyLineExtras(idx, el);
  }
  updateResponsiveTypography();
}

function splitKaraokeTokens(text) {
  const s = String(text || "");
  if (!s) return [];
  // Detect CJK / Japanese / Korean / Thai dense scripts -> split cleanly by 1-2 characters or spaces
  const hasDense = /[\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af\u0e00-\u0e7f]/.test(s);
  if (hasDense) {
    const tokens = [];
    let buf = "";
    for (const ch of s) {
      if (/\s/.test(ch)) {
        if (buf) {
          tokens.push(buf + ch);
          buf = "";
        } else if (tokens.length > 0) {
          tokens[tokens.length - 1] += ch;
        }
      } else if (/[\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af\u0e00-\u0e7f]/.test(ch)) {
        if (buf) {
          tokens.push(buf);
          buf = "";
        }
        tokens.push(ch);
      } else {
        buf += ch;
      }
    }
    if (buf) tokens.push(buf);
    return tokens;
  }
  // Latin / Vietnamese / English: preserve words with their trailing space so wrapping stays natural
  const matches = s.match(/\S+\s*/g);
  return matches && matches.length > 0 ? matches : [s];
}

function tokenWeight(tok) {
  const clean = tok.trim();
  if (!clean) return 0.35;
  const isCjk = /[\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af]/.test(clean);
  if (isCjk) return Math.max(1.2, clean.length * 1.45);
  return Math.max(1.0, clean.length * 0.72 + 0.55);
}

function updateKaraokeVisual(activeIdx, lineProgress, wordIdx, lrcTime) {
  const cfg = state.config;
  if (!cfg || !state.lyrics || activeIdx < 0) return;
  const el = renderedLineEls.get(activeIdx);
  if (!el) return;
  const mainEl = el.querySelector(".line-main");
  if (!mainEl) return;

  const line = state.lyrics.lines[activeIdx];
  if (!line) return;

  if (cfg.display_mode !== 3) {
    // Non-karaoke mode: restore clean solid plain text immediately
    if (mainEl.dataset.karaokeRendered === "1") {
      mainEl.dataset.karaokeRendered = "0";
      mainEl.textContent = line.text;
    }
    return;
  }

  const hasWordTs = Array.isArray(line.words) && line.words.length > 0;
  const span = Math.max(0.35, Number.isFinite(state.lineSpanSec) ? state.lineSpanSec : 3.0);
  const startT = Number.isFinite(state.lineStartSec) ? state.lineStartSec : line.time || 0;
  const nowT = Number.isFinite(lrcTime) ? lrcTime : startT + lineProgress * span;

  // Build per-token spans once per active line
  if (mainEl.dataset.karaokeRendered !== "1") {
    mainEl.innerHTML = "";
    const toks = hasWordTs ? line.words.map((w) => w.text) : splitKaraokeTokens(line.text);
    const weights = toks.map(tokenWeight);
    const totalW = weights.reduce((a, b) => a + b, 0) || 1;
    let cum = 0;

    toks.forEach((tokText, i) => {
      const sp = document.createElement("span");
      sp.className = "k-tok";
      sp.textContent = tokText;
      sp.dataset.w0 = String(cum / totalW);
      cum += weights[i];
      sp.dataset.w1 = String(cum / totalW);
      sp.style.setProperty("--w-pct", "0%");
      mainEl.appendChild(sp);
    });
    mainEl.dataset.karaokeRendered = "1";
    mainEl.dataset.totalWeight = String(totalW);
  }

  const spans = mainEl.querySelectorAll(".k-tok");
  if (hasWordTs) {
    // Exact Enhanced LRC word-by-word continuous left-to-right sweep!
    spans.forEach((sp, i) => {
      const wStart = line.words[i].time;
      const wEnd = i + 1 < line.words.length ? line.words[i + 1].time : startT + span;
      const wDur = Math.max(0.08, wEnd - wStart);
      const pct = Math.max(0, Math.min(1, (nowT - wStart) / wDur)) * 100;
      sp.style.setProperty("--w-pct", `${pct.toFixed(1)}%`);
    });
  } else {
    // Musical singing-speed sweep: caps overly long silent pauses before the next verse
    // so the light sweeps left-to-right at the true vocal speed!
    const totalW = Number(mainEl.dataset.totalWeight) || 12;
    const speedFactor = Math.max(0.65, (state.playbackRate || 1.0) * (state.tempoScale || 1.0));
    const naturalSingSec = Math.max(1.25, Math.min(5.8, (totalW * 0.14) / speedFactor));
    const singSpan =
      span <= 6.2
        ? Math.max(0.45, span * 0.92)
        : Math.min(span * 0.90, Math.max(naturalSingSec, 3.0));
    const elapsed = Math.max(0, nowT - startT);
    const effProg = Math.max(0, Math.min(1, elapsed / singSpan));

    spans.forEach((sp) => {
      const w0 = Number(sp.dataset.w0) || 0;
      const w1 = Number(sp.dataset.w1) || 1;
      const pct = Math.max(0, Math.min(1, (effProg - w0) / Math.max(0.001, w1 - w0))) * 100;
      sp.style.setProperty("--w-pct", `${pct.toFixed(1)}%`);
    });
  }
}

function updateLyricWindow(newIdx, breakHold) {
  const lyr = state.lyrics;
  const emptyEl = $("empty-state");
  const breakEl = $("break-indicator");

  if (!lyr || !Array.isArray(lyr.lines) || lyr.lines.length === 0 || lyr.uncertain) {
    clearLyricViewport();
    emptyEl.classList.remove("hidden");
    breakEl.classList.add("hidden");
    if (state.track) {
      $("empty-main").textContent = tr(lang(), "no_lyrics");
      $("empty-sub").textContent = tr(lang(), "no_lyrics_sub");
    } else {
      $("empty-main").textContent = tr(lang(), "waiting_media");
      $("empty-sub").textContent = tr(lang(), "waiting_sub");
    }
    return;
  }

  emptyEl.classList.add("hidden");

  if (newIdx < 0) {
    // Intro period before first lyric line
    breakEl.textContent = tr(lang(), "intro_hold");
    breakEl.classList.remove("hidden");
  } else if (breakHold) {
    breakEl.textContent = tr(lang(), "break_hold");
    breakEl.classList.remove("hidden");
  } else {
    breakEl.classList.add("hidden");
  }

  if (newIdx === state.activeLineIdx) return;
  const prevActive = state.activeLineIdx;
  state.activeLineIdx = newIdx;

  // Reset karaoke spans on previous active line cleanly
  if (prevActive >= 0 && renderedLineEls.has(prevActive)) {
    const prevEl = renderedLineEls.get(prevActive);
    const pm = prevEl.querySelector(".line-main");
    if (pm && pm.dataset.karaokeRendered === "1") {
      pm.dataset.karaokeRendered = "0";
      pm.textContent = lyr.lines[prevActive]?.text || "";
    }
  }

  const vp = $("lyric-viewport");
  const targetIndices = new Set();
  const minI = Math.max(0, newIdx - 2);
  const maxI = Math.min(lyr.lines.length - 1, Math.max(2, newIdx + 2));
  for (let i = minI; i <= maxI; i++) {
    targetIndices.add(i);
  }

  // Ensure elements exist for all visible slots
  const newlyAdded = [];
  for (const idx of targetIndices) {
    if (!renderedLineEls.has(idx)) {
      const el = createLineElement(idx);
      vp.appendChild(el);
      renderedLineEls.set(idx, el);
      newlyAdded.push(el);
    }
  }

  // Force one layout flush for newly inserted elements so they glide smoothly from slot-enter!
  if (newlyAdded.length > 0) {
    void vp.offsetHeight;
  }

  // Assign target slot classes -> triggers 60fps CSS transform glide & scale!
  for (const [idx, el] of renderedLineEls.entries()) {
    el.classList.remove(
      "slot-out-top", "slot-prev2", "slot-prev", "slot-active", "slot-next", "slot-next2", "slot-enter"
    );
    const diff = idx - newIdx;
    if (diff < -2) {
      el.classList.add("slot-out-top");
      setTimeout(() => {
        if (renderedLineEls.get(idx) === el && Math.abs(idx - state.activeLineIdx) > 2) {
          el.remove();
          renderedLineEls.delete(idx);
        }
      }, 380);
    } else if (diff === -2) {
      el.classList.add("slot-prev2");
    } else if (diff === -1) {
      el.classList.add("slot-prev");
    } else if (diff === 0) {
      el.classList.add("slot-active");
    } else if (diff === 1) {
      el.classList.add("slot-next");
    } else if (diff === 2) {
      el.classList.add("slot-next2");
    } else {
      el.classList.add("slot-enter");
      setTimeout(() => {
        if (renderedLineEls.get(idx) === el && Math.abs(idx - state.activeLineIdx) > 2) {
          el.remove();
          renderedLineEls.delete(idx);
        }
      }, 380);
    }
  }
}

// ============================================================================
// Track Meta, Title Marquee & Playlist Pill
// ============================================================================

function updateTitleMarquee() {
  const titleEl = $("track-title");
  if (!titleEl) return;
  titleEl.classList.remove("scrolling");
  requestAnimationFrame(() => {
    const wrap = titleEl.parentElement;
    if (wrap && titleEl.scrollWidth > wrap.clientWidth + 6) {
      const dist = -(titleEl.scrollWidth - wrap.clientWidth + 24);
      titleEl.style.setProperty("--scroll-dist", `${dist}px`);
      titleEl.classList.add("scrolling");
    }
  });
}

function updateTrackHeader() {
  const titleEl = $("track-title");
  if (!state.track) {
    titleEl.textContent = "LyricOverlay";
    titleEl.classList.remove("scrolling");
    return;
  }
  titleEl.textContent = state.track.display_title || state.track.raw_title || "LyricOverlay";
  updateTitleMarquee();

  // Show dedicated album art only when not playing internal or mirrored MV video
  const thumbEl = $("video-thumb");
  if (!state.internalVideoActive && !state.mirrorVideoActive && state.track.thumbnail) {
    thumbEl.src = state.track.thumbnail;
    thumbEl.classList.remove("hidden");
  } else if (!state.mirrorVideoActive) {
    thumbEl.classList.add("hidden");
  }
}

function updatePlaylistPill() {
  const pill = $("playlist-pill");
  const pl = state.playlists.playlists.find((p) => p.id === state.playlists.active_playlist_id)
    || state.playlists.playlists[0];
  if (!pl) {
    pill.classList.add("hidden");
    return;
  }
  const idx = state.playlists.active_index || 0;
  $("playlist-pill-name").textContent = `${pl.title} (${Math.min(idx + 1, pl.tracks.length)}/${pl.tracks.length})`;
  pill.classList.remove("hidden");
}

function updateWrongButtonVisibility() {
  const btn = $("btn-wrong-lyrics");
  const dot = $("compact-warn-dot");
  const lyr = state.lyrics;
  if (!state.track) {
    btn.classList.add("hidden");
    if (dot) dot.classList.add("hidden");
    return;
  }
  const isUncertain = !lyr || lyr.uncertain;
  btn.classList.remove("hidden");
  btn.classList.toggle("warn", isUncertain);
  if (dot) dot.classList.toggle("hidden", !isUncertain);
}

// ============================================================================
// Internal HLS / MP4 Video Player
// ============================================================================

function stopVideoElement() {
  const video = $("video-player");
  if (state.hlsInstance) {
    state.hlsInstance.destroy();
    state.hlsInstance = null;
  }
  video.pause();
  video.removeAttribute("src");
  video.load();
  video.classList.remove("hidden");
  const emb = $("video-embed");
  if (emb) {
    emb.src = "about:blank";
    emb.classList.add("hidden");
  }
  state.mirrorVideoActive = false;
  state.mirrorEmbedActive = false;
  $("video-loading-label").classList.add("hidden");
}

function playResolvedVideo(resolved) {
  const video = $("video-player");
  stopVideoElement();
  state.internalVideoActive = true;
  state.mirrorVideoActive = false;
  video.muted = state.internalMuted;
  video.volume = Math.max(0, Math.min(1, (state.internalVolume ?? 100) / 100));
  $("video-thumb").classList.add("hidden");
  $("video-loading-label").classList.add("hidden");
  renderAudioAndBattery();

  // Switch into Video+Lyric mode automatically when launching a video/playlist track
  if (state.config && state.config.display_mode === 2) {
    state.config.display_mode = 1;
    applyVisualConfig();
    invoke("update_config", { newConfig: state.config }).catch(() => {});
  }

  if (resolved.is_hls && window.Hls && window.Hls.isSupported()) {
    const hls = new window.Hls({ enableWorker: true });
    hls.loadSource(resolved.stream_url);
    hls.attachMedia(video);
    hls.on(window.Hls.Events.MANIFEST_PARSED, () => {
      video.play().catch(() => {});
    });
    state.hlsInstance = hls;
  } else {
    video.src = resolved.stream_url;
    video.play().catch(() => {});
  }
}

/// Loads the real YouTube MV stream MUTED and tightly synchronized to external Chrome/Spotify playback!
function playMirrorVideo(mirror) {
  if (state.internalVideoActive || !mirror) return;
  const video = $("video-player");
  const emb = $("video-embed");
  const thumb = $("video-thumb");
  stopVideoElement();
  state.mirrorVideoTrackKey = state.track?.track_key || "";
  $("video-loading-label").classList.add("hidden");

  if (mirror.embed_fallback || !mirror.stream_url) {
    if (mirror.video_id && emb) {
      const startSec = Math.max(0, Math.floor(state.position || 0));
      state.mirrorEmbedActive = true;
      state.mirrorVideoActive = true;
      state.mirrorEmbedLastPos = startSec;
      video.classList.add("hidden");
      thumb.classList.add("hidden");
      emb.classList.remove("hidden");
      emb.src = `https://www.youtube-nocookie.com/embed/${mirror.video_id}?autoplay=1&mute=1&controls=0&modestbranding=1&rel=0&playsinline=1&enablejsapi=1&start=${startSec}`;
    } else if (mirror.thumbnail) {
      thumb.src = mirror.thumbnail;
      thumb.classList.remove("hidden");
    }
    return;
  }

  state.mirrorVideoActive = true;
  state.mirrorEmbedActive = false;
  video.muted = true;
  video.volume = 0;

  if (mirror.thumbnail) {
    thumb.src = mirror.thumbnail;
    thumb.classList.remove("hidden");
  }

  const fallbackToEmbed = () => {
    if (mirror.video_id && !state.internalVideoActive && !state.mirrorEmbedActive) {
      playMirrorVideo({ ...mirror, stream_url: "", embed_fallback: true });
    }
  };

  const seekAndSyncStart = () => {
    thumb.classList.add("hidden");
    if (Number.isFinite(state.position) && state.position > 0.5) {
      try {
        video.currentTime = state.position;
      } catch {}
    }
    if (state.isPlaying) {
      video.play().catch(() => {});
    }
  };

  video.onplaying = () => thumb.classList.add("hidden");
  video.onerror = fallbackToEmbed;

  if (mirror.is_hls && window.Hls && window.Hls.isSupported()) {
    const hls = new window.Hls({ enableWorker: true });
    hls.on(window.Hls.Events.ERROR, (_ev, data) => {
      if (data?.fatal) fallbackToEmbed();
    });
    hls.loadSource(mirror.stream_url);
    hls.attachMedia(video);
    hls.on(window.Hls.Events.MANIFEST_PARSED, seekAndSyncStart);
    state.hlsInstance = hls;
  } else {
    video.src = mirror.stream_url;
    video.onloadedmetadata = seekAndSyncStart;
    if (state.isPlaying) {
      video.play().catch(() => {});
    }
  }
}

function initVideoEvents() {
  const video = $("video-player");
  const pushState = () => {
    if (!state.internalVideoActive) return;
    invoke("report_internal_player", {
      active: true,
      playing: !video.paused && !video.ended,
      position: video.currentTime || 0,
      duration: Number.isFinite(video.duration) ? video.duration : 0,
    }).catch(() => {});
  };
  video.addEventListener("timeupdate", pushState);
  video.addEventListener("play", pushState);
  video.addEventListener("pause", pushState);
  video.addEventListener("seeked", pushState);
  video.addEventListener("ended", () => {
    playNextPlaylistTrack();
  });
}

async function playNextPlaylistTrack(delta = 1) {
  const pl = state.playlists.playlists.find((p) => p.id === state.playlists.active_playlist_id);
  if (!pl || !pl.tracks.length) {
    invoke("media_control", { action: delta > 0 ? "next" : "prev", value: null });
    return;
  }
  const nextIdx = (state.playlists.active_index + delta + pl.tracks.length) % pl.tracks.length;
  try {
    showToast(`${pl.tracks[nextIdx].title}`);
    const resolved = await invoke("playlist_select_track", { playlistId: pl.id, trackIndex: nextIdx });
    state.playlists.active_index = nextIdx;
    updatePlaylistPill();
    playResolvedVideo(resolved);
  } catch (e) {
    showToast(String(e));
  }
}

// ============================================================================
// Audio & Bluetooth Battery Chip + Popup
// ============================================================================

function renderAudioAndBattery() {
  const a = state.audio;
  const titleEl = $("music-vol-title");
  const slider = $("vol-slider");

  if (state.internalVideoActive) {
    const v = Math.round(Math.max(0, Math.min(100, state.internalVolume ?? 100)));
    $("chip-vol").textContent = state.internalMuted ? "MUTE" : `${v}%`;
    slider.value = String(v);
    slider.disabled = false;
    $("vol-slider-val").textContent = state.internalMuted ? "MUTE" : `${v}%`;
    if (titleEl) titleEl.textContent = `${tr(lang(), "music_volume_label")} (Video)`;
  } else if (a) {
    if (a.music_session_found) {
      const mv = Math.round(Math.max(0, Math.min(100, a.music_volume_percent ?? 100)));
      $("chip-vol").textContent = a.music_muted ? "MUTE" : `${mv}%`;
      slider.value = String(mv);
      slider.disabled = false;
      $("vol-slider-val").textContent = a.music_muted ? "MUTE" : `${mv}%`;
      if (titleEl) {
        titleEl.textContent = a.music_app_name
          ? `${tr(lang(), "music_volume_label")} (${a.music_app_name})`
          : tr(lang(), "music_volume_label");
      }
    } else {
      $("chip-vol").textContent = "--";
      slider.value = "100";
      slider.disabled = true;
      $("vol-slider-val").textContent = "--";
      if (titleEl) {
        titleEl.textContent = `${tr(lang(), "music_volume_label")} (${tr(lang(), "no_music_source")})`;
      }
    }
  }
  if (!a) return;

  const btTag = $("chip-bt");
  if (state.batteries && state.batteries.length > 0) {
    const primary = state.batteries[0];
    btTag.textContent = `BT ${primary.percent}%`;
    btTag.classList.remove("hidden");
  } else {
    btTag.classList.add("hidden");
  }

  // Devices list in popup
  const list = $("device-list");
  list.innerHTML = "";
  (a.devices || []).forEach((dev) => {
    const row = document.createElement("button");
    row.className = `device-row ${dev.is_default ? "selected" : ""}`;
    row.textContent = dev.name;
    row.onclick = async () => {
      try {
        await invoke("set_default_audio_device", { deviceId: dev.id });
        const [newAudio, newBat] = await invoke("get_audio_and_battery");
        state.audio = newAudio;
        state.batteries = newBat;
        renderAudioAndBattery();
      } catch (e) {
        showToast(String(e));
      }
    };
    list.appendChild(row);
  });

  // Bluetooth battery list in popup
  const btSec = $("bt-section");
  const btList = $("bt-list");
  if (state.batteries && state.batteries.length > 0) {
    btSec.classList.remove("hidden");
    btList.innerHTML = "";
    state.batteries.forEach((b) => {
      const r = document.createElement("div");
      r.className = "device-row";
      r.innerHTML = `<span>${b.name}</span><span class="bt-tag">${b.percent}%</span>`;
      btList.appendChild(r);
    });
  } else {
    btSec.classList.add("hidden");
  }
}

// ============================================================================
// Modals: Settings, Search, Playlist, Wrong Lyrics
// ============================================================================

function openModal(id) {
  closeAllPopovers();
  $(id).classList.remove("hidden");
  if (id === "modal-settings") populateSettingsForm();
  if (id === "modal-playlist") renderPlaylistModal();
  if (id === "modal-wrong") renderWrongLyricsModal();
}

function closeModal(id) {
  $(id).classList.add("hidden");
}

function closeAllPopovers() {
  $("overflow-menu").classList.add("hidden");
  $("audio-popup").classList.add("hidden");
  $("app-shell").classList.remove("menu-open");
}

function formatTempoValue(t) {
  const n = Math.round(Math.max(0.5, Math.min(2.0, Number(t) || 1.0)) * 1000) / 1000;
  const s = n.toFixed(3).replace(/0+$/, "");
  const fracLen = (s.split(".")[1] || "").length;
  return fracLen <= 2 ? n.toFixed(2) : s;
}

function parseTempoInput(raw, clamp = true) {
  let s = String(raw ?? "").trim().replace(/,/g, ".").replace(/x$/i, "");
  if (!s) return null;
  if (s.startsWith(".")) s = `0${s}`;
  const v = Number(s);
  if (!Number.isFinite(v)) return null;
  const val = clamp ? Math.max(0.5, Math.min(2.0, v)) : v;
  return Math.round(val * 1000) / 1000;
}

function populateSettingsForm() {
  const c = state.config;
  if (!c) return;
  $("cfg-preset").value = c.ui_preset || "minimal";
  $("cfg-line-mode").value = String(c.line_mode ?? 2);
  $("cfg-align").value = String(c.align_mode ?? 0);
  $("cfg-font-size").value = String(c.font_size || 21);
  $("cfg-font-size-val").textContent = `${c.font_size || 21}px`;
  const op = Math.round((c.bg_opacity ?? 0.84) * 100);
  $("cfg-bg-opacity").value = String(op);
  $("cfg-bg-opacity-val").textContent = `${op}%`;
  $("cfg-acrylic").checked = !!c.acrylic_enabled;
  $("cfg-always-top").checked = !!c.always_show_controls;
  $("cfg-ghost-lock").checked = !!c.ghost_mode_on_lock;
  $("cfg-auto-fs").checked = !!c.auto_hide_fullscreen;
  $("cfg-startup").checked = !!c.start_with_windows;

  $("cfg-lookahead").value = String(c.lyric_lookahead_ms ?? 120);
  $("cfg-global-offset").value = String(Math.round((c.sync_offset || 0) * 1000));
  const curDevId = state.audio?.default_device_id || "default";
  const curDevOff = c.device_offsets_ms?.[curDevId]?.offset_ms ?? 0;
  $("cfg-device-offset").value = String(curDevOff);
  $("lbl-dev-offset").textContent = `${tr(lang(), "device_offset_label")} (${state.audio?.default_device_name || "Default"})`;
  $("cfg-auto-remix").checked = !!c.auto_remix_sync;
  const curTrackKey = state.track?.track_key || "";
  const curTempo =
    (curTrackKey && Number.isFinite(c.track_tempos?.[curTrackKey]) ? c.track_tempos[curTrackKey] : null) ??
    (Number.isFinite(state.tempoScale) && state.tempoScale > 0 ? state.tempoScale : 1.0);
  const clampedTempo = Math.round(Math.max(0.5, Math.min(2.0, curTempo)) * 1000) / 1000;
  $("cfg-manual-tempo").value = String(clampedTempo);
  $("cfg-manual-tempo-num").value = formatTempoValue(clampedTempo);
  $("cfg-beat-sync").checked = !!c.enable_audio_beat_sync;
  $("cfg-fp").checked = !!c.enable_audio_fingerprint;
  $("cfg-whisper").checked = !!c.enable_whisper_align;
  $("cfg-hotkeys").checked = !!c.enable_global_hotkeys;

  // Populate 8 languages
  const fillLangSel = (selId, curVal) => {
    const sel = $(selId);
    sel.innerHTML = "";
    Object.entries(LANG_NAMES).forEach(([code, label]) => {
      const opt = document.createElement("option");
      opt.value = code;
      opt.textContent = label;
      if (code === curVal) opt.selected = true;
      sel.appendChild(opt);
    });
  };
  fillLangSel("cfg-app-lang", c.app_lang || "vi");
  fillLangSel("cfg-target-lang", c.translate_lang || "vi");

  $("cfg-en-trans").checked = !!c.enable_translation;
  $("cfg-en-rom").checked = !!c.enable_romanization;
  $("cfg-en-llm").checked = !!c.enable_llm_translation;
  $("cfg-proxy-url").value = c.proxy_url || "";
  $("cfg-groq-key").value = c.groq_api_key || "";
  $("cfg-acoustid-key").value = c.acoustid_api_key || "";
  $("cfg-whisper-path").value = c.whisper_model_path || "ggml-base.bin";

  renderEngineCapabilities();
}

function renderEngineCapabilities() {
  const cap = state.capabilities;
  if (!cap) return;
  $("about-version-label").textContent = cap.app_version;
  const grid = $("engine-status-grid");
  const rows = [
    ["Shared Cloud Proxy", cap.proxy_configured],
    ["Groq LLM API", cap.groq_configured],
    ["AcoustID API", cap.acoustid_configured],
    ["Whisper Model (.bin)", cap.whisper_model_ready],
    ["whisper-cli.exe", cap.whisper_cli_ready],
    ["yt-dlp.exe", cap.ytdlp_ready],
  ];
  grid.innerHTML = rows
    .map(
      ([name, ok]) =>
        `<div class="status-pill"><span>${name}</span><span class="${ok ? "ok" : "off"}">${ok ? "READY" : "OFF"}</span></div>`
    )
    .join("");
}

async function saveSettingsFromForm() {
  const c = { ...state.config };
  c.ui_preset = $("cfg-preset").value;
  c.line_mode = Number($("cfg-line-mode").value);
  c.align_mode = Number($("cfg-align").value);
  c.font_size = Number($("cfg-font-size").value);
  c.bg_opacity = Number($("cfg-bg-opacity").value) / 100;
  c.acrylic_enabled = $("cfg-acrylic").checked;
  c.always_show_controls = $("cfg-always-top").checked;
  c.ghost_mode_on_lock = $("cfg-ghost-lock").checked;
  c.auto_hide_fullscreen = $("cfg-auto-fs").checked;
  c.start_with_windows = $("cfg-startup").checked;

  c.lyric_lookahead_ms = Number($("cfg-lookahead").value) || 0;
  c.sync_offset = (Number($("cfg-global-offset").value) || 0) / 1000;
  const curDevId = state.audio?.default_device_id || "default";
  const curDevName = state.audio?.default_device_name || "Default";
  c.device_offsets_ms = {
    ...(c.device_offsets_ms || {}),
    [curDevId]: { name: curDevName, offset_ms: Number($("cfg-device-offset").value) || 0 },
  };
  c.auto_remix_sync = $("cfg-auto-remix").checked;
  c.enable_audio_beat_sync = $("cfg-beat-sync").checked;
  c.enable_audio_fingerprint = $("cfg-fp").checked;
  c.enable_whisper_align = $("cfg-whisper").checked;
  c.enable_global_hotkeys = $("cfg-hotkeys").checked;

  c.app_lang = $("cfg-app-lang").value;
  c.enable_translation = $("cfg-en-trans").checked;
  c.enable_romanization = $("cfg-en-rom").checked;
  c.enable_llm_translation = $("cfg-en-llm").checked;
  c.translate_lang = $("cfg-target-lang").value;
  c.proxy_url = $("cfg-proxy-url").value.trim();
  c.groq_api_key = $("cfg-groq-key").value.trim();
  c.acoustid_api_key = $("cfg-acoustid-key").value.trim();
  c.whisper_model_path = $("cfg-whisper-path").value.trim();

  try {
    const manualParsed = parseTempoInput($("cfg-manual-tempo-num")?.value);
    if (manualParsed !== null) {
      const applied = await invoke("set_manual_tempo", { tempo: manualParsed }).catch(() => manualParsed);
      state.tempoScale = applied;
      if (state.track?.track_key) {
        c.track_tempos = { ...(c.track_tempos || {}) };
        if (Math.abs(applied - 1.0) < 0.0005) {
          delete c.track_tempos[state.track.track_key];
        } else {
          c.track_tempos[state.track.track_key] = applied;
        }
      }
    }
    state.capabilities = await invoke("update_config", { newConfig: c });
    state.config = c;
    applyI18n();
    applyVisualConfig();
    renderEngineCapabilities();
    showToast(tr(lang(), "saved_toast"));
    closeModal("modal-settings");
  } catch (e) {
    showToast(String(e));
  }
}

function renderPlaylistModal() {
  const sel = $("pl-select");
  const list = $("pl-tracks-list");
  sel.innerHTML = "";
  const pls = state.playlists.playlists || [];

  if (pls.length === 0) {
    $("pl-import-row").classList.remove("hidden");
    list.innerHTML = `<div class="list-card-sub">${tr(lang(), "no_playlists")}</div>`;
    return;
  }

  let activeId = state.playlists.active_playlist_id;
  if (!pls.some((p) => p.id === activeId)) {
    activeId = pls[0].id;
    state.playlists.active_playlist_id = activeId;
  }

  pls.forEach((p) => {
    const opt = document.createElement("option");
    opt.value = p.id;
    opt.textContent = `${p.title} (${p.tracks.length})`;
    if (p.id === activeId) opt.selected = true;
    sel.appendChild(opt);
  });

  const activePl = pls.find((p) => p.id === activeId);
  list.innerHTML = "";
  (activePl?.tracks || []).forEach((trk, idx) => {
    const card = document.createElement("div");
    card.className = `list-card ${idx === state.playlists.active_index ? "active" : ""}`;
    card.innerHTML = `
      <div class="list-card-info">
        <div class="list-card-title">${idx + 1}. ${trk.title}</div>
        <div class="list-card-sub">${trk.artist || ""} ${trk.duration ? "• " + fmtTime(trk.duration) : ""}</div>
      </div>
      <button class="btn accent">${tr(lang(), "play_btn")}</button>
    `;
    card.querySelector("button").onclick = async () => {
      try {
        closeModal("modal-playlist");
        showToast(trk.title);
        const resolved = await invoke("playlist_select_track", { playlistId: activePl.id, trackIndex: idx });
        state.playlists.active_playlist_id = activePl.id;
        state.playlists.active_index = idx;
        updatePlaylistPill();
        playResolvedVideo(resolved);
      } catch (e) {
        showToast(String(e));
      }
    };
    list.appendChild(card);
  });
}

function findLineIdxForTime(lines, sec) {
  if (!Array.isArray(lines) || lines.length === 0) return -1;
  let lo = 0;
  let hi = lines.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if ((lines[mid]?.time ?? 0) <= sec) lo = mid + 1;
    else hi = mid;
  }
  return lo === 0 ? -1 : lo - 1;
}

async function renderWrongLyricsModal() {
  const box = $("wrong-candidates-list");
  const renderList = (cands) => {
    box.innerHTML = "";
    if (!cands || cands.length === 0) {
      box.innerHTML = `<div class="list-card-sub">${tr(lang(), "no_lyrics")}</div>`;
      return;
    }
    cands.forEach((c, idx) => {
      const diffStr = c.dur_diff != null ? `Δ${c.dur_diff.toFixed(1)}s` : "";
      const pct = `${Math.round((c.confidence || 0) * 100)}%`;
      const card = document.createElement("div");
      card.className = "list-card";
      card.innerHTML = `
        <div class="list-card-info">
          <div class="list-card-title">${c.title} — ${c.artist || "Unknown"}</div>
          <div class="list-card-sub">${c.source} • ${pct} ${diffStr}</div>
          <div class="list-card-preview">${(c.preview || "").replace(/</g, "&lt;")}</div>
        </div>
        <button class="btn accent">${tr(lang(), "pin_apply_btn")}</button>
      `;
      card.querySelector("button").onclick = async () => {
        try {
          await invoke("select_lyric_candidate", { candidateIndex: idx });
          closeModal("modal-wrong");
          showToast("Pinned");
        } catch (e) {
          showToast(String(e));
        }
      };
      box.appendChild(card);
    });
  };

  let cands = state.lyrics?.candidates || [];
  if (state.track && cands.length <= 1) {
    box.innerHTML = `<div class="list-card-sub">...</div>`;
    try {
      const fresh = await invoke("refresh_lyric_candidates");
      if (Array.isArray(fresh) && fresh.length > 0) {
        cands = fresh;
        if (state.lyrics) state.lyrics.candidates = fresh;
      }
    } catch {}
  }
  renderList(cands);
}

function updateProgressBars(prog) {
  const pct = Math.max(0, Math.min(100, Number(prog?.percent) || 0));
  const dlMb = prog?.downloaded_bytes ? (prog.downloaded_bytes / 1048576).toFixed(1) : null;
  const totMb = prog?.total_bytes ? (prog.total_bytes / 1048576).toFixed(1) : null;
  const sizeHint = dlMb && totMb ? ` (${dlMb} / ${totMb} MB)` : dlMb ? ` (${dlMb} MB)` : "";
  const stage = prog?.stage || "downloading";
  let label = `${tr(lang(), "upd_stage_dl")}${sizeHint}`;
  if (stage === "verifying") label = tr(lang(), "upd_stage_verify");
  else if (stage === "installing") label = tr(lang(), "upd_stage_install");
  else if (stage === "done") label = tr(lang(), "upd_stage_done");

  for (const prefix of ["settings-update", "mandatory-update"]) {
    const wrap = $(`${prefix}-progress-wrap`);
    const fill = $(`${prefix}-fill`);
    const pctEl = $(`${prefix}-pct`);
    const stEl = $(`${prefix}-stage`);
    if (wrap && !wrap.classList.contains("hidden")) {
      if (fill) fill.style.width = `${pct.toFixed(1)}%`;
      if (pctEl) pctEl.textContent = `${Math.round(pct)}%`;
      if (stEl) stEl.textContent = label;
    }
  }
}

function showMandatoryUpdateModal(rel) {
  if (!rel) return;
  state.pendingRelease = rel;
  state.mandatoryUpdateActive = true;
  closeAllPopovers();
  stopVideoElement();
  // Hide all non-mandatory modals
  document.querySelectorAll(".modal-backdrop:not(#modal-mandatory-update)").forEach((m) =>
    m.classList.add("hidden")
  );
  $("mandatory-ver-badge").textContent = rel.tag_name || "New";
  $("mandatory-update-notes").textContent = rel.notes || "";
  $("mandatory-update-status").textContent = "";
  $("mandatory-update-progress-wrap")?.classList.add("hidden");
  if ($("mandatory-update-fill")) $("mandatory-update-fill").style.width = "0%";
  $("modal-mandatory-update").classList.remove("hidden");
}

// ============================================================================
// Wire UI Interactions
// ============================================================================

function bindEvents() {
  // Segmented Mode Buttons (main top bar AND compact hamburger menu!)
  document.querySelectorAll("#mode-segmented .seg-btn, #menu-mode-segmented .seg-btn").forEach((btn) => {
    btn.onclick = async () => {
      const m = Number(btn.dataset.mode);
      state.config.display_mode = m;
      applyVisualConfig();
      if (btn.closest("#menu-mode-segmented")) {
        closeAllPopovers();
      }
      await invoke("update_config", { newConfig: state.config }).catch(() => {});
      if (m === 1 && !state.internalVideoActive && state.track) {
        if (!state.mirrorVideoActive || state.mirrorVideoTrackKey !== state.track.track_key) {
          $("video-loading-label").classList.remove("hidden");
          invoke("ensure_mirror_video").catch(() => {});
        }
      }
    };
  });

  // Font Zoom - / + (main top bar, compact hamburger menu, and pill mini controls)
  const zoomFont = async (delta) => {
    state.config.font_size = Math.max(13, Math.min(40, (state.config.font_size || 21) + delta));
    applyVisualConfig();
    await invoke("update_config", { newConfig: state.config }).catch(() => {});
  };
  $("btn-zoom-out").onclick = () => zoomFont(-2);
  $("btn-zoom-in").onclick = () => zoomFont(2);
  $("m-zoom-out").onclick = () => zoomFont(-2);
  $("m-zoom-in").onclick = () => zoomFont(2);
  $("pill-zoom-out").onclick = () => zoomFont(-2);
  $("pill-zoom-in").onclick = () => zoomFont(2);

  // Settings, Lock/Ghost, Overflow & Compact Hamburger Menu, Window Controls
  $("btn-settings").onclick = () => openModal("modal-settings");
  $("m-open-settings").onclick = () => openModal("modal-settings");
  $("remix-badge").style.cursor = "pointer";
  $("remix-badge").onclick = () => {
    openModal("modal-settings");
    const syncTab = document.querySelector('#settings-tabs .tab-btn[data-tab="st-sync"]');
    syncTab?.click();
  };
  $("btn-wrong-lyrics").onclick = () => openModal("modal-wrong");
  $("playlist-pill").onclick = () => openModal("modal-playlist");

  const toggleGhost = () => {
    const next = !state.ghostMode;
    invoke("set_ghost_mode", { enabled: next });
  };
  $("btn-lock").onclick = toggleGhost;
  $("m-toggle-lock").onclick = () => {
    closeAllPopovers();
    toggleGhost();
  };

  const toggleOverflow = (ev, alignLeft = false) => {
    ev.stopPropagation();
    $("audio-popup").classList.add("hidden");
    const m = $("overflow-menu");
    m.classList.toggle("anchor-left", alignLeft);
    const hidden = m.classList.toggle("hidden");
    $("app-shell").classList.toggle("menu-open", !hidden);
  };
  $("btn-more").onclick = (ev) => toggleOverflow(ev, false);
  $("pill-more").onclick = (ev) => toggleOverflow(ev, false);
  $("btn-compact-menu").onclick = (ev) => toggleOverflow(ev, true);
  // Auto-scale typography smoothly whenever #lyric-stage changes size (resize, maximize, Video pane toggle)
  let typoRaf = 0;
  const scheduleTypoUpdate = () => {
    if (typoRaf) return;
    typoRaf = requestAnimationFrame(() => {
      typoRaf = 0;
      updateResponsiveTypography();
    });
  };
  if (typeof ResizeObserver !== "undefined" && $("lyric-stage")) {
    const ro = new ResizeObserver(scheduleTypoUpdate);
    ro.observe($("lyric-stage"));
  }
  let marqueeTimer = null;
  window.addEventListener("resize", () => {
    if (window.innerWidth > 550) {
      $("overflow-menu")?.classList.remove("anchor-left");
    }
    scheduleTypoUpdate();
    clearTimeout(marqueeTimer);
    marqueeTimer = setTimeout(updateTitleMarquee, 160);
  });

  $("btn-win-min").onclick = () => invoke("window_minimize");
  $("pill-min").onclick = () => invoke("window_minimize");
  $("btn-win-max").onclick = async () => {
    const isMax = await invoke("window_toggle_maximize").catch(() => null);
    if (typeof isMax === "boolean") applyMaximizedUI(isMax);
  };
  $("pill-restore").onclick = () => invoke("set_dock_mode", { mode: "off" });
  $("btn-win-close").onclick = () => invoke("window_close_app");
  $("pill-close").onclick = () => invoke("window_close_app");

  // Double-click in Pill mode expands back to normal window
  $("lyric-stage").addEventListener("dblclick", () => {
    if (state.config?.dock_mode !== "off") {
      invoke("set_dock_mode", { mode: "off" });
    }
  });

  // Overflow Menu Items
  $("m-toggle-trans").onclick = async () => {
    state.config.enable_translation = !state.config.enable_translation;
    applyVisualConfig();
    closeAllPopovers();
    await invoke("update_config", { newConfig: state.config }).catch(() => {});
  };
  $("m-toggle-rom").onclick = async () => {
    state.config.enable_romanization = !state.config.enable_romanization;
    applyVisualConfig();
    closeAllPopovers();
    await invoke("update_config", { newConfig: state.config }).catch(() => {});
  };
  $("m-wrong-lyrics").onclick = () => openModal("modal-wrong");
  $("m-listen-audio").onclick = async () => {
    closeAllPopovers();
    showToast(tr(lang(), "listening_audio"), 3500);
    await invoke("reidentify_from_audio").catch(() => {});
  };
  $("m-open-search").onclick = () => openModal("modal-search");
  $("m-open-playlist").onclick = () => openModal("modal-playlist");
  $("m-debug-hud").onclick = () => {
    closeAllPopovers();
    toggleDebugHud();
  };
  $("m-hide-tray").onclick = () => {
    closeAllPopovers();
    invoke("window_hide_to_tray");
  };

  document.querySelectorAll("#overflow-menu [data-preset]").forEach((btn) => {
    btn.onclick = async () => {
      closeAllPopovers();
      state.config = await invoke("apply_preset", { preset: btn.dataset.preset });
      applyVisualConfig();
    };
  });
  document.querySelectorAll("#overflow-menu [data-dock]").forEach((btn) => {
    btn.onclick = async () => {
      closeAllPopovers();
      state.config = await invoke("set_dock_mode", { mode: btn.dataset.dock });
      applyVisualConfig();
    };
  });

  // Bottom Playback Controls (ALWAYS visible except Pill)
  $("btn-play-pause").onclick = () => {
    if (state.internalVideoActive) {
      const v = $("video-player");
      if (v.paused) v.play().catch(() => {});
      else v.pause();
    } else {
      invoke("media_control", { action: "play_pause", value: null });
    }
  };
  $("btn-prev").onclick = () => {
    if (state.internalVideoActive) playNextPlaylistTrack(-1);
    else invoke("media_control", { action: "prev", value: null });
  };
  $("btn-next").onclick = () => {
    if (state.internalVideoActive) playNextPlaylistTrack(1);
    else invoke("media_control", { action: "next", value: null });
  };

  // Interactive 2px Seek Bar
  $("seek-bar").onclick = (ev) => {
    if (!state.duration || state.duration <= 0) return;
    const rect = $("seek-bar").getBoundingClientRect();
    const frac = Math.max(0, Math.min(1, (ev.clientX - rect.left) / rect.width));
    const targetSec = frac * state.duration;
    if (state.internalVideoActive) {
      $("video-player").currentTime = targetSec;
    } else {
      invoke("media_control", { action: "seek_abs", value: targetSec });
    }
  };

  // Audio Chip & Popup
  $("btn-audio-chip").onclick = async (ev) => {
    ev.stopPropagation();
    $("overflow-menu").classList.add("hidden");
    const pop = $("audio-popup");
    const hidden = pop.classList.toggle("hidden");
    $("app-shell").classList.toggle("menu-open", !hidden);
    if (!hidden) {
      const [a, b] = await invoke("get_audio_and_battery");
      state.audio = a;
      state.batteries = b;
      renderAudioAndBattery();
    }
  };
  // Music-Only Volume Slider & Mute (adjusts ONLY the music app or internal player — NEVER PC master volume!)
  const applyMusicVolume = (val) => {
    const pct = Math.max(0, Math.min(100, Math.round(Number(val) || 0)));
    $("vol-slider").value = String(pct);
    $("vol-slider-val").textContent = `${pct}%`;
    $("chip-vol").textContent = `${pct}%`;
    if (state.internalVideoActive) {
      state.internalVolume = pct;
      state.internalMuted = pct === 0;
      const v = $("video-player");
      if (v) {
        v.volume = pct / 100;
        v.muted = pct === 0;
      }
    } else {
      if (state.audio) {
        state.audio.music_volume_percent = pct;
        if (pct > 0) state.audio.music_muted = false;
      }
      invoke("set_music_volume", { percent: pct }).catch(() => {});
    }
  };

  $("vol-slider").oninput = (ev) => applyMusicVolume(ev.target.value);
  $("btn-audio-chip").addEventListener(
    "wheel",
    (ev) => {
      ev.preventDefault();
      if (!state.internalVideoActive && !state.audio?.music_session_found) return;
      const cur = state.internalVideoActive
        ? state.internalVolume ?? 100
        : state.audio?.music_volume_percent ?? 100;
      const delta = ev.deltaY < 0 ? 5 : -5;
      applyMusicVolume(cur + delta);
    },
    { passive: false }
  );
  $("btn-mute-toggle").onclick = async () => {
    if (state.internalVideoActive) {
      state.internalMuted = !state.internalMuted;
      const v = $("video-player");
      if (v) v.muted = state.internalMuted;
      renderAudioAndBattery();
      return;
    }
    const nextMute = !(state.audio?.music_muted);
    await invoke("set_music_mute", { muted: nextMute }).catch(() => {});
    const [a, b] = await invoke("get_audio_and_battery");
    state.audio = a;
    state.batteries = b;
    renderAudioAndBattery();
  };

  // Click outside closes popovers
  document.addEventListener("click", (ev) => {
    if (
      !ev.target.closest("#overflow-menu") &&
      !ev.target.closest("#btn-more") &&
      !ev.target.closest("#pill-more") &&
      !ev.target.closest("#btn-compact-menu")
    ) {
      $("overflow-menu").classList.add("hidden");
    }
    if (!ev.target.closest("#audio-popup") && !ev.target.closest("#btn-audio-chip")) {
      $("audio-popup").classList.add("hidden");
    }
    if ($("overflow-menu").classList.contains("hidden") && $("audio-popup").classList.contains("hidden")) {
      $("app-shell").classList.remove("menu-open");
    }
  });

  // Modal tabs & close buttons
  document.querySelectorAll(".modal-close").forEach((btn) => {
    btn.onclick = () => closeModal(btn.dataset.close);
  });
  document.querySelectorAll(".modal-tabs").forEach((bar) => {
    bar.querySelectorAll(".tab-btn").forEach((tabBtn) => {
      tabBtn.onclick = () => {
        const modal = bar.closest(".modal-card");
        bar.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
        tabBtn.classList.add("active");
        modal.querySelectorAll(".tab-pane").forEach((p) => {
          p.classList.toggle("hidden", p.id !== tabBtn.dataset.tab);
        });
      };
    });
  });

  // Settings form live range indicators + Save + High-Precision Decimal Manual Tempo
  $("cfg-font-size").oninput = (e) => ($("cfg-font-size-val").textContent = `${e.target.value}px`);
  $("cfg-bg-opacity").oninput = (e) => ($("cfg-bg-opacity-val").textContent = `${e.target.value}%`);

  const applyManualTempoUI = (tempo, syncInputBox = true) => {
    const clamped = Math.round(Math.max(0.5, Math.min(2.0, tempo)) * 1000) / 1000;
    state.tempoScale = clamped;
    $("cfg-manual-tempo").value = String(clamped);
    if (syncInputBox) {
      $("cfg-manual-tempo-num").value = formatTempoValue(clamped);
    }
    invoke("set_manual_tempo", { tempo: clamped }).catch(() => {});
  };

  $("cfg-manual-tempo").oninput = (e) => {
    const t = Number(e.target.value);
    if (Number.isFinite(t)) applyManualTempoUI(t, true);
  };
  $("cfg-manual-tempo-num").addEventListener("input", (e) => {
    const raw = String(e.target.value || "").trim();
    // Allow user to type intermediate decimal states like "0", ".", "0.", "0," without jumping
    if (!raw || raw.endsWith(".") || raw.endsWith(",")) return;
    const rawVal = parseTempoInput(raw, false);
    if (rawVal !== null && rawVal >= 0.5 && rawVal <= 2.0) {
      applyManualTempoUI(rawVal, false);
    }
  });
  $("cfg-manual-tempo-num").addEventListener("change", (e) => {
    const parsed = parseTempoInput(e.target.value);
    applyManualTempoUI(parsed !== null ? parsed : 1.0, true);
  });
  $("cfg-manual-tempo-num").addEventListener("keydown", (e) => {
    if (e.key === "ArrowUp" || e.key === "ArrowDown") {
      e.preventDefault();
      const step = e.altKey ? 0.005 : e.shiftKey ? 0.05 : 0.01;
      const cur = parseTempoInput(e.target.value) ?? state.tempoScale ?? 1.0;
      applyManualTempoUI(cur + (e.key === "ArrowUp" ? step : -step), true);
    } else if (e.key === "Enter") {
      const parsed = parseTempoInput(e.target.value);
      applyManualTempoUI(parsed !== null ? parsed : 1.0, true);
    }
  });
  $("btn-tempo-reset").onclick = () => applyManualTempoUI(1.0, true);

  $("btn-save-settings").onclick = saveSettingsFromForm;

  // Updater buttons
  $("btn-check-update").onclick = async () => {
    const out = await invoke("check_update_now");
    $("update-status-box").classList.remove("hidden");
    if (out.status === "available" && out.release) {
      state.pendingRelease = out.release;
      $("upd-title").textContent = `${tr(lang(), "update_available_title")}: ${out.release.tag_name}`;
      $("upd-notes").textContent = out.release.notes || "";
      $("update-actions").classList.remove("hidden");
    } else {
      $("upd-title").textContent = tr(lang(), "up_to_date");
      $("upd-notes").textContent = `${out.current_version} (${out.message})`;
      $("update-actions").classList.add("hidden");
    }
  };
  $("btn-update-now").onclick = async () => {
    if (!state.pendingRelease) return;
    const bNow = $("btn-update-now");
    const bExit = $("btn-update-exit");
    bNow.disabled = true;
    bExit.disabled = true;
    $("settings-update-progress-wrap").classList.remove("hidden");
    updateProgressBars({ percent: 2, stage: "downloading", downloaded_bytes: 0, total_bytes: 0 });
    try {
      await invoke("install_update", { release: state.pendingRelease, restartNow: true });
    } catch (e) {
      bNow.disabled = false;
      bExit.disabled = false;
      $("settings-update-progress-wrap").classList.add("hidden");
      showToast(String(e), 4000);
    }
  };
  $("btn-update-exit").onclick = async () => {
    if (!state.pendingRelease) return;
    const bNow = $("btn-update-now");
    const bExit = $("btn-update-exit");
    bNow.disabled = true;
    bExit.disabled = true;
    $("settings-update-progress-wrap").classList.remove("hidden");
    updateProgressBars({ percent: 2, stage: "downloading", downloaded_bytes: 0, total_bytes: 0 });
    try {
      await invoke("install_update", { release: state.pendingRelease, restartNow: false });
      updateProgressBars({ percent: 100, stage: "done" });
      showToast("Update ready on exit");
      bNow.disabled = false;
      bExit.disabled = false;
    } catch (e) {
      bNow.disabled = false;
      bExit.disabled = false;
      $("settings-update-progress-wrap").classList.add("hidden");
      showToast(String(e), 4000);
    }
  };

  // Search / Video / Paste Modal actions
  $("btn-do-search-lyrics").onclick = async () => {
    const q = $("search-lyrics-input").value.trim();
    if (!q) return;
    const box = $("search-lyrics-results");
    box.innerHTML = `<div class="list-card-sub">...</div>`;
    const list = await invoke("search_lyrics_online", { query: q });
    box.innerHTML = "";
    list.forEach((c) => {
      const card = document.createElement("div");
      card.className = "list-card";
      card.innerHTML = `
        <div class="list-card-info">
          <div class="list-card-title">${c.title} — ${c.artist || ""}</div>
          <div class="list-card-sub">${c.source} • ${c.synced ? "Synced LRC" : "Plain"}</div>
          <div class="list-card-preview">${(c.preview || "").replace(/</g, "&lt;")}</div>
        </div>
        <button class="btn accent">${tr(lang(), "pin_apply_btn")}</button>
      `;
      card.querySelector("button").onclick = async () => {
        await invoke("apply_candidate_direct", { candidate: c });
        closeModal("modal-search");
      };
      box.appendChild(card);
    });
  };

  $("btn-do-play-video").onclick = async () => {
    const q = $("search-video-input").value.trim();
    if (!q) return;
    $("video-resolve-status").textContent = "Resolving via yt-dlp...";
    try {
      const resolved = await invoke("resolve_video_query", { queryOrUrl: q });
      $("video-resolve-status").textContent = "";
      closeModal("modal-search");
      playResolvedVideo(resolved);
    } catch (e) {
      $("video-resolve-status").textContent = String(e);
    }
  };

  $("btn-apply-paste").onclick = async () => {
    const raw = $("paste-lrc-text").value.trim();
    const title = $("paste-title").value.trim();
    if (!raw) return;
    try {
      await invoke("apply_manual_lyrics", { title, artist: "", rawLrc: raw });
      closeModal("modal-search");
    } catch (e) {
      showToast(String(e));
    }
  };

  // Playlist Modal actions (auto-hides import input once playlist is imported!)
  $("btn-toggle-pl-import").onclick = () => {
    $("pl-import-row").classList.toggle("hidden");
  };
  $("btn-do-pl-import").onclick = async () => {
    const url = $("pl-url-input").value.trim();
    if (!url) return;
    showToast("Importing playlist...");
    try {
      state.playlists = await invoke("playlist_import", { url });
      $("pl-url-input").value = "";
      $("pl-import-row").classList.add("hidden"); // Auto-hide after import per user request!
      updatePlaylistPill();
      renderPlaylistModal();
      showToast("Playlist imported");
    } catch (e) {
      showToast(String(e), 3500);
    }
  };
  $("pl-select").onchange = (e) => {
    state.playlists.active_playlist_id = e.target.value;
    renderPlaylistModal();
    updatePlaylistPill();
  };
  $("btn-pl-delete").onclick = async () => {
    const id = $("pl-select").value;
    if (!id) return;
    state.playlists = await invoke("playlist_delete", { playlistId: id });
    renderPlaylistModal();
    updatePlaylistPill();
  };

  $("btn-wrong-refetch").onclick = async () => {
    closeModal("modal-wrong");
    showToast("...", 2500);
    try {
      await invoke("unpin_and_refetch_lyrics");
    } catch (e) {
      showToast(String(e));
    }
  };

  $("btn-wrong-listen").onclick = async () => {
    closeModal("modal-wrong");
    showToast(tr(lang(), "listening_audio"), 3500);
    await invoke("reidentify_from_audio").catch(() => {});
  };

  // Mandatory Forced Update Modal Buttons
  $("btn-force-exit").onclick = () => invoke("window_close_app");
  $("btn-force-update-now").onclick = async () => {
    if (!state.pendingRelease) return;
    const btn = $("btn-force-update-now");
    const exitBtn = $("btn-force-exit");
    btn.disabled = true;
    if (exitBtn) exitBtn.disabled = true;
    $("mandatory-update-status").textContent = "";
    $("mandatory-update-progress-wrap").classList.remove("hidden");
    updateProgressBars({ percent: 2, stage: "downloading", downloaded_bytes: 0, total_bytes: 0 });
    try {
      await invoke("install_update", { release: state.pendingRelease, restartNow: true });
    } catch (e) {
      btn.disabled = false;
      if (exitBtn) exitBtn.disabled = false;
      $("mandatory-update-progress-wrap").classList.add("hidden");
      $("mandatory-update-status").textContent = String(e);
    }
  };

  // Keyboard shortcuts local to overlay window (F11 Maximize/Restore, Ctrl+Shift+D Debug HUD, Esc closes modals)
  window.addEventListener("keydown", async (ev) => {
    if (state.mandatoryUpdateActive) return;
    if (ev.key === "F11") {
      ev.preventDefault();
      const isMax = await invoke("window_toggle_maximize").catch(() => null);
      if (typeof isMax === "boolean") applyMaximizedUI(isMax);
    } else if (ev.ctrlKey && ev.shiftKey && ev.code === "KeyD") {
      ev.preventDefault();
      toggleDebugHud();
    } else if (ev.key === "Escape") {
      closeAllPopovers();
      document.querySelectorAll(".modal-backdrop:not(#modal-mandatory-update)").forEach((m) =>
        m.classList.add("hidden")
      );
    }
  });

  // Persist window geometry quietly after drag/resize finishes
  let geomTimer = null;
  const saveGeomDebounced = () => {
    clearTimeout(geomTimer);
    geomTimer = setTimeout(() => invoke("window_save_geometry").catch(() => {}), 500);
  };
  window.addEventListener("resize", saveGeomDebounced);
  window.addEventListener("mouseup", saveGeomDebounced);
}

function toggleDebugHud() {
  state.debugHud = !state.debugHud;
  $("debug-hud").classList.toggle("hidden", !state.debugHud);
  invoke("set_debug_hud", { enabled: state.debugHud }).catch(() => {});
}

// ============================================================================
// Tauri Event Subscriptions
// ============================================================================

async function subscribeBackendEvents() {
  await listen("sync-tick", ({ payload: t }) => {
    if (state.mandatoryUpdateActive) return;
    state.position = t.position;
    state.lrcTime = t.lrc_time;
    state.lastTickPerfMs = performance.now();
    state.duration = t.duration;
    state.isPlaying = t.is_playing;
    state.playbackRate = t.playback_rate || 1.0;
    state.tempoScale = t.tempo_scale || 1.0;
    state.lineStartSec = t.line_start_sec || 0;
    state.lineSpanSec = t.line_span_sec || 3.0;
    state.lineProgress = t.line_progress;
    state.wordIdx = t.word_idx;
    state.breakHold = t.break_hold;

    // Play/Pause icon
    $("icon-play").classList.toggle("hidden", t.is_playing);
    $("icon-pause").classList.toggle("hidden", !t.is_playing);

    // Time & 2px Seek Bar
    $("time-display").textContent = `${fmtTime(t.position)} / ${fmtTime(t.duration)}`;
    const pct = t.duration > 0 ? Math.min(100, Math.max(0, (t.position / t.duration) * 100)) : 0;
    $("seek-fill").style.width = `${pct.toFixed(2)}%`;

    // Remix / Break badge
    const rb = $("remix-badge");
    if (t.mode_badge) {
      rb.textContent = t.mode_badge;
      rb.classList.remove("hidden");
    } else {
      rb.classList.add("hidden");
    }

    // Adaptive lyric transition glide speed tailored automatically to the current song's pacing!
    if (Number.isFinite(t.line_span_sec) && t.line_span_sec > 0) {
      const glideMs = Math.round(Math.max(170, Math.min(430, t.line_span_sec * 115)));
      $("lyric-viewport").style.setProperty("--glide-ms", `${glideMs}ms`);
    }

    // Tightly keep muted mirror YouTube MV in sync with external Chrome/Spotify playback!
    if (state.mirrorVideoActive && !state.internalVideoActive) {
      if (state.mirrorEmbedActive) {
        const emb = $("video-embed");
        const nowMs = Date.now();
        if (emb?.contentWindow && nowMs - state.mirrorEmbedLastSync > 1800) {
          const dtSec = (nowMs - state.mirrorEmbedLastSync) / 1000;
          const expectedPos = t.is_playing ? (state.mirrorEmbedLastPos || 0) + dtSec : (state.mirrorEmbedLastPos || 0);
          const posDrift = Number.isFinite(t.position) ? Math.abs(t.position - expectedPos) : 0;
          state.mirrorEmbedLastSync = nowMs;
          state.mirrorEmbedLastPos = Number.isFinite(t.position) ? t.position : expectedPos;
          try {
            if (Number.isFinite(t.position) && posDrift > 3.2) {
              emb.contentWindow.postMessage(
                JSON.stringify({ event: "command", func: "seekTo", args: [Math.max(0, t.position), true] }),
                "*"
              );
            }
            const cmd = t.is_playing ? "playVideo" : "pauseVideo";
            emb.contentWindow.postMessage(JSON.stringify({ event: "command", func: cmd, args: [] }), "*");
          } catch {}
        }
      } else {
        const video = $("video-player");
        if (video.readyState >= 1) {
          const rate = Number.isFinite(t.playback_rate) && t.playback_rate >= 0.25 ? t.playback_rate : 1.0;
          if (Math.abs((video.playbackRate || 1.0) - rate) > 0.03) {
            video.playbackRate = rate;
          }
          if (t.is_playing && video.paused) {
            video.play().catch(() => {});
          } else if (!t.is_playing && !video.paused) {
            video.pause();
          }
          if (Number.isFinite(t.position) && Math.abs((video.currentTime || 0) - t.position) > 0.75) {
            try {
              video.currentTime = t.position;
            } catch {}
          }
        }
      }
    }

    // Smooth 60fps Lyric Transition & Karaoke Left-to-Right Highlight
    updateLyricWindow(t.line_idx, t.break_hold);
    updateKaraokeVisual(t.line_idx, t.line_progress, t.word_idx, t.lrc_time);

    // Optional Sync Debug HUD
    if (state.debugHud && t.debug) {
      const d = t.debug;
      const bpmTxt = t.bpm ? `${t.bpm.toFixed(1)} BPM` : "--";
      $("debug-hud").textContent =
        `GSMTC Raw : ${d.raw_gsmtc_pos.toFixed(3)}s (age ${Math.round(d.last_updated_age_ms)}ms)\n` +
        `Comp/Local: ${d.compensated_pos.toFixed(3)}s / ${d.local_clock_pos.toFixed(3)}s (drift ${d.drift_ms.toFixed(1)}ms)\n` +
        `LRC / Rate: ${t.lrc_time.toFixed(3)}s | ${formatTempoValue(d.playback_rate)}x (tempo ${formatTempoValue(t.tempo_scale)}x, slew ${d.slew_rate.toFixed(2)}x)\n` +
        `Offsets   : total ${d.total_offset_ms}ms (LA:${d.lookahead_ms} Dev:${d.device_offset_ms} Trk:${d.track_offset_ms})\n` +
        `WASAPI DSP: ${t.dsp_state} | ${bpmTxt} | ${t.mode_badge || "Original"}`;
    }
  });

  await listen("track-changed", ({ payload }) => {
    state.track = payload;
    if (!payload.is_internal) {
      state.internalVideoActive = false;
      stopVideoElement();
      if (state.config?.display_mode === 1) {
        $("video-loading-label").classList.remove("hidden");
      }
    }
    state.lyrics = null;
    state.translation = null;
    $("lyric-stage").classList.remove("has-subtitles");
    updateResponsiveTypography();
    clearLyricViewport();
    updateTrackHeader();
    updateWrongButtonVisibility();
    updateLyricWindow(-1, false);
  });

  await listen("mirror-video-ready", ({ payload }) => {
    if (payload) playMirrorVideo(payload);
  });

  await listen("mirror-video-failed", () => {
    $("video-loading-label").classList.add("hidden");
  });

  await listen("lyrics-updated", ({ payload }) => {
    state.lyrics = payload;
    if (state.track && payload && !payload.uncertain && payload.parsed_title) {
      const arts = Array.isArray(payload.parsed_artists) ? payload.parsed_artists.filter(Boolean) : [];
      const cleanDisp = arts.length > 0 ? `${payload.parsed_title} — ${arts.join(", ")}` : payload.parsed_title;
      if (cleanDisp && cleanDisp !== state.track.display_title) {
        state.track.display_title = cleanDisp;
        updateTrackHeader();
      }
    }
    clearLyricViewport();
    updateWrongButtonVisibility();
    const curSec = Number.isFinite(state.position) && state.position > 0 ? state.position : state.lrcTime || 0;
    const initIdx = payload && !payload.uncertain ? findLineIdxForTime(payload.lines, curSec) : -1;
    updateLyricWindow(initIdx, false);
  });

  await listen("translation-updated", ({ payload }) => {
    state.translation = payload;
    refreshTranslationBindings();
  });

  await listen("maximized-changed", ({ payload }) => {
    applyMaximizedUI(!!payload);
  });

  await listen("config-updated", ({ payload }) => {
    state.config = payload;
    applyI18n();
    applyVisualConfig();
  });

  await listen("ghost-changed", ({ payload }) => {
    state.ghostMode = !!payload;
    $("btn-lock").classList.toggle("active", state.ghostMode);
    if ($("m-toggle-lock")) $("m-toggle-lock").classList.toggle("active", state.ghostMode);
    if (state.ghostMode) {
      showToast(tr(lang(), "ghost_active_hint"), 2600);
    }
  });

  await listen("offset-toast", ({ payload }) => {
    const sign = payload > 0 ? "+" : "";
    showToast(`Sync Offset: ${sign}${payload} ms`);
  });

  await listen("audio-battery-updated", ({ payload }) => {
    if (Array.isArray(payload) && payload.length === 2) {
      state.audio = payload[0];
      state.batteries = payload[1];
      renderAudioAndBattery();
    }
  });

  await listen("open-modal", ({ payload }) => {
    if (payload === "settings") openModal("modal-settings");
    if (payload === "search") openModal("modal-search");
    if (payload === "playlist") openModal("modal-playlist");
  });

  await listen("mandatory-update-required", ({ payload }) => {
    if (payload) showMandatoryUpdateModal(payload);
  });

  await listen("update-progress", ({ payload }) => {
    updateProgressBars(payload);
  });

  await listen("update-available", ({ payload }) => {
    if (payload) showMandatoryUpdateModal(payload);
  });

  await listen("trigger-update-check", () => {
    openModal("modal-settings");
    $("btn-check-update").click();
  });
}

// ============================================================================
// Bootstrap
// ============================================================================

function startSmoothKaraokeRaf() {
  const frame = (nowMs) => {
    if (
      !state.mandatoryUpdateActive &&
      state.isPlaying &&
      state.config?.display_mode === 3 &&
      state.activeLineIdx >= 0 &&
      state.lastTickPerfMs > 0
    ) {
      const dt = Math.max(0, Math.min(0.18, (nowMs - state.lastTickPerfMs) / 1000));
      const rate = Math.max(0.25, (state.playbackRate || 1.0) * (state.tempoScale || 1.0));
      const interpLrc = state.lrcTime + dt * rate;
      updateKaraokeVisual(state.activeLineIdx, state.lineProgress, state.wordIdx, interpLrc);
    }
    requestAnimationFrame(frame);
  };
  requestAnimationFrame(frame);
}

async function init() {
  bindEvents();
  initVideoEvents();
  await subscribeBackendEvents();
  startSmoothKaraokeRaf();

  const boot = await invoke("get_bootstrap_state");
  state.config = boot.config;
  state.playlists = boot.playlists;
  state.capabilities = boot.capabilities;
  state.audio = boot.audio;
  state.batteries = boot.batteries;
  state.track = boot.current_track;
  state.lyrics = boot.current_lyrics;
  state.translation = boot.current_translation;
  state.ghostMode = boot.ghost_mode;
  state.debugHud = boot.debug_hud;
  applyMaximizedUI(!!boot.window_maximized);

  applyI18n();
  applyVisualConfig();
  refreshTranslationBindings();
  updateTrackHeader();
  updatePlaylistPill();
  updateWrongButtonVisibility();
  renderAudioAndBattery();
  updateLyricWindow(-1, false);
  if (boot.mandatory_update) {
    showMandatoryUpdateModal(boot.mandatory_update);
  }
}

init().catch((err) => console.error("LyricOverlay init error:", err));

