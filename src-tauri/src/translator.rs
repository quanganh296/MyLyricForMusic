use crate::cache::{md5_hex, CachedTranslation, LyricsCache};
use crate::lyrics::{has_intl_script, has_vietnamese_diacritics, LyricLine};
use once_cell::sync::Lazy;
use regex::Regex;
use serde::{Deserialize, Serialize};
use std::collections::HashMap;

static THINK_TAG_RE: Lazy<Regex> = Lazy::new(|| Regex::new(r"(?is)<think>.*?</think>").unwrap());
static CODE_FENCE_START_RE: Lazy<Regex> =
    Lazy::new(|| Regex::new(r"(?i)^```(?:json)?\s*").unwrap());
static CODE_FENCE_END_RE: Lazy<Regex> = Lazy::new(|| Regex::new(r"\s*```$").unwrap());

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct TranslationBundle {
    pub target_lang: String,
    pub engine: String,
    pub romanizations: Vec<String>,
    pub translations: Vec<String>,
}

fn lang_full_name(code: &str) -> &'static str {
    match code.trim().to_lowercase().as_str() {
        "vi" => "Vietnamese",
        "en" => "English",
        "ja" => "Japanese",
        "zh" | "zh-cn" => "Simplified Chinese",
        "ko" => "Korean",
        "th" => "Thai",
        "es" => "Spanish",
        "fr" => "French",
        _ => "Vietnamese",
    }
}

/// Skips translation cleanly if the song lyrics are already in the requested target language.
pub fn is_already_target_language(lines: &[LyricLine], target_lang: &str) -> bool {
    let sample: String = lines
        .iter()
        .take(20)
        .map(|l| l.text.as_str())
        .collect::<Vec<_>>()
        .join(" ");
    if sample.trim().is_empty() {
        return true;
    }
    let tl = target_lang.trim().to_lowercase();
    if tl == "vi" {
        let vi_hits = sample
            .chars()
            .filter(|c| has_vietnamese_diacritics(&c.to_string()))
            .count();
        let intl = has_intl_script(&sample);
        if vi_hits >= 5 && !intl {
            return true;
        }
    }
    if tl == "en" && !has_intl_script(&sample) && !has_vietnamese_diacritics(&sample) {
        let words: Vec<&str> = sample.split_whitespace().collect();
        let common_en = [
            "the", "and", "you", "love", "with", "that", "this", "have", "for", "your", "when",
            "what",
        ];
        let en_hits = words
            .iter()
            .filter(|w| {
                common_en.contains(
                    &w.trim_matches(|c: char| !c.is_alphabetic())
                        .to_lowercase()
                        .as_str(),
                )
            })
            .count();
        if en_hits >= 3 {
            return true;
        }
    }
    false
}

pub fn lyrics_fingerprint(lines: &[LyricLine]) -> String {
    let joined: String = lines
        .iter()
        .map(|l| l.text.trim())
        .collect::<Vec<_>>()
        .join("\n");
    md5_hex(&joined)
}

#[derive(Deserialize)]
struct GroqLineOut {
    i: usize,
    #[serde(default)]
    r: String,
    #[serde(default)]
    t: String,
}

#[derive(Deserialize)]
struct GroqJsonResp {
    lines: Vec<GroqLineOut>,
}

#[derive(Deserialize)]
struct ProxyTranslateResp {
    #[serde(default)]
    engine: String,
    #[serde(default)]
    romanizations: Vec<String>,
    #[serde(default)]
    translations: Vec<String>,
}

fn clean_llm_json(raw: &str) -> String {
    let no_think = THINK_TAG_RE.replace_all(raw.trim(), "");
    let s1 = CODE_FENCE_START_RE.replace(no_think.trim(), "");
    let s2 = CODE_FENCE_END_RE.replace(s1.trim(), "");
    s2.trim().to_string()
}

/// Translates an entire song with full context using a resilient 4-tier cascade:
/// 1) Permanent local disk cache
/// 2) Shared Cloudflare Worker Proxy (shared global KV cache + server-side Groq — ZERO user API key needed!)
/// 3) Direct Personal Groq LLM (qwen/qwen3.8-27b -> openai/gpt-oss-120b -> openai/gpt-oss-20b -> auto-discover live models)
/// 4) Keyless Free Multi-Tier Fallback (Google `gtx`, Google `dict-chrome-ex`, MyMemory)
pub async fn translate_lyrics_contextual(
    client: &reqwest::Client,
    cache: &LyricsCache,
    lines: &[LyricLine],
    title: &str,
    artist: &str,
    target_lang: &str,
    proxy_url: &str,
    groq_api_key: &str,
    groq_model: &str,
    use_llm: bool,
) -> Option<TranslationBundle> {
    if lines.is_empty() || is_already_target_language(lines, target_lang) {
        return None;
    }
    let fp = lyrics_fingerprint(lines);
    if let Some(hit) = cache.get_translation(&fp, target_lang) {
        if hit.translations.len() == lines.len() && hit.translations.iter().any(|s| !s.is_empty()) {
            return Some(TranslationBundle {
                target_lang: hit.target_lang,
                engine: format!("{} (Cached)", hit.engine),
                romanizations: hit.romanizations,
                translations: hit.translations,
            });
        }
    }

    // Deduplicate identical chorus lines to cut tokens & guarantee 100% consistent chorus translation!
    let mut unique_texts: Vec<String> = Vec::new();
    let mut text_to_uid: HashMap<String, usize> = HashMap::new();
    let mut line_to_uid: Vec<Option<usize>> = Vec::with_capacity(lines.len());
    for ln in lines {
        let t = ln.text.trim().to_string();
        if t.is_empty() {
            line_to_uid.push(None);
            continue;
        }
        let uid = if let Some(&id) = text_to_uid.get(&t) {
            id
        } else {
            let id = unique_texts.len();
            unique_texts.push(t.clone());
            text_to_uid.insert(t, id);
            id
        };
        line_to_uid.push(Some(uid));
    }

    if unique_texts.is_empty() {
        return None;
    }

    let need_romaji = unique_texts.iter().any(|s| has_intl_script(s));
    let mut roma_unique: Vec<String> = vec![String::new(); unique_texts.len()];
    let mut trans_unique: Vec<String> = vec![String::new(); unique_texts.len()];
    let mut engine_used = String::new();

    // Tier 1: Shared Cloudflare Worker Proxy (zero API key required on client!)
    if use_llm && !proxy_url.trim().is_empty() {
        if let Some((eng, r_vec, t_vec)) = call_cloudflare_proxy_translate(
            client,
            proxy_url.trim(),
            &unique_texts,
            title,
            artist,
            target_lang,
            need_romaji,
        )
        .await
        {
            roma_unique = r_vec;
            trans_unique = t_vec;
            engine_used = eng;
        }
    }

    // Tier 2: Direct Personal Groq LLM with live model fallback & auto-discovery
    if engine_used.is_empty() && use_llm && !groq_api_key.trim().is_empty() {
        let key = groq_api_key.trim();
        let mut model_list: Vec<String> = Vec::new();
        let pref = groq_model.trim();
        if !pref.is_empty()
            && !matches!(
                pref,
                "llama-3.3-70b-versatile" | "llama-3.1-8b-instant" | "llama3-70b-8192"
            )
        {
            model_list.push(pref.to_string());
        }
        for m in ["qwen/qwen3.8-27b", "openai/gpt-oss-120b", "openai/gpt-oss-20b"] {
            if !model_list.iter().any(|x| x == m) {
                model_list.push(m.to_string());
            }
        }

        let mut all_not_found = true;
        for model in &model_list {
            match call_groq_translate(
                client,
                key,
                model,
                &unique_texts,
                title,
                artist,
                target_lang,
                need_romaji,
            )
            .await
            {
                Ok((r_vec, t_vec)) => {
                    roma_unique = r_vec;
                    trans_unique = t_vec;
                    engine_used = format!("Groq ({model})");
                    break;
                }
                Err(404) => {}
                Err(_) => {
                    all_not_found = false;
                }
            }
        }

        // Dynamic auto-discovery if Groq rotated model IDs in the future
        if engine_used.is_empty() && all_not_found {
            let discovered = discover_live_groq_models(client, key).await;
            for model in discovered {
                if model_list.iter().any(|x| x == &model) {
                    continue;
                }
                if let Ok((r_vec, t_vec)) = call_groq_translate(
                    client,
                    key,
                    &model,
                    &unique_texts,
                    title,
                    artist,
                    target_lang,
                    need_romaji,
                )
                .await
                {
                    roma_unique = r_vec;
                    trans_unique = t_vec;
                    engine_used = format!("Groq ({model})");
                    break;
                }
            }
        }
    }

    // Tier 3: Keyless Free Fallbacks (Google gtx -> Google dict-chrome-ex -> MyMemory)
    if engine_used.is_empty() {
        if let Some((r_vec, t_vec)) =
            call_google_translate_batch(client, &unique_texts, target_lang, need_romaji).await
        {
            roma_unique = r_vec;
            trans_unique = t_vec;
            engine_used = "Google Translate".to_string();
        } else if let Some(t_vec) =
            call_google_dict_chrome_batch(client, &unique_texts, target_lang).await
        {
            trans_unique = t_vec;
            engine_used = "Google Translate (Alt)".to_string();
        } else if let Some(t_vec) = call_mymemory_batch(client, &unique_texts, target_lang).await {
            trans_unique = t_vec;
            engine_used = "MyMemory".to_string();
        } else {
            return None;
        }
    }

    let mut final_roma = Vec::with_capacity(lines.len());
    let mut final_trans = Vec::with_capacity(lines.len());
    for uid_opt in line_to_uid {
        if let Some(uid) = uid_opt {
            final_roma.push(roma_unique.get(uid).cloned().unwrap_or_default());
            final_trans.push(trans_unique.get(uid).cloned().unwrap_or_default());
        } else {
            final_roma.push(String::new());
            final_trans.push(String::new());
        }
    }

    let cached = CachedTranslation {
        target_lang: target_lang.to_string(),
        engine: engine_used.clone(),
        romanizations: final_roma.clone(),
        translations: final_trans.clone(),
        cached_at: chrono::Utc::now().timestamp(),
    };
    cache.set_translation(&fp, &cached);

    Some(TranslationBundle {
        target_lang: target_lang.to_string(),
        engine: engine_used,
        romanizations: final_roma,
        translations: final_trans,
    })
}

async fn call_cloudflare_proxy_translate(
    client: &reqwest::Client,
    proxy_url: &str,
    unique_lines: &[String],
    title: &str,
    artist: &str,
    target_lang: &str,
    need_romaji: bool,
) -> Option<(String, Vec<String>, Vec<String>)> {
    let endpoint = format!("{}/v1/translate", proxy_url.trim_end_matches('/'));
    let body = serde_json::json!({
        "lines": unique_lines,
        "title": title,
        "artist": artist,
        "target_lang": target_lang,
        "need_romaji": need_romaji,
    });
    let resp = client
        .post(&endpoint)
        .timeout(std::time::Duration::from_secs(24))
        .json(&body)
        .send()
        .await
        .ok()?;
    if !resp.status().is_success() {
        return None;
    }
    let parsed: ProxyTranslateResp = resp.json().await.ok()?;
    if parsed.translations.len() != unique_lines.len()
        || !parsed.translations.iter().any(|s| !s.is_empty())
    {
        return None;
    }
    let roma = if parsed.romanizations.len() == unique_lines.len() {
        parsed.romanizations
    } else {
        vec![String::new(); unique_lines.len()]
    };
    let eng = if parsed.engine.trim().is_empty() {
        "Shared Cloud AI".to_string()
    } else {
        parsed.engine
    };
    Some((eng, roma, parsed.translations))
}

async fn discover_live_groq_models(client: &reqwest::Client, api_key: &str) -> Vec<String> {
    let Ok(resp) = client
        .get("https://api.groq.com/openai/v1/models")
        .header("Authorization", format!("Bearer {api_key}"))
        .timeout(std::time::Duration::from_secs(8))
        .send()
        .await
    else {
        return Vec::new();
    };
    if !resp.status().is_success() {
        return Vec::new();
    }
    let Ok(val) = resp.json::<serde_json::Value>().await else {
        return Vec::new();
    };
    let mut models: Vec<String> = val
        .get("data")
        .and_then(|v| v.as_array())
        .map(|arr| {
            arr.iter()
                .filter_map(|m| m.get("id").and_then(|s| s.as_str()).map(|s| s.to_string()))
                .filter(|id| {
                    let low = id.to_lowercase();
                    !low.contains("whisper")
                        && !low.contains("guard")
                        && !low.contains("safeguard")
                        && !low.contains("orpheus")
                        && !low.contains("tts")
                })
                .collect()
        })
        .unwrap_or_default();

    models.sort_by_key(|id| {
        let l = id.to_lowercase();
        if l.contains("qwen") {
            0
        } else if l.contains("gpt-oss-120b") {
            1
        } else if l.contains("gpt-oss-20b") {
            2
        } else if l.contains("llama") {
            3
        } else {
            4
        }
    });
    models.truncate(3);
    models
}

async fn call_groq_translate(
    client: &reqwest::Client,
    api_key: &str,
    model: &str,
    unique_lines: &[String],
    title: &str,
    artist: &str,
    target_lang: &str,
    need_romaji: bool,
) -> Result<(Vec<String>, Vec<String>), u16> {
    let target_name = lang_full_name(target_lang);
    let numbered: Vec<String> = unique_lines
        .iter()
        .enumerate()
        .map(|(i, s)| format!("{i}: {s}"))
        .collect();

    let romaji_rule = if need_romaji {
        "For non-Latin lines (Japanese/Korean/Chinese/Thai/Russian), put clean natural phonetic romanization (Romaji/Pinyin/Revised Romanization) with natural capitalization in field \"r\"; for Latin lines leave \"r\" as \"\"."
    } else {
        "Leave field \"r\" as \"\" for all lines."
    };

    let sys_prompt = format!(
        "You are a professional literary song-lyric translator. \
        Translate the entire song into natural, emotionally faithful {target_name}, keeping consistent pronouns and poetic tone across all verses. \
        Preserve 1-to-1 line alignment. Do not add notes or explanations. {romaji_rule} \
        Return ONLY valid JSON of the exact shape: {{\"lines\":[{{\"i\":0,\"r\":\"\",\"t\":\"...\"}}]}}."
    );
    let user_prompt = format!(
        "Song: {} — {}\nTranslate all {} lines below:\n{}",
        title,
        artist,
        unique_lines.len(),
        numbered.join("\n")
    );

    let body = serde_json::json!({
        "model": model,
        "temperature": 0.22,
        "response_format": { "type": "json_object" },
        "messages": [
            { "role": "system", "content": sys_prompt },
            { "role": "user", "content": user_prompt }
        ]
    });

    let resp = client
        .post("https://api.groq.com/openai/v1/chat/completions")
        .header("Authorization", format!("Bearer {api_key}"))
        .timeout(std::time::Duration::from_secs(24))
        .json(&body)
        .send()
        .await
        .map_err(|_| 0u16)?;

    let status = resp.status().as_u16();
    if !resp.status().is_success() {
        return Err(status);
    }
    let val: serde_json::Value = resp.json().await.map_err(|_| 502u16)?;
    let raw_content = val
        .pointer("/choices/0/message/content")
        .and_then(|v| v.as_str())
        .ok_or(502u16)?;
    let content = clean_llm_json(raw_content);

    let parsed: GroqJsonResp = serde_json::from_str(&content).map_err(|_| 502u16)?;
    let mut roma = vec![String::new(); unique_lines.len()];
    let mut trans = vec![String::new(); unique_lines.len()];
    let mut filled = 0usize;
    for row in parsed.lines {
        if row.i < unique_lines.len() {
            roma[row.i] = row.r.trim().to_string();
            trans[row.i] = row.t.trim().to_string();
            if !trans[row.i].is_empty() {
                filled += 1;
            }
        }
    }
    if filled * 2 < unique_lines.len() {
        return Err(502);
    }
    Ok((roma, trans))
}

async fn call_google_translate_batch(
    client: &reqwest::Client,
    unique_lines: &[String],
    target_lang: &str,
    need_romaji: bool,
) -> Option<(Vec<String>, Vec<String>)> {
    let mut roma = vec![String::new(); unique_lines.len()];
    let mut trans = vec![String::new(); unique_lines.len()];
    let tl = if target_lang == "zh" { "zh-CN" } else { target_lang };

    for chunk_start in (0..unique_lines.len()).step_by(18) {
        let end = (chunk_start + 18).min(unique_lines.len());
        let joined = unique_lines[chunk_start..end].join("\n");
        let url = format!(
            "https://translate.googleapis.com/translate_a/single?client=gtx&sl=auto&tl={}&dt=t&dt=rm&q={}",
            urlencoding::encode(tl),
            urlencoding::encode(&joined)
        );
        let Ok(resp) = client.get(&url).send().await else { continue; };
        if !resp.status().is_success() {
            continue;
        }
        let Ok(val) = resp.json::<serde_json::Value>().await else { continue; };
        if let Some(arr) = val.get(0).and_then(|v| v.as_array()) {
            let mut full_t = String::new();
            let mut full_r = String::new();
            for item in arr {
                if let Some(s) = item.get(0).and_then(|v| v.as_str()) {
                    full_t.push_str(s);
                }
                if need_romaji {
                    if let Some(r) = item.get(3).and_then(|v| v.as_str()) {
                        full_r.push_str(r);
                    }
                }
            }
            for (k, ln) in full_t.lines().enumerate() {
                if chunk_start + k < end {
                    trans[chunk_start + k] = ln.trim().to_string();
                }
            }
            if need_romaji {
                for (k, ln) in full_r.lines().enumerate() {
                    if chunk_start + k < end {
                        roma[chunk_start + k] = ln.trim().to_string();
                    }
                }
            }
        }
    }
    if trans.iter().any(|s| !s.is_empty()) {
        Some((roma, trans))
    } else {
        None
    }
}

/// Alternate keyless Google Chrome extension dictionary endpoint (works even when `client=gtx` returns 429).
async fn call_google_dict_chrome_batch(
    client: &reqwest::Client,
    unique_lines: &[String],
    target_lang: &str,
) -> Option<Vec<String>> {
    let mut trans = vec![String::new(); unique_lines.len()];
    let tl = if target_lang == "zh" { "zh-CN" } else { target_lang };

    for chunk_start in (0..unique_lines.len()).step_by(14) {
        let end = (chunk_start + 14).min(unique_lines.len());
        let joined = unique_lines[chunk_start..end].join("\n");
        let url = format!(
            "https://clients5.google.com/translate_a/t?client=dict-chrome-ex&sl=auto&tl={}&q={}",
            urlencoding::encode(tl),
            urlencoding::encode(&joined)
        );
        let Ok(resp) = client
            .get(&url)
            .timeout(std::time::Duration::from_secs(10))
            .send()
            .await
        else {
            continue;
        };
        if !resp.status().is_success() {
            continue;
        }
        let Ok(val) = resp.json::<serde_json::Value>().await else {
            continue;
        };
        let translated_blob = val
            .as_array()
            .and_then(|arr| arr.first())
            .and_then(|v| v.as_str())
            .or_else(|| {
                val.as_array()
                    .and_then(|arr| arr.first())
                    .and_then(|v| v.as_array())
                    .and_then(|inner| inner.first())
                    .and_then(|v| v.as_str())
            })
            .unwrap_or("");
        if !translated_blob.is_empty() {
            for (k, ln) in translated_blob.lines().enumerate() {
                if chunk_start + k < end {
                    trans[chunk_start + k] = ln.trim().to_string();
                }
            }
        }
    }

    if trans.iter().any(|s| !s.is_empty()) {
        Some(trans)
    } else {
        None
    }
}

async fn call_mymemory_batch(
    client: &reqwest::Client,
    unique_lines: &[String],
    target_lang: &str,
) -> Option<Vec<String>> {
    let mut trans = vec![String::new(); unique_lines.len()];
    let tl = if target_lang == "zh" { "zh-CN" } else { target_lang };
    for chunk_start in (0..unique_lines.len()).step_by(8) {
        let end = (chunk_start + 8).min(unique_lines.len());
        let joined = unique_lines[chunk_start..end].join("\n");
        if joined.len() > 450 {
            continue;
        }
        let url = format!(
            "https://api.mymemory.translated.net/get?q={}&langpair=autodetect|{}",
            urlencoding::encode(&joined),
            urlencoding::encode(tl)
        );
        let Ok(resp) = client
            .get(&url)
            .timeout(std::time::Duration::from_secs(8))
            .send()
            .await
        else {
            continue;
        };
        let Ok(val) = resp.json::<serde_json::Value>().await else {
            continue;
        };
        if let Some(txt) = val
            .pointer("/responseData/translatedText")
            .and_then(|v| v.as_str())
        {
            for (k, ln) in txt.lines().enumerate() {
                if chunk_start + k < end {
                    trans[chunk_start + k] = ln.trim().to_string();
                }
            }
        }
    }
    if trans.iter().any(|s| !s.is_empty()) {
        Some(trans)
    } else {
        None
    }
}
