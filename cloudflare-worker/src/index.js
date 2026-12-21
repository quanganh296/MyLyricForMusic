/**
 * LyricOverlay Shared Proxy Worker (Cloudflare Workers + KV Shared Cache)
 *
 * Lets all LyricOverlay desktop users enjoy contextual Groq AI lyrics translation
 * and AcoustID audio fingerprinting WITHOUT entering any personal API keys.
 *
 * Encrypted Secrets (stored on Cloudflare, NEVER committed to Git):
 *   - GROQ_API_KEY
 *   - ACOUSTID_API_KEY
 *
 * Bindings:
 *   - LYRIC_CACHE (Workers KV Namespace)
 */

const CORS_HEADERS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
  "Access-Control-Allow-Headers": "Content-Type, X-Client-Version",
};

const LANG_NAMES = {
  vi: "Vietnamese",
  en: "English",
  ja: "Japanese",
  zh: "Simplified Chinese",
  "zh-cn": "Simplified Chinese",
  ko: "Korean",
  th: "Thai",
  es: "Spanish",
  fr: "French",
};

function logInfo(event, fields = {}) {
  console.log(JSON.stringify({ level: "info", event, ...fields }));
}

function logError(event, fields = {}) {
  console.error(JSON.stringify({ level: "error", event, ...fields }));
}

function jsonResp(data, status = 200, extraHeaders = {}) {
  return new Response(JSON.stringify(data), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      ...CORS_HEADERS,
      ...extraHeaders,
    },
  });
}

async function sha256Hex(text) {
  const bytes = new TextEncoder().encode(text);
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  return [...new Uint8Array(digest)]
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
}

function stripThinkAndFences(raw) {
  let s = String(raw || "").trim();
  s = s.replace(/<think>[\s\S]*?<\/think>/gi, "").trim();
  if (s.startsWith("```")) {
    s = s.replace(/^```(?:json)?\s*/i, "").replace(/\s*```$/, "").trim();
  }
  return s;
}

async function checkRateLimit(env, ctx, ip, scope, maxPerHour) {
  if (!env.LYRIC_CACHE) return { allowed: true, remaining: maxPerHour };
  const hourBucket = Math.floor(Date.now() / 3_600_000);
  const ipHash = (await sha256Hex(ip || "unknown")).slice(0, 16);
  const key = `rl:${scope}:${ipHash}:${hourBucket}`;
  const cur = Number((await env.LYRIC_CACHE.get(key)) || "0");
  if (cur >= maxPerHour) {
    return { allowed: false, remaining: 0 };
  }
  ctx.waitUntil(env.LYRIC_CACHE.put(key, String(cur + 1), { expirationTtl: 3900 }));
  return { allowed: true, remaining: Math.max(0, maxPerHour - cur - 1) };
}

async function discoverLiveGroqModels(apiKey) {
  try {
    const res = await fetch("https://api.groq.com/openai/v1/models", {
      headers: { Authorization: `Bearer ${apiKey}` },
    });
    if (!res.ok) return [];
    const data = await res.json();
    const list = (data.data || [])
      .map((m) => m.id)
      .filter((id) => {
        if (!id) return false;
        const low = id.toLowerCase();
        return (
          !low.includes("whisper") &&
          !low.includes("guard") &&
          !low.includes("safeguard") &&
          !low.includes("orpheus") &&
          !low.includes("tts") &&
          !low.includes("playai")
        );
      });
    list.sort((a, b) => {
      const rank = (s) => {
        const l = s.toLowerCase();
        if (l.includes("qwen")) return 0;
        if (l.includes("gpt-oss-120b")) return 1;
        if (l.includes("gpt-oss-20b")) return 2;
        if (l.includes("llama") && l.includes("70b")) return 3;
        if (l.includes("llama")) return 4;
        return 5;
      };
      return rank(a) - rank(b);
    });
    return list.slice(0, 3);
  } catch (err) {
    logError("groq_model_discovery_failed", { error: String(err) });
    return [];
  }
}

async function callGroqTranslate(apiKey, model, uniqueLines, title, artist, targetLang, needRomaji) {
  const targetName = LANG_NAMES[(targetLang || "vi").toLowerCase()] || "Vietnamese";
  const numbered = uniqueLines.map((line, i) => `${i}: ${line}`).join("\n");
  const romaRule = needRomaji
    ? 'For non-Latin lines (Japanese/Korean/Chinese/Thai/Russian), put clean natural phonetic romanization (Romaji/Pinyin/Revised Romanization) with natural capitalization in field "r"; for Latin lines leave "r" as "".'
    : 'Leave field "r" as "" for all lines.';

  const sysPrompt =
    `You are a professional literary song-lyric translator. ` +
    `Translate the entire song into natural, emotionally faithful ${targetName}, keeping consistent pronouns and poetic tone across all verses. ` +
    `Preserve exact 1-to-1 line alignment. Do not add notes or explanations. ${romaRule} ` +
    `Return ONLY valid JSON of the exact shape: {"lines":[{"i":0,"r":"","t":"..."}]}.`;

  const userPrompt = `Song: ${title || "Unknown"} — ${artist || "Unknown"}\nTranslate all ${uniqueLines.length} lines:\n${numbered}`;

  const res = await fetch("https://api.groq.com/openai/v1/chat/completions", {
    method: "POST",
    headers: {
      Authorization: `Bearer ${apiKey}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      model,
      temperature: 0.22,
      response_format: { type: "json_object" },
      messages: [
        { role: "system", content: sysPrompt },
        { role: "user", content: userPrompt },
      ],
    }),
  });

  if (!res.ok) {
    logError("groq_upstream_error", { model, status: res.status });
    return { ok: false, status: res.status };
  }

  const payload = await res.json();
  const content = stripThinkAndFences(payload?.choices?.[0]?.message?.content);
  if (!content) return { ok: false, status: 502 };

  const parsed = JSON.parse(content);
  const rows = Array.isArray(parsed?.lines) ? parsed.lines : [];
  const roma = new Array(uniqueLines.length).fill("");
  const trans = new Array(uniqueLines.length).fill("");
  let filled = 0;

  for (const row of rows) {
    const idx = Number(row?.i);
    if (Number.isInteger(idx) && idx >= 0 && idx < uniqueLines.length) {
      roma[idx] = String(row?.r || "").trim();
      trans[idx] = String(row?.t || "").trim();
      if (trans[idx].length > 0) filled++;
    }
  }

  if (filled * 2 < uniqueLines.length) {
    return { ok: false, status: 502 };
  }
  return { ok: true, roma, trans };
}

async function handleTranslate(request, env, ctx) {
  let body;
  try {
    body = await request.json();
  } catch {
    return jsonResp({ error: "Invalid JSON body" }, 400);
  }

  const lines = Array.isArray(body?.lines)
    ? body.lines.map((s) => String(s || "").trim()).slice(0, 160)
    : [];
  const targetLang = String(body?.target_lang || "vi").trim().toLowerCase();
  const title = String(body?.title || "").slice(0, 140);
  const artist = String(body?.artist || "").slice(0, 120);
  const needRomaji = Boolean(body?.need_romaji);

  if (lines.length === 0) {
    return jsonResp({ error: "No lines provided" }, 400);
  }

  // 1. Shared Global KV Cache Lookup (0 Groq tokens, ~30ms, does NOT consume rate limit)
  const cacheHash = await sha256Hex(`${targetLang}|${needRomaji ? 1 : 0}|${lines.join("\n")}`);
  const cacheKey = `tr:v1:${cacheHash}`;
  if (env.LYRIC_CACHE) {
    const cachedRaw = await env.LYRIC_CACHE.get(cacheKey);
    if (cachedRaw) {
      try {
        const cached = JSON.parse(cachedRaw);
        logInfo("translate_cache_hit", { target_lang: targetLang, line_count: lines.length });
        return jsonResp({ ...cached, cached: true }, 200, { "X-Cache": "HIT" });
      } catch {
        // Ignore corrupted entry and regenerate
      }
    }
  }

  if (!env.GROQ_API_KEY) {
    return jsonResp({ error: "GROQ_API_KEY secret is not configured on Worker" }, 503);
  }

  // 2. Per-IP Rate Limit on uncached AI generations only
  const ip = request.headers.get("CF-Connecting-IP") || "0.0.0.0";
  const maxPerHour = Number(env.RATE_LIMIT_PER_HOUR || "35");
  const rl = await checkRateLimit(env, ctx, ip, "tr", maxPerHour);
  if (!rl.allowed) {
    logInfo("translate_rate_limited", { target_lang: targetLang });
    return jsonResp({ error: "Hourly translation quota reached, fallback to local engine" }, 429);
  }

  // 3. Call Groq with primary -> fallback -> live model discovery
  const primary = (env.PRIMARY_GROQ_MODEL || "qwen/qwen3.8-27b").trim();
  const fallbacks = (env.FALLBACK_GROQ_MODELS || "openai/gpt-oss-120b,openai/gpt-oss-20b")
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
  const tried = new Set();
  const candidates = [primary, ...fallbacks];

  let result = null;
  let usedModel = "";
  let allNotFound = true;

  for (const mod of candidates) {
    if (!mod || tried.has(mod)) continue;
    tried.add(mod);
    const r = await callGroqTranslate(
      env.GROQ_API_KEY,
      mod,
      lines,
      title,
      artist,
      targetLang,
      needRomaji
    );
    if (r.ok) {
      result = r;
      usedModel = mod;
      break;
    }
    if (r.status !== 404) allNotFound = false;
  }

  if (!result && allNotFound) {
    const liveModels = await discoverLiveGroqModels(env.GROQ_API_KEY);
    for (const mod of liveModels) {
      if (tried.has(mod)) continue;
      tried.add(mod);
      const r = await callGroqTranslate(
        env.GROQ_API_KEY,
        mod,
        lines,
        title,
        artist,
        targetLang,
        needRomaji
      );
      if (r.ok) {
        result = r;
        usedModel = mod;
        break;
      }
    }
  }

  if (!result) {
    return jsonResp({ error: "Upstream Groq translation unavailable" }, 502);
  }

  const out = {
    engine: `Cloudflare Shared AI (${usedModel})`,
    target_lang: targetLang,
    romanizations: result.roma,
    translations: result.trans,
    cached: false,
  };

  if (env.LYRIC_CACHE) {
    const ttl = Number(env.CACHE_TTL_SECONDS || "15552000"); // 180 days shared cache
    ctx.waitUntil(env.LYRIC_CACHE.put(cacheKey, JSON.stringify(out), { expirationTtl: ttl }));
  }

  logInfo("translate_cache_miss", { target_lang: targetLang, model: usedModel, line_count: lines.length });
  return jsonResp(out, 200, { "X-Cache": "MISS" });
}

async function handleAcoustId(request, env, ctx) {
  let body;
  try {
    body = await request.json();
  } catch {
    return jsonResp({ error: "Invalid JSON body" }, 400);
  }

  const fingerprint = String(body?.fingerprint || "").trim();
  const duration = Math.max(10, Math.min(3600, Math.round(Number(body?.duration || 30))));
  if (fingerprint.length < 20) {
    return jsonResp({ error: "Invalid fingerprint" }, 400);
  }

  const fpHash = await sha256Hex(`${duration}:${fingerprint.slice(0, 256)}`);
  const cacheKey = `aid:v1:${fpHash}`;
  if (env.LYRIC_CACHE) {
    const cachedRaw = await env.LYRIC_CACHE.get(cacheKey);
    if (cachedRaw) {
      logInfo("acoustid_cache_hit", { duration });
      return new Response(cachedRaw, {
        status: 200,
        headers: { "Content-Type": "application/json; charset=utf-8", ...CORS_HEADERS, "X-Cache": "HIT" },
      });
    }
  }

  if (!env.ACOUSTID_API_KEY) {
    return jsonResp({ error: "ACOUSTID_API_KEY secret is not configured on Worker" }, 503);
  }

  const ip = request.headers.get("CF-Connecting-IP") || "0.0.0.0";
  const rl = await checkRateLimit(env, ctx, ip, "aid", 45);
  if (!rl.allowed) {
    return jsonResp({ error: "Rate limited" }, 429);
  }

  const form = new URLSearchParams();
  form.set("client", env.ACOUSTID_API_KEY);
  form.set("duration", String(duration));
  form.set("fingerprint", fingerprint);
  form.set("meta", "recordings+releasegroups");

  const res = await fetch("https://api.acoustid.org/v2/lookup", {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body: form.toString(),
  });
  if (!res.ok) {
    logError("acoustid_upstream_error", { status: res.status });
    return jsonResp({ error: "AcoustID upstream error" }, 502);
  }
  const text = await res.text();
  if (env.LYRIC_CACHE) {
    ctx.waitUntil(env.LYRIC_CACHE.put(cacheKey, text, { expirationTtl: 604800 }));
  }
  logInfo("acoustid_cache_miss", { duration });
  return new Response(text, {
    status: 200,
    headers: { "Content-Type": "application/json; charset=utf-8", ...CORS_HEADERS, "X-Cache": "MISS" },
  });
}

export default {
  async fetch(request, env, ctx) {
    if (request.method === "OPTIONS") {
      return new Response(null, { status: 204, headers: CORS_HEADERS });
    }
    const url = new URL(request.url);
    if (request.method === "GET" && (url.pathname === "/" || url.pathname === "/health")) {
      return jsonResp({
        ok: true,
        service: "LyricOverlay Shared Proxy",
        has_groq: Boolean(env.GROQ_API_KEY),
        has_acoustid: Boolean(env.ACOUSTID_API_KEY),
        has_kv_cache: Boolean(env.LYRIC_CACHE),
      });
    }
    if (request.method === "POST" && url.pathname === "/v1/translate") {
      return handleTranslate(request, env, ctx);
    }
    if (request.method === "POST" && url.pathname === "/v1/acoustid") {
      return handleAcoustId(request, env, ctx);
    }
    return jsonResp({ error: "Not found" }, 404);
  },
};
