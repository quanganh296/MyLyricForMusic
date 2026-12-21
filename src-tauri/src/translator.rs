use crate::cache::{md5_hex, CachedTranslation, LyricsCache};
use crate::lyrics::{has_intl_script, has_vietnamese_diacritics, LyricLine};
use serde::{Deserialize, Serialize};
use std::collections::HashMap;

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
    let sample: String = lines.iter().take(20).map(|l| l.text.as_str()).collect::<Vec<_>>().join(" ");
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
        let common_en = ["the", "and", "you", "love", "with", "that", "this", "have", "for", "your", "when", "what"];
        let en_hits = words
            .iter()
            .filter(|w| common_en.contains(&w.trim_matches(|c: char| !c.is_alphabetic()).to_lowercase().as_str()))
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

/// Translates an entire song with full context via Groq LLM (or falls back to Google Translate),
/// producing natural poetic lyrics + accurate Romaji/Pinyin romanization and disk-caching forever.
pub async fn translate_lyrics_contextual(
    client: &reqwest::Client,
    cache: &LyricsCache,
    lines: &[LyricLine],
    title: &str,
    artist: &str,
    target_lang: &str,
    groq_api_key: &str,
    groq_model: &str,
    use_llm: bool,
) -> Option<TranslationBundle> {
    if lines.is_empty() || is_already_target_language(lines, target_lang) {
        return None;
    }
    let fp = lyrics_fingerprint(lines);
    if let Some(hit) = cache.get_translation(&fp, target_lang) {
        if hit.translations.len() == lines.len() {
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

    // 1. Primary: Context-aware whole-song LLM translation via Groq
    if use_llm && !groq_api_key.trim().is_empty() {
        let models = [
            if groq_model.trim().is_empty() { "llama-3.3-70b-versatile" } else { groq_model.trim() },
            "llama-3.1-8b-instant",
        ];
        for model in models {
            if let Some((r_vec, t_vec)) = call_groq_translate(
                client,
                groq_api_key.trim(),
                model,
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

    // 2. Graceful fallback: Free Google Translate batch if Groq unavailable / unconfigured
    if engine_used.is_empty() {
        if let Some((r_vec, t_vec)) = call_google_translate_batch(client, &unique_texts, target_lang, need_romaji).await {
            roma_unique = r_vec;
            trans_unique = t_vec;
            engine_used = "Google Translate".to_string();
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

async fn call_groq_translate(
    client: &reqwest::Client,
    api_key: &str,
    model: &str,
    unique_lines: &[String],
    title: &str,
    artist: &str,
    target_lang: &str,
    need_romaji: bool,
) -> Option<(Vec<String>, Vec<String>)> {
    let target_name = lang_full_name(target_lang);
    let numbered: Vec<String> = unique_lines
        .iter()
        .enumerate()
        .map(|(i, s)| format!("{i}: {s}"))
        .collect();

    let romaji_rule = if need_romaji {
        "For non-Latin lines (Japanese/Korean/Chinese/Thai/Russian), put clean natural phonetic romanization (Romaji/Pinyin/Revised Romanization) in field \"r\"; for Latin lines leave \"r\" as \"\"."
    } else {
        "Leave field \"r\" as \"\" for all lines."
    };

    let sys_prompt = format!(
        "You are a professional literary song-lyric translator. \
        Translate the entire song into natural, emotionally faithful {target_name} keeping consistent pronouns and poetic tone across all verses. \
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
        "temperature": 0.25,
        "response_format": { "type": "json_object" },
        "messages": [
            { "role": "system", "content": sys_prompt },
            { "role": "user", "content": user_prompt }
        ]
    });

    let resp = client
        .post("https://api.groq.com/openai/v1/chat/completions")
        .header("Authorization", format!("Bearer {api_key}"))
        .timeout(std::time::Duration::from_secs(20))
        .json(&body)
        .send()
        .await
        .ok()?;
    if !resp.status().is_success() {
        return None;
    }
    let val: serde_json::Value = resp.json().await.ok()?;
    let content = val
        .pointer("/choices/0/message/content")
        .and_then(|v| v.as_str())?
        .trim();

    let parsed: GroqJsonResp = serde_json::from_str(content).ok()?;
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
        return None;
    }
    Some((roma, trans))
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

    // Chunk up to 18 lines per request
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

