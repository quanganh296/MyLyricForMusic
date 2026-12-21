# LyricOverlay Shared Proxy (Cloudflare Workers + KV Cache)

Proxy dùng chung chạy trên **Cloudflare Workers + Workers KV Cache** (`https://lyricoverlay-proxy.lyricoverlay-qn.workers.dev`), giúp mọi người dùng LyricOverlay đều có **dịch lời ngữ cảnh AI (Groq)** và **nhận diện bài hát từ âm thanh (AcoustID)** mà **không cần tự tạo hay nhập API Key**.

## Kiến trúc
- **`GET /health`**: Kiểm tra trạng thái proxy, kết nối secrets và KV cache.
- **`POST /v1/translate`**:
  1. Tra **Shared KV Cache** (TTL 180 ngày) theo SHA-256 của lời bài hát + ngôn ngữ đích → trả ngay ~30ms, **0 token Groq**, không tính vào giới hạn IP.
  2. Giới hạn 35 bài mới chưa có trong cache / giờ / IP để bảo vệ hạn mức API.
  3. Gọi Groq (`qwen/qwen3.8-27b` → `openai/gpt-oss-120b` → `openai/gpt-oss-20b` → tự động dò model mới qua `/openai/v1/models`) bằng secret `GROQ_API_KEY` lưu mã hóa trên Cloudflare.
- **`POST /v1/acoustid`**: Tra KV cache & chuyển tiếp dấu vân tay Chromaprint sang AcoustID bằng secret `ACOUSTID_API_KEY`.

## Cập nhật / Triển khai lại bằng Wrangler
```powershell
cd cloudflare-worker
npx wrangler deploy
```
Cập nhật lại secrets bảo mật khi cần:
```powershell
npx wrangler secret put GROQ_API_KEY
npx wrangler secret put ACOUSTID_API_KEY
```
