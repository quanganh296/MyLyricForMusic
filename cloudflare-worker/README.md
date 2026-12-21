# LyricOverlay Shared Proxy (Cloudflare Workers + KV Cache)

Proxy miễn phí giúp **mọi người dùng LyricOverlay đều có dịch lời AI ngữ cảnh (Groq) + nhận diện âm thanh (AcoustID) mà KHÔNG cần biết hay tự nhập API key**, đồng thời **dùng chung kho cache toàn cầu** để các bài hát đã dịch phản hồi ngay trong ~30ms và không tốn thêm lượt API.

## Triển khai trong 2 phút (Gói Free — 100.000 lượt/ngày)

1. Đăng nhập Cloudflare (một lần):
```powershell
cd cloudflare-worker
npx wrangler login
```

2. Tạo kho Cache dùng chung (KV Namespace):
```powershell
npx wrangler kv namespace create LYRIC_CACHE
```
Copy `id` trả về và dán thay cho `REPLACE_WITH_YOUR_KV_NAMESPACE_ID` trong `wrangler.toml`.

3. Nạp API Key bảo mật lên server Cloudflare (tuyệt đối không lưu vào Git hay `.exe`):
```powershell
npx wrangler secret put GROQ_API_KEY
npx wrangler secret put ACOUSTID_API_KEY
```

4. Deploy Worker:
```powershell
npx wrangler deploy
```
Cloudflare sẽ trả về URL dạng `https://lyricoverlay-proxy.<ten-cua-ban>.workers.dev`.

## Kết nối vào ứng dụng LyricOverlay
- **Cho riêng bạn thử nghiệm:** Dán URL Worker vào mục **Cài đặt → Ngôn ngữ & API → URL Proxy dùng chung (Cloudflare Worker)**.
- **Cho toàn bộ người dùng tải bản phát hành từ GitHub:** Đặt hằng số `DEFAULT_PROXY_URL` trong `src-tauri/src/config.rs` thành URL Worker của bạn rồi build/push phiên bản mới — mọi người dùng mở app lên là tự dùng luôn không cần cấu hình!

