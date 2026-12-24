# Lịch sử cập nhật LyricOverlay (trước đây là LyricNow)

## v1.0.7
- **Cỡ chữ tự động co giãn theo kích thước cửa sổ (Responsive Typography):**
  - Tự động tính toán và co giãn mượt cỡ chữ lời chính, câu dịch/phiên âm, khoảng cách dòng (`--step-y`), tiêu đề bài hát và thông báo nhạc đệm theo kích thước thực tế của khung lời (`ResizeObserver`) — vừa vặn gọn gàng khi thu nhỏ (`~300px`) và lớn rõ, cân đối khi phóng to tối đa.
  - Nút **`-` / `+`** và thanh chỉnh cỡ chữ trong Cài đặt hoạt động như hệ số phóng to/thu nhỏ tương đối theo kích thước cửa sổ; khung Video tự cân bằng tỉ lệ khi mở rộng và tự xếp dọc gọn khi thu hẹp (`≤ 560px`).
- **Cho phép `Alt + Tab` mở cửa sổ khác đè lên khi phóng to tối đa:**
  - Khi phóng to toàn màn hình (nút Phóng to, `F11`, `Win + ↑`, nháy đúp thanh trên hoặc Aero Snap), tự động tắt `always-on-top` (`HWND_NOTOPMOST`), tắt chặn Aero Peek và bỏ bo góc viền để `Alt + Tab` hoặc bấm ứng dụng khác trên Taskbar đưa cửa sổ đó đè lên bình thường; khi thu về cửa sổ nổi hoặc Pill tự động khôi phục nổi trên cùng (`HWND_TOPMOST`).
- **Sửa lỗi đứng lời khi thu nhỏ & tăng độ bám nhịp bài hát thời gian thực:**
  - Loại trừ hoàn toàn phiên media WebView2 nội bộ của chính `LyricOverlay` khỏi Windows GSMTC (ngăn video MV nhúng trong chế độ Video tự cướp luồng đồng bộ hoặc làm đứng lời khi thu nhỏ), đồng thời đánh thức vòng đồng bộ tức thì khi khôi phục/đổi kích thước cửa sổ và tự đồng bộ lại vị trí tua (`seekTo`) cho video nhúng.
  - Sửa lỗi bù intro MV SponsorBlock kéo lệch bài khớp thời lượng ở chế độ Video, tắt `Break Hold` giữ cứng nhầm giữa bài bản gốc chuẩn thời lượng, tự xả giữ khi tua, giữ tốc độ chuẩn `1.00x` cho bản Remix cắt đoạn (chờ Whisper khóa nhịp nhanh hơn) và tăng tần số kiểm chuẩn GSMTC (`800ms`, bám tức thì `150ms`).
- **Nâng cấp độ chính xác tìm kiếm lời đa ngôn ngữ:**
  - Tự tách bỏ tiền tố ngoặc tên anime/phim/chủ đề ở đầu tiêu đề (VD `(君の名は / Kimi no Na wa)`), lọc sạch ký tự nốt nhạc & emoji (`♪`, `♫`...), hỗ trợ đảo thứ tự tên nghệ sĩ Nhật/Hàn/Trung (`Kamishiraishi Mone` ↔ `Mone Kamishiraishi`), siết lọc chống nhận nhầm video meme lệch thời lượng và bổ sung cầu nối **Apple iTunes Japan (`country=JP`)** tự quy đổi Romaji sang tên chuẩn Nhật (VD `Nandemonaiya` → `なんでもないや — 上白石萌音`).
- **Tốc độ nhịp thủ công hỗ trợ số thập phân chính xác (`0.50x – 2.00x`):**
  - Thêm ô nhập số thập phân trực tiếp (hỗ trợ tối đa 3 chữ số như `0.75`, `.75`, `0,75`, `1.125`, mũi tên `↑`/`↓` chỉnh `±0.01`, nút đặt lại `1.00x`) đi kèm thanh kéo mịn `0.01`, áp dụng tức thì cho cả bài bản gốc lẫn bài Remix và tự lưu theo từng bài.
- **Điều khiển riêng âm lượng của nhạc (không giảm âm lượng tổng của máy):**
  - Chuyển thanh âm lượng và nút tắt tiếng sang điều chỉnh riêng phiên âm thanh của ứng dụng đang phát nhạc (`Chrome`, `Spotify`, `Edge`, `Firefox`, `VLC`...) qua Windows Core Audio (`IAudioSessionManager2` / `ISimpleAudioVolume`) hoặc trực tiếp trình phát Video nội bộ, giữ nguyên 100% âm lượng máy, Discord và game; hỗ trợ lăn chuột trực tiếp lên chip loa góc dưới phải để tăng/giảm nhanh `±5%`.

## v1.0.6
- **Nâng cấp mạnh mẽ động cơ tự tìm lời & tìm kiếm song ngữ (4 nguồn song song):**
  - Chạy đồng thời **ZingMP3 + LRCLIB + NetEase + KuGou** (`tokio::join!`) kết hợp chấm điểm 2 giả thuyết (`Tên bài - Ca sĩ` ↔ `Ca sĩ - Tên bài`), không phạt tên kênh YouTube upload lời (`7clouds`, kênh Vietsub/Lyrics...) và không loại nhầm lời Nhật/Hàn/Anh khi tiêu đề có chữ tiếng Việt (`[Vietsub + Lời dịch]`).
  - Tự động tách tên gốc CJK/Hàn/Nhật trong tiêu đề song ngữ (vd `[Vietsub] Dữ Thiên Tề - Chỉ Tiêm Tiếu || 新·与天齐 - 指尖笑`), bổ sung quy đổi phồn thể ↔ giản thể và **Cầu nối song ngữ tự động** cho cả tự tìm lẫn gõ tên tiếng Việt trong ô tìm kiếm thủ công.
  - Bổ sung tự tìm lại khi Chrome cập nhật thời lượng thật sau đổi bài và lọc sạch dòng credit đầu bài của KuGou.
- **Tối ưu tốc độ chạy lời & đồng bộ khớp sát với bài hát đang phát:**
  - Nâng cấp đồng hồ `PlaybackClock` sang hiệu chỉnh `slew` có giới hạn thời lượng (loại bỏ hoàn toàn dao động vượt ngưỡng giữa các nhịp đồng bộ 1.5 giây).
  - Khóa cứng tốc độ chuẩn `1.00x` cho các bài bản gốc / MV YouTube (không còn tự chuyển nhầm sang `slowed` / `speed_up` do MV có đoạn intro/outro dài hơn bản studio), chỉ điều chỉnh nhịp tự động khi có đủ mốc giọng hát đồng nhất hoặc bài là bản Remix/Speed Up/Slowed, và không gây lệch vĩnh viễn sau Break Hold.
  - Tách riêng độ trễ chuyển dòng sớm (`lookahead`) khỏi thời điểm quét chữ Karaoke, kết hợp nội suy `requestAnimationFrame` mượt theo tần số quét màn hình.
- **Màu Karaoke mới (sáng trắng dần từ trái qua phải):**
  - Câu hát trong lượt ở chế độ Karaoke chuyển sang **màu trắng tinh (`#ffffff`) lướt mượt từ trái sang phải** trên nền chữ xám mờ, rõ nét trên mọi hình nền.
- **Sửa mục `Sai lời?` & đồng bộ tức thì sau khi đổi lời:**
  - Mở `Sai lời?` tự động làm mới tối đa 8 ứng viên online (không còn bị rỗng hoặc kẹt vào cache ghim cũ), bổ sung nút **`Tìm lại / Bỏ ghim`** (đủ 8 ngôn ngữ), hủy ngay tác vụ nền cũ và nhảy tức thì tới đúng đoạn nhạc YouTube đang phát.
- **Thanh tiến trình cập nhật màu xanh dương nhạt:**
  - Hiển thị thanh loading màu xanh dương nhạt lấp đầy dần từ trái qua phải theo tiến độ tải byte thực tế (`MB / MB` + `%` + SHA-256) ngay khi người dùng bấm nút cập nhật ở cả tab Cài đặt và cửa sổ Bắt buộc cập nhật.

## v1.0.5
- **Giao diện co giãn thông minh khi thu gọn cửa sổ (không còn che khuất nút):**
  - Khi thu nhỏ chiều rộng cửa sổ xuống `≤ 550px`, toàn bộ cụm chức năng thanh trên (Lyric / Karaoke / Video, Sai lời?, Zoom -/+, Cài đặt, Khóa Ghost Mode, menu `⋯`) tự động gộp gọn vào một **nút menu 3 gạch (`≡`)** bên trái trong khi vẫn giữ nguyên 3 nút cửa sổ Thu nhỏ / Phóng to / Đóng luôn hiển thị đầy đủ; bấm `≡` sẽ mở bảng đầy đủ mọi tính năng có thanh cuộn mượt.
  - Khi thu nhỏ chiều rộng xuống `≤ 485px`, thanh âm lượng phía dưới tự động rút gọn chỉ còn **biểu tượng chiếc loa** gọn gàng; bấm vào biểu tượng loa sẽ bật bảng điều khiển âm thanh đầy đủ (thanh kéo âm lượng, tắt tiếng, chọn thiết bị đầu ra, % pin Bluetooth).
- **Tinh gọn thanh điều khiển phát nhạc:**
  - Xóa bỏ 2 nút tua `-10s` / `+10s`, giữ cụm 3 nút gọn đẹp `Trước / Phát-Dừng / Tiếp` và chống ngắt dòng chữ trên các chip trạng thái.
- **Cải thiện tách tên bài hát dạng `Tên bài - by Ca sĩ`:**
  - Nhận diện chuẩn định dạng `Orange - by 7!!` → bài hát `Orange`, ca sĩ `7!!` thay vì đảo ngược sang `by 7!! — Orange`.

## v1.0.4
- **Sửa triệt để lỗi ứng dụng tự tắt đột ngột sau ~10 phút nghe nhạc:**
  - Sửa lỗi vòng đời Windows COM (`ComGuard`) trước đó gọi `CoUninitialize()` kể cả khi `CoInitializeEx` trả `RPC_E_CHANGED_MODE` (gây hủy apartment COM của Tauri/WebView2 sau nhiều chu kỳ quét âm thanh 6.6 giây), đồng thời cách ly hoàn toàn quét thiết bị âm thanh & pin Bluetooth sang `spawn_blocking`.
  - Bỏ `panic = "abort"`, thay toàn bộ `partial_cmp().unwrap()` bằng `f64::total_cmp` chống sập khi driver âm thanh trả giá trị `NaN`, dùng `read_unaligned` kiểm tra biên an toàn trong luồng WASAPI Loopback, hủy đăng ký đầy đủ event token WinRT GSMTC khi đổi phiên trình duyệt, bọc tự phục hồi `catch_unwind` trên các luồng nền và tự ghi chẩn đoán vào `crash.log` nếu có ngoại lệ bất thường.
- **Sửa lỗi cửa sổ tự biến mất khi giữ `Alt + Tab` hoặc chuyển tab trên Windows 10/11:**
  - Bật thuộc tính `DWMWA_EXCLUDED_FROM_PEEK` ngăn Windows Aero Peek làm mờ/ẩn cửa sổ nổi khi giữ `Alt + Tab`.
  - Không ẩn khi đang giữ phím `Alt`/`Win`, loại trừ toàn bộ cửa sổ hệ thống chuyển tab (`XamlExplorerHostIslandWindow`, `MultitaskingViewFrame`, `TaskSwitcherWnd`...), loại trừ cửa sổ phóng to thông thường (`WS_THICKFRAME`), chỉ tự ẩn khi có ứng dụng toàn màn hình thật trên cùng màn hình và xác nhận 2 nhịp liên tiếp.

## v1.0.3
- **Sửa triệt để chế độ Karaoke (chạy sáng mượt từ trái qua phải theo nhịp hát):**
  - Khắc phục xung đột CSS `.has-subtitles` khiến chữ Karaoke bị phủ trắng toàn dòng khi bài hát có phụ đề dịch, đồng thời cập nhật ngay hiệu ứng Karaoke tức thì khi chuyển từ `Lyric` / `Video` sang `Karaoke` giữa bài.
  - Nâng cấp tô Karaoke 60 FPS liên tục từng từ/âm tiết từ trái qua phải (`.k-tok`) theo đúng tốc độ hát (`playback_rate` × `tempo_scale`), tự cắt đuôi lặng khi khoảng trống giữa các câu dài và chạy mượt cả trên câu dài xuống 2 dòng.
- **Sửa triệt để lệch thời gian & tốc độ bài hát cắt intro / khác thời lượng (như `Cry for me - Michita ft 愛海`):**
  - Không còn loại bỏ bản LRC có timestamp thật của bản album dài hơn để rơi về bản `Plain` giả lập (4.2 giây/câu); tự động giữ LRC đồng bộ thật với tốc độ chuẩn `1.00x`, ước lượng bù đoạn intro bị cắt và cho phép Whisper căn khóa chính xác tới ±0.1s trong phạm vi tới 75 giây.
- **Bắt buộc cập nhật tự động khi có bản GitHub Release mới:**
  - Tự kiểm tra bản phát hành mới ngay sau khi mở app và mỗi 3 phút bằng `ETag` (`304 Not Modified`, không tốn giới hạn API).
  - Khi phát hiện bản mới, các phiên bản cũ đang chạy sẽ tự động dừng chế độ lời, tắt Ghost Mode / thoát chế độ Pill thu gọn, bật lên màn hình **Bắt buộc cập nhật phiên bản mới** (không thể bỏ qua) hỗ trợ tải tự động, xác thực `SHA-256`, thay file an toàn và khởi động lại ngay vào bản mới.

## v1.0.2
- **Sửa triệt để lỗi kẹt `Break Hold` / `... (Nhạc dạo đầu) ...` trên nhạc Ballad & Acoustic:**
  - Nâng cấp bộ nhận diện giọng hát WASAPI (VAD) thích ứng theo mức âm lượng (`vocal_rms > 0.0042` kết hợp tỷ lệ formant giọng/bass) giúp nhả `Break Hold` ngay khi ca sĩ vào câu đầu ở các bài ballad dịu nhẹ, đồng thời vẫn giữ chính xác `BEAT-ONLY` trên nhạc Remix / EDM / kick nặng.
  - Tự động tra **SponsorBlock intro MV** ngay khi tìm được `video_id` YouTube để bù đoạn nhạc dạo đầu của MV chính xác đến từng giây.
- **Sửa triệt để lỗi khung Video tải mãi không hiện MV YouTube:**
  - Bổ sung tìm nhanh `video_id` YouTube thuần Rust (<1 giây), tự kích hoạt `--js-runtimes node` cho `yt-dlp.exe` và ưu tiên luồng **HLS `.m3u8` H.264 (`480p`/`720p`, HTTP 200/206 không bị 403)** phát mượt qua `hls.js`.
  - Thêm tầng dự phòng **YouTube Embed (`youtube-nocookie.com/embed`)** tắt tiếng tự đồng bộ, đảm bảo khung Video phát MV mượt ngay cả trên máy không cài sẵn `yt-dlp.exe` hay Node.js.
- **Tích hợp sẵn Cloudflare Worker Shared AI Proxy + KV Cache dùng chung:**
  - Gắn sẵn URL proxy mặc định `https://lyricoverlay-proxy.lyricoverlay-qn.workers.dev` để mọi người dùng phổ thông mở app lên là có ngay **dịch ngữ cảnh AI (`qwen/qwen3.8-27b`) + phiên âm + nhận diện bài hát AcoustID** mà không cần tự nhập API Key.

## v1.0.1
- **Cloudflare Worker Proxy + Cache dùng chung cho người dùng phổ thông:**
  - Bổ sung mã nguồn hoàn chỉnh `cloudflare-worker/` (Cloudflare Workers + KV Cache dùng chung + giới hạn chống spam theo IP) cho phép người dùng cuối sử dụng dịch lời AI (Groq) và nhận diện âm thanh (AcoustID) **mà không cần tự tạo hay nhập API Key**.
  - Cập nhật chuỗi dịch thông minh 4 tầng: Cache đĩa cục bộ → Cloudflare Shared Proxy → Groq trực tiếp dùng model mới **`qwen/qwen3.8-27b`** (`openai/gpt-oss-120b` / `openai/gpt-oss-20b` + tự động dò model hoạt động nếu Groq đổi tên model) → Bộ dịch miễn phí không cần Key đa nguồn (`Google gtx` → `Google dict-chrome-ex` → `MyMemory`).
- **Giao diện hiển thị lời dịch + phiên âm kiểu phụ đề MV rõ đẹp:**
  - Hiển thị lời gốc và phiên âm (Romaji/Pinyin) gắn sát nhau phía trên, khoảng thoáng sạch sẽ ở giữa, và câu dịch nổi bật sắc nét phía dưới (không chồng lấn dòng trước/sau).
  - Sửa lỗi nút Phát/Tạm dừng hiện đồng thời cả 2 biểu tượng và xóa nút `>>` thừa ở ngoài cùng bên phải thanh điều khiển dưới.
- **Sửa lỗi chế độ Video hiển thị nhầm ảnh cửa sổ app khác:**
  - Chặn ảnh chụp tab trình duyệt từ GSMTC; khi mở chế độ `Video` với nhạc từ Chrome/Edge/Spotify, tự động tìm và phát trực tiếp **video MV YouTube thật (tắt tiếng, đồng bộ thời gian & tốc độ phát)** ngay trong khung video.
- **Tốc độ lời tự động thích ứng theo bài hát:**
  - Nâng cấp căn nhịp Whisper kích hoạt đúng lúc có giọng hát (2 chặng) để tự tính chuẩn độ lệch vào lời và tự khóa tốc độ bài hát (kể cả Speed Up / Slowed / Remix không ghi rõ trong tiêu đề) kết hợp điều chỉnh tốc độ hiệu ứng lướt chữ mượt theo nhịp bài.

## v1.0.0-Rust
- **Viết lại toàn diện bằng Rust + Tauri v2 (`LyricOverlay.exe`):**
  - Chuyển toàn bộ lõi từ Python/PyQt6 sang **Rust native + WebView2 (Tauri v2)** — loại bỏ hoàn toàn lỗi `Failed to load Python DLL`, giảm mạnh bộ nhớ và khởi động tức thì, file thực thi gọn nhẹ.
  - **Giao diện tối giản, dịu mắt khi làm việc**: nền kính mờ thật **Windows DWM Acrylic** (`SetWindowCompositionAttribute`), tông màu tối dịu không chói mắt, không rối nút; hiệu ứng chuyển dòng lời mượt **60 FPS** bằng GPU CSS `transform` (lời cũ thu nhỏ và lướt lên, lời mới lướt lên tâm điểm và phóng to, lời sắp tới giữ nguyên kích thước thường và màu dịu chờ tới lượt).
  - Giữ đầy đủ chế độ **Lyric | Karaoke | Video**, **Pill / Dock (~48px dán mép trên/dưới)**, **3 preset (Minimal / Standard / Full)**, thanh phát nhạc & chip âm lượng/Bluetooth luôn hiện (trừ khi bật Pill), cụm nút **Thu nhỏ / Phóng to / Đóng** ngay cạnh menu `⋯`, và **8 ngôn ngữ giao diện** (`vi`, `en`, `ja`, `zh`, `ko`, `th`, `es`, `fr`).
- **Trí tuệ nhận diện bài hát, đồng bộ nhịp & dịch lời ngữ cảnh:**
  - **Nhận diện âm thanh gốc thuần Rust (`rusty-chromaprint` + AcoustID)** trực tiếp từ luồng **Windows WASAPI Loopback** (không cần micro hay `fpcalc.exe` ngoài) để tự truy ra chính xác bài gốc khi tiêu đề mơ hồ hoặc là bản Remix.
  - **Hỗ trợ Whisper ngoại tuyến (`whisper-cli.exe` + `ggml-base.bin`)** kết hợp dự phòng Groq Whisper (`whisper-large-v3-turbo`) để nghe các câu hát đầu, tự nhận bài gốc và căn mốc nhịp Remix / Speed-Up / Slowed chính xác.
  - **Dịch ngữ cảnh trọn bài bằng Groq LLM (`llama-3.3-70b-versatile`)** kèm phiên âm Romaji/Pinyin đồng nhất điệp khúc và lưu cache vĩnh viễn trên đĩa (tự chuyển về Google Translate nếu chưa cấu hình API key).
  - **Đồng bộ Windows GSMTC hướng sự kiện (Event-driven)** bù `LastUpdatedTime`, đồng hồ nội bộ `PlaybackClock` hiệu chỉnh trượt mượt (`slew < 200ms`), giữ trạng thái `... (Nhạc đệm) ...` trước đoạn rap bằng DSP 3 dải tần WASAPI, tự trả về `1.00x` khi nghe bản gốc, và dừng toàn bộ luồng thu âm / vòng vẽ (0% CPU) khi tạm dừng hoặc thu nhỏ.
  - **Bộ cập nhật GitHub Releases nhẹ nhàng**: kiểm tra theo chu kỳ 45 phút bằng `ETag`/`If-None-Match`, xác thực toàn vẹn `SHA-256` qua `SHA256SUMS.txt`, hỗ trợ áp dụng khi thoát hoặc khởi động lại ngay bằng rename-swap an toàn trên Windows.

## v1.3.2
- **Đồng bộ lời siêu mượt & chính xác tuyệt đối (Phase 1):**
  - Chuyển bộ lắng nghe Windows GSMTC sang hướng sự kiện (`TimelinePropertiesChanged`, `PlaybackInfoChanged`, `MediaPropertiesChanged`, `CurrentSessionChanged`), chỉ hiệu chỉnh chậm 1.5 giây và bù chuẩn độ tuổi `LastUpdatedTime` theo tốc độ phát (`playback_rate`).
  - Dùng đồng hồ nội bộ `PlaybackClock` hiệu chỉnh trượt mượt (`slew`) khi lệch dưới 200ms và nhảy tức thì khi tua/chuyển bài; tìm dòng bằng thuật toán tìm kiếm nhị phân `bisect` kèm **chuyển dòng sớm (`lookahead` 120ms, tuỳ chỉnh trong Cài đặt)**.
  - Lưu **bù trễ riêng cho từng thiết bị âm thanh** (loa máy tính, tai nghe Bluetooth...) trong `config.json`.
  - Hỗ trợ chỉnh lệch lời từng bài `±50ms` bằng phím tắt toàn cục chống trùng phím máy/Chrome (**`Ctrl+Alt+Shift+Trái/Phải`**, **`Ctrl+Alt+Shift+Xuống`** để đặt lại 0ms, có thể bật/tắt hoàn toàn trong Cài đặt để chỉ dùng chuột) kèm thông báo thoáng qua trên overlay.
  - Thêm bảng **Debug đồng bộ** (`Ctrl+Shift+D`) hiển thị vị trí GSMTC thô, đồng hồ nội bộ, độ lệch, tuổi `LastUpdatedTime`, tốc độ phát, trạng thái Remix/BPM/Giọng hát và tổng offset đang áp dụng; tự dừng timer vẽ khi tạm dừng/không phát nhạc để tiết kiệm CPU.
- **Tự động nhận diện Remix / Speed-Up / Slowed & Bắt nhịp giọng hát thời gian thực (WASAPI):**
  - Tự động phân loại bài đang phát là **Remix / Vinahouse / Cukak / Speed-Up / Nightcore / Slowed** hay **Bản gốc** qua tên bài, kênh, metadata và phân tích BPM trực tiếp từ âm thanh hệ thống (**Windows WASAPI Loopback**, không cần microphone hay phần mềm ngoài).
  - Khi nghe bản **Remix / Speed-Up / Slowed**, tự động lấy lời **bản chuẩn (bản gốc)** có timestamp đầy đủ và phối tốc độ trôi lời (`tempo_scale`) khớp nhịp; khi chuyển sang **bài gốc**, tự động trả về nhịp chuẩn `1.00x`. Hỗ trợ học tự động tốc độ Remix sau 2 lần bấm `Câu Trước / Câu Tiếp` và menu **`⋯ → Nhịp & Remix`** để tinh chỉnh hoặc chuyển chế độ tức thì.
  - **Chống chạy trước lời qua đoạn nhạc đệm trước Rap & nhạc dạo đầu**: tự nhận diện khoảng nhạc đệm trước đoạn rap / điệp khúc và lắng nghe trực tiếp âm thanh phát ra để giữ trạng thái `... (Nhạc đệm) ...` cho đến đúng khoảnh khắc ca sĩ/rapper vào lời rồi khóa nhịp toàn bộ đoạn rap.
  - **Nhận diện bài gốc từ lời nhạc đầu & mô tả video**: khi tiêu đề video Remix quá chung chung hoặc không có tên bài gốc, tự trích xuất lời hát mở đầu (phụ đề YouTube) và phần mô tả gốc để truy ngược ra đúng bài chuẩn kèm mốc khớp nhịp.
- **Hiệu ứng chuyển dòng lời mượt 60 FPS kiểu Apple Music:**
  - Khi chuyển lời, **lời cũ** mượt mà thu nhỏ về kích thước thường, dịu màu và lướt lên trên; **lời mới** lướt lên vào tâm điểm, phóng to và sáng rõ màu nổi bật; **lời sắp tới** lướt lên đều theo nhịp nhưng giữ nguyên kích thước thường và màu dịu chờ tới lượt (hỗ trợ mượt cả chế độ Video, Lyric, Karaoke và Pill/Dock).
- **Nhận diện lời chính xác & chống ghép nhầm tuyệt đối (Phase 2):**
  - Chống race condition khi chuyển bài liên tục bằng debounce 400ms và `generation ID` (`TrackGenerationTracker`) — chuyển bài liên tiếp 10 lần không bao giờ hiện lời của bài trước.
  - Nâng cấp bộ tách tiêu đề có cấu trúc (hỗ trợ YouTube dạng `"Tên bài | Ca sĩ ft ... | OFFICIAL MV - Tên hãng"`, loại bỏ nhãn hãng đĩa, ưu tiên trường `track`/`artist`/`album` từ `yt-dlp`) kết hợp so khớp mờ Unicode (`rapidfuzz`, bỏ dấu tiếng Việt, chuyển Hán phồn/giản `OpenCC`) và đối chiếu nghiêm ngặt thời lượng (`LRCLIB /api/get?duration=...`, kiểm tra timestamp dòng cuối).
  - Bỏ qua quảng cáo YouTube và nội dung không phải nhạc; cache theo khóa ổn định (`video_id` hoặc `track+artist+duration`) hỗ trợ **ghim cố định** kết quả đã chọn.
  - Thêm ngưỡng tin cậy và hộp thoại **"Sai lời?"** cho phép chọn nhanh trong tối đa **5 ứng viên** (kèm nguồn, độ lệch thời lượng, xem trước lời) rồi ghim vào cache.
  - Chế độ Karaoke tự dùng tô từng từ chuẩn cho Enhanced LRC có timestamp từng từ và chuyển sang tô gradient ngang mượt mà theo dòng với LRC thường.
- **Giao diện tối giản hiện đại, nền mờ Acrylic thật & Ghost Mode (Phase 3):**
  - Mặc định chỉ hiện lời bài hát; thanh công cụ và điều khiển **fade-in khi rê chuột** và tự ẩn sau ~2 giây không tương tác (có tuỳ chọn **Luôn hiện** trong Cài đặt), giữ nguyên vị trí dòng lời không bị nhảy dọc.
  - **Nền mờ thật Windows DWM Acrylic** (`SetWindowCompositionAttribute`) kèm lớp phủ tối tuỳ chỉnh 50–65% và viền/bóng chữ sắc nét giúp lời đọc rõ trên cả nền sáng lẫn nền nhiều chữ.
  - **Ghost Mode (xuyên chuột khi khóa vị trí)** dùng `WS_EX_TRANSPARENT` kèm phím tắt toàn cục **`Ctrl+Alt+Shift+G`** và nút mở khóa ở **Khay hệ thống (System Tray)**; tự động ẩn overlay khi ứng dụng khác chạy toàn màn hình.
  - Gọn hóa thanh trên (bộ chuyển chế độ **Lyric | Karaoke | Video** bên trái; nút **Thu nhỏ / Phóng to chữ** ở chế độ Lyric, Cài đặt, Khóa, menu **`⋯`** cùng cụm nút **Thu nhỏ / Phóng to toàn màn hình / Đóng ứng dụng** ngay bên cạnh) và thanh dưới (cụm nút phát nhạc **`-10s` / Trước / Phát-Dừng / Sau / `+10s` / Bài tiếp** cùng chip **Âm lượng + Thiết bị phát + Pin Bluetooth** luôn hiển thị rõ ràng ở mọi chế độ và chỉ ẩn khi bật chế độ **Pill / Dock**, chuyển số phiên bản vào **Cài đặt → Giới thiệu**, thêm **thanh tua mỏng ~2px** ở mép dưới).
  - Làm sạch tiêu đề 1 dòng `"Tên bài — Ca sĩ"` tự cuộn ngang mượt khi dài; hỗ trợ **Phóng to / Thu nhỏ toàn màn hình (F11 / nháy đúp thanh trên)** cho cả 3 chế độ (kể cả tab Lyric thu gọn), chế độ **Pill / Dock (~48px dán mép trên/dưới)** tích hợp thanh mini hover-reveal gồm **Zoom -/+, `⋯`, Thu nhỏ, Mở rộng cửa sổ, Đóng** cùng kéo mép trái/phải đổi chiều rộng & nháy đúp để mở rộng lại, và **3 preset giao diện** (**Minimal**, **Standard**, **Full**), hỗ trợ đủ 8 ngôn ngữ.
- **Ổn định, tiết kiệm tài nguyên & tiện ích hệ thống (Phase 4):**
  - Tối ưu kiểm tra cập nhật sang chu kỳ **45 phút** (30–60 phút) dùng **`ETag` / `If-None-Match`** (HTTP `304 Not Modified`, không chạm giới hạn GitHub API), **xác thực mã toàn vẹn SHA-256** theo `SHA256SUMS.txt` kèm cơ chế đổi tên an toàn nguyên bản Windows; thay hộp thoại chặn bắt buộc bằng thông báo mềm cho phép **Cập nhật ngay**, **Áp dụng khi thoát**, hoặc **Để sau** (và nút kiểm tra thủ công trong **Cài đặt → Giới thiệu**).
  - Thêm tuỳ chọn **Khởi động cùng Windows** (`HKCU\...\Run`, không cần quyền Admin), **nhớ vị trí & kích thước theo từng màn hình** tự kẹp an toàn trong khung màn hình, và bật **Per-Monitor DPI v2** (cả manifest lẫn runtime) hiển thị sắc nét giữa các màn hình khác tỷ lệ phóng to.
  - Giảm mạnh tài nguyên khi ẩn/thu gọn xuống khay hệ thống (dừng hẳn timer vẽ, tạm dừng giải mã video & quét Bluetooth) và hạ tần số vẽ khi ở chế độ Pill / Dock.

## v1.3.1
- **Chấm dứt triệt để lỗi nhận nhầm lời sang bài khác sai nghệ sĩ (ví dụ `Hằng ssi - LETTING GO` bị hiện lời tiếng Anh của `Hollow Front`):**
  - Nâng cấp `_is_wrong_artist_mismatch` chặn triệt để mọi kết quả sai nghệ sĩ trên cả hệ chữ Latin/Việt/Anh lẫn CJK (đồng bộ kiểm tra cho cả ZingMP3, LRCLIB, NetEase và tự xóa cache cũ ghép nhầm), đồng thời hỗ trợ chuẩn tên nghệ sĩ 2 ký tự (`Vũ.`, `IU`, `CL`...) và giữ nguyên hỗ trợ phiên âm Latin/CJK (`米津玄師` ↔ `Kenshi Yonezu`).
  - Tự động khôi phục tiêu đề YouTube gốc chưa bị YouTube tự dịch sang tiếng Anh qua `oEmbed` và `lang=vi` (ví dụ khôi phục `Hằng ssi - LETTING GO` → `Hằng ssi - NHẸ BUÔNG | Official Music Video`) rồi tự động lấy đúng lời chuẩn tiếng Việt (`Nhẹ Buông - Hằng ssi`) cho cả chế độ Playlist lẫn trình duyệt.
- **Tối ưu trải nghiệm Playlist YouTube:**
  - Sau khi thêm hoặc cập nhật xong Playlist từ link YouTube, cửa sổ dán Playlist tự động ẩn đi gọn gàng.
  - Tự động hiển thị **nút bấm mang tên Playlist** ngay bên dưới phần tên bài hát trên cửa sổ nổi; bấm vào nút này sẽ mở lại nhanh danh sách Playlist.

## v1.3.0
- **Tính năng mới: Thêm & Phát Playlist YouTube trực tiếp từ link Playlist YouTube:**
  - Thêm nút **Playlist** ngay trên thanh công cụ cửa sổ nổi (và tự nhận diện link playlist nếu dán trong hộp thoại Tìm kiếm), giao diện kính mờ đồng bộ nền ảnh bìa/video của ứng dụng.
  - Hỗ trợ nhập không giới hạn nhiều Playlist từ link `youtube.com/playlist?list=...`, `music.youtube.com/playlist?list=...`, hoặc link bài hát có kèm `&list=...`; tải ngầm siêu nhanh không gây giật lời/video đang chạy và tự lưu vào `playlists.json` cạnh ứng dụng.
  - **Phát nhạc trực tiếp có tiếng + Video MV + đồng bộ lời 0ms ngay trong LyricNow** (không cần mở tab trình duyệt), hỗ trợ tìm nhanh bài trong playlist, Trộn bài (Shuffle), Lặp danh sách / Lặp 1 bài, tự động chuyển bài tiếp theo, tua `-10s/+10s`, và nút **Dừng Playlist** để quay lại bắt sóng Chrome/Edge/Spotify tức thì.
  - Nâng cấp ưu tiên luồng phát HLS (`m3u8` AAC & H.264) giúp phát âm thanh và video MV ổn định, không gặp lỗi `403 Forbidden`.

## v1.2.2
- **Sửa triệt để lỗi ghép nhầm bài nhạc Nhật/Hàn/Trung sang bài khác có lời tiếng Anh (ví dụ `小野大輔 - ドラマティック` bị nhận nhầm sang `ラブ・ドラマティック` / `"Love is War"`):**
  - Siết chặt thuật toán đối chiếu tên bài CJK/Kana/Hangul trong `is_valid_match` (từ chối ghép 1 phần tên bài thiếu từ đầu như `ラブ・ドラマティック` ↔ `ドラマティック`), tự động loại bỏ các bản `Off Vocal` / `Instrumental` / `翻自` (cover) và chặn kết quả sai nghệ sĩ.
  - Nâng cấp NetEase với xếp hạng đầy đủ theo nghệ sĩ + thời lượng bài hát và đối chiếu chéo LRCLIB ↔ NetEase cho nhạc quốc tế; tự động xóa và tải lại các bản cache ghép nhầm từ phiên bản cũ.
- **Chấm dứt tình trạng kẹt đứng im ở đoạn dạo đầu hoặc kẹt cứng 1 dòng lời:**
  - Sửa vòng kiểm tra mở khóa kéo cửa sổ (`_verify_move_resize_still_active`) lặp lại liên tục đến khi thả chuột để `sync_timer` không bao giờ bị dừng vĩnh viễn sau khi di chuyển tab/cửa sổ lâu hơn `220ms`.
  - Sửa lỗi cộng dồn thời gian tạm dừng khi phát tiếp trong `media_listener.py` (không còn nhảy cóc xuống cuối bài rồi đứng im).

## v1.2.1
- **Chấm dứt độ trễ làm lời bài hát chạy chậm hơn YouTube:**
  - Neo mốc thời gian phát bằng `time.monotonic()` ngay tại vi giây đọc đồng hồ GSMTC (`MediaState.captured_at`), loại bỏ hoàn toàn độ trễ `150ms–450ms` bị mất do chu kỳ đọc ảnh bìa và hàng đợi tín hiệu giữa các luồng.
  - Sửa lỗi nhận diện nhầm trạng thái `0:00` khi mở app giữa chừng hoặc chuyển bài khiến `stale_upd_time` khóa cứng mốc thời gian làm lời chạy chậm hơn YouTube vài giây suốt cả bài.
  - Bỏ độ lùi nhân tạo `-0.45s` / `-0.22s` (do Chrome/Edge đã tự bù sẵn độ trễ bộ đệm âm thanh WASAPI/Bluetooth trong đồng hồ phát), tăng tần số cập nhật đồng bộ lời lên `33ms` (`25ms` ở Karaoke) và siết ngưỡng lệch video nhúng còn `0.9s`.
  - Giới hạn mức bù intro MV YouTube theo đúng phần chênh lệch thời lượng thực tế `(video_duration - source_duration)` để không bao giờ đẩy lời bị trễ quá đà sau ca sĩ.

## v1.2.0
- **Kéo di chuyển cửa sổ mượt tuyệt đối — hết hẳn giật lag và giựt lùi trên Windows:** Chặn hoàn toàn xung đột `UpdateLayeredWindow` của Qt với Windows DWM trong lúc kéo/đổi cỡ cửa sổ (`WM_ENTERSIZEMOVE` / `WM_EXITSIZEMOVE`) bằng cách tạm dừng vẽ lại khung video/lyric và hoãn ghi QSS trong suốt thao tác kéo rồi khôi phục tức thì khi thả chuột.
- **Đồng bộ lời bài hát chính xác tuyệt đối — hết chạy nhanh hơn 1–2 câu và hết chạy lời trước khi video hát:**
  - Tự động nhận diện đoạn intro không lời của MV YouTube (qua dữ liệu `SponsorBlock music_offtopic`) để giữ màn hình ở trạng thái `Nhạc dạo đầu` đúng đến giây ca sĩ bắt đầu hát trên MV (không bị chạy trước khi nhạc vào).
  - Bù độ trễ đường truyền âm thanh trình duyệt + Windows WASAPI / tai nghe Bluetooth (`0.45s` với Bluetooth, `0.22s` với loa máy tính) giúp chữ sáng và đổi câu khớp chính xác với âm thanh thực tế tới tai.
  - Hỗ trợ thẻ chuẩn LRC `[offset:±ms]`, tự lọc các dòng credit/tiêu đề ở đầu file LRC (`Bài hát:`, `Ca sĩ:`, `作词:`, `作曲:`...) và chặn lỗi đồng hồ YouTube chạy trước khi video mới còn đang đệm ở `0:00`.

## v1.1.9
- **Tìm kiếm lời bài hát bất đồng bộ 100% — hết delay/đứng lyric và video khi mở tìm kiếm:** Chuyển toàn bộ thao tác tìm lời trực tuyến, phân tích link YouTube và tải xem trước LRC sang các luồng nền (`_OnlineSearchWorker`, `_YouTubeSearchWorker`, `_RemoteLrcWorker`) kết hợp mở hộp thoại Tìm kiếm không khóa cửa sổ chính, giúp nhạc, video và lời Karaoke tiếp tục chạy mượt 60 FPS không hề giật lag.
- **Giao diện Cài đặt đồng bộ nền mờ & màu sắc thích ứng giống hệt cửa sổ ứng dụng:** Bảng Cài đặt (`SettingsDialog`) hiển thị cùng nền mờ từ ảnh/video bài hát đang phát kèm thẻ kính mờ trong suốt và màu nhấn thích ứng (`accent_hex`), đồng thời tự động chuyển nền theo thời gian thực nếu bài hát đổi trong lúc đang mở Cài đặt.
- **Thêm 2 nút tua video/bài hát 10 giây (`-10s`, `+10s`) và nút chuyển video/bài hát tiếp theo (`Bài Tiếp`):** Gửi lệnh điều khiển bất đồng bộ qua Windows GSMTC (`try_change_playback_position_async` / `try_skip_next_async`) kèm đồng bộ tức thì cho video và lời bài hát trong app, tự động thu gọn thông minh khi cửa sổ Mode 2 hẹp và hỗ trợ đầy đủ 8 ngôn ngữ.

## v1.1.8
- **Nhận diện chính xác tai nghe Trái / Phải đang đeo trên Apple AirPods (`AirPods 2` / `AirPods Pro`):** Nâng cấp bộ giải mã Apple Proximity Pairing theo đúng chuẩn 27 byte (`CAPod` / `AirPodsDesktop`), đọc chính xác cảm biến đeo tai (`in_ear`) cùng cờ đổi chiều khi tai còn lại nằm trong hộp sạc (`bit 6` XOR) và ưu tiên gói tin từ bên tai đang đeo — sửa triệt để tình trạng đeo tai bên **Phải** nhưng bị hiển thị thành **Trái**.
- **Gộp trọn vẹn toàn bộ bản sửa ổn định từ v1.1.7:** Không còn cửa sổ lỗi `Failed to load Python DLL ...\_MEIxxxx\python311.dll` khi tự khởi động lại sau update, không kẹt con trỏ/dừng video khi đóng bảng chọn thiết bị loa/tai nghe, và lọc ổn định % pin Bluetooth hết nhảy 90%–60%–50%–90%.

## v1.1.7
- **Chấm dứt hoàn toàn lỗi `Failed to load Python DLL ...\_MEIxxxx\python311.dll` sau khi tự cập nhật:** Dọn sạch toàn bộ biến môi trường cũ của PyInstaller/Qt (`_PYI_*`, `_MEIPASS*`, đường dẫn `_MEI` trong `PATH`) kèm `PYINSTALLER_RESET_ENVIRONMENT=1` và tách nhóm tiến trình sạch khi khởi chạy bản mới; đồng thời sửa lỗi đóng gói manifest trên GitHub Actions (`manifestVersion="1.0"`) để bản release Windows luôn build chuẩn xác.
- **Sửa triệt để lỗi treo con trỏ chuột & dừng video/âm thanh sau khi đóng bảng chọn thiết bị loa/tai nghe:**
  - Chuyển bảng chọn loa (`AudioOutputPopup`) khỏi cơ chế `Qt.WindowType.Popup` chiếm chuột mức hệ điều hành sang cửa sổ trượt mượt `Tool` + làm mờ trực tiếp bằng painter (không gọi `setWindowOpacity` gây lỗi lớp trong suốt trên Windows) và kích hoạt mở bảng khi nhả chuột (`mouseReleaseEvent`).
  - Nuốt gọn cú click ra ngoài để đóng bảng chọn mà không làm bấm nhầm vào khung video gây dừng nhạc, đồng thời giữ con trỏ dạng bấm (`PointingHandCursor`) và mọi nút hoạt động bình thường ngay lập tức.
  - Thu hẹp vùng bấm tạm dừng video chỉ trong đúng khung hình 16:9 của video.
- **Ổn định hiển thị % pin tai nghe Bluetooth (hết nhảy bất thường 90% → 60% → 50% → 90%):**
  - Sửa bộ giải mã Google Fast Pair BLE theo đúng chuẩn khung TLV (`i += 1 + field_len`) để không đọc nhầm byte ngẫu nhiên làm % pin giả, và chỉ nhận gói BLE khớp đúng địa chỉ MAC hoặc tên tai nghe đang kết nối.
  - Thêm bộ lọc chống nhiễu nhảy vọt (`_BatteryValueFilter`): cập nhật ngay bước pin bình thường (`<= 10%`), còn các bước nhảy bất thường (`> 10%`) phải ổn định qua 3 chu kỳ liên tiếp mới cập nhật.

## v1.1.6
- **Kiểm tra cập nhật trực tiếp mỗi 60 giây khi app đang chạy:** Dùng cơ chế kiểm tra chuyển hướng nhẹ không bị giới hạn GitHub API; ngay khi bản phát hành mới sẵn sàng, ứng dụng đang mở sẽ lập tức đóng cửa sổ cũ (kể cả hộp thoại phụ) và bật ngay bảng yêu cầu cập nhật lên trên cùng.
- **Giảm tối đa báo nhầm của Windows Defender / Antivirus:**
  - Tắt nén **UPX** (`upx=False`) trong `LyricNow.spec` (nguyên nhân chính gây báo nhầm nhận diện heuristic trên file đóng gói PyInstaller).
  - Nhúng đầy đủ thông tin tệp Windows PE (`version_info.txt`: tên sản phẩm, mô tả, phiên bản) và Manifest `asInvoker` chuẩn Windows 10/11 (`LyricNow.manifest`).
  - Thay cơ chế tự cập nhật bằng tệp `.bat` ẩn / `cmd.exe` sang cơ chế đổi tên trực tiếp nguyên bản của Windows NTFS (`LyricNow.exe` -> `LyricNow.exe.old`) và tự dọn tệp cũ ở lần chạy tiếp theo, kèm mã kiểm tra toàn vẹn `SHA256SUMS.txt` trên GitHub Release.

## v1.1.5
- **Sửa triệt để lỗi ứng dụng tự thoát đột ngột sau một thời gian chạy:** Tắt chế độ tự thoát ngầm khi đóng popup/hộp thoại (`setQuitOnLastWindowClosed(False)`), khắc phục race condition hủy `QThread` khi chuyển bài/tải video/dịch lời, dừng sạch animation khi đóng bảng chọn loa, và bổ sung lớp bảo vệ lỗi toàn cục (`lyricnow_error.log`) giúp app chạy bền bỉ không bị văng bất ngờ.
- **Tải lời & dịch lời siêu tốc không còn đứng hình hay delay tới cuối bài:** Chuyển toàn bộ quá trình tìm lời bài hát sang luồng nền (`LyricFetchWorker`) để giao diện luôn mượt 60 FPS; nâng cấp bộ dịch truyền phát từng đoạn (`partial_translated`) ưu tiên dịch ngay câu đang hát trước (< 0.5 giây) kèm xử lý song song và giữ kết nối HTTP Keep-Alive.
- **Bảo vệ độ lệch thời gian (`sync_offset`) khi đổi ngôn ngữ / mở Cài đặt:** Mở rộng dải offset trong Cài đặt (`-120s` đến `+120s`), không ghi đè mất độ lệch của bài hát đang nghe khi chỉ đổi ngôn ngữ ứng dụng hoặc ngôn ngữ dịch, và chặn lưu các giá trị offset lệch quá đà vào cache.

## v1.1.4
- **Chuyển nhanh thiết bị phát âm thanh (Loa máy tính / Tai nghe Bluetooth) bằng menu trượt lên:** Nhấn trực tiếp vào thanh pin tai nghe ở góc dưới bên trái để trượt lên danh sách toàn bộ loa/tai nghe đang hoạt động trên Windows, cho phép chuyển đổi tức thì giữa loa Bluetooth và loa hệ thống máy tính mà không cần bật/tắt Bluetooth; thanh âm lượng cũng tự động đồng bộ ngay theo thiết bị vừa chọn.

## v1.1.3
- **Sửa triệt để lỗi nhận sai lời & dịch sai ngôn ngữ (VD: nhạc Nhật/Hàn/Trung bị nhận nhầm sang bản Tiếng Anh trùng tên):** Khóa ưu tiên khớp ca sĩ (từ cả tên kênh lẫn tên video YouTube như `Michita ft 愛海`) và kiểm tra tương thích hệ chữ trước khi so thời lượng, tự động làm mới cache cũ bị khớp sai ca sĩ.
- **Khóa đúng video YouTube khi bật/tắt nút `Video` trong Mode Karaoke:** Chấm điểm chọn chính xác video đang phát theo tiêu đề + tên kênh + thời lượng, khóa `video_id` và lưu đệm luồng phát để khi bật/tắt `Video` trong Mode 3 luôn giữ nguyên đúng video đó mà không tự tìm sang video khác.
- **Bổ sung Ngôn ngữ ứng dụng (App Language) trong Cài đặt:** Hỗ trợ chuyển đổi trực tiếp giao diện ứng dụng sang **Tiếng Việt, English, 日本語 (Tiếng Nhật), 中文 (Tiếng Trung), 한국어 (Tiếng Hàn), ภาษาไทย, Español, Français** và mở rộng thêm các ngôn ngữ đích khi dịch lời bài hát.

## v1.1.2
- **Hiển thị tên bài hát thông minh & tự di chuyển mượt mà:** Khi có khung **Video** (Mode 1 hoặc Mode 3 bật Video), tên bài hát tự động hiển thị căn giữa ngay bên dưới khung video; khi chuyển sang chế độ chỉ có lời (**Mode 2 Lyric** hoặc **Mode 3 tắt Video**), tên bài hát tự trượt mượt lên đầu cửa sổ ở chính giữa (`Center`) còn phần lời nhạc nằm gọn phía dưới.
- **Kiểm tra & bắt buộc cập nhật khi có phiên bản mới:** Ứng dụng tự động kiểm tra bản phát hành mới nhất từ GitHub; nếu đang chạy phiên bản cũ sẽ hiển thị thông báo bắt buộc cập nhật (kèm danh sách thay đổi và nút tải/cập nhật tự động 1 chạm) thay vì cho dùng tiếp bản cũ.

## v1.1.1
- **Nút chọn chế độ dạng menu thả xuống (Dropdown):** Gộp nút chọn chế độ thành 1 ô gọn đẹp có mũi tên chỉ xuống bên phải, bấm vào sẽ thả danh sách chọn giữa **Video (Mode 1)**, **Lyric (Mode 2)** và **Karaoke (Mode 3)**.
- **Thêm Mode 3 — Hát Karaoke sáng chữ từng từ khớp nhịp:** Chữ chưa hát luôn nhạt màu, hát tới từ nào sẽ sáng màu quét mượt từ trái sang phải theo đúng nhịp bài hát — tự động nhận diện nhịp chậm (ballad) lẫn nhịp nhanh (rap) và hỗ trợ dấu phẩy/ngắt nghỉ tự nhiên cũng như LRC timestamp từng từ.
- **Nút bật/tắt `Video` riêng ngay dưới nút chọn Mode + Hiệu ứng chuyển cảnh mượt mà:** Khi tắt Video trong Mode 3, khung Video trượt nhanh sang trái và mờ dần biến mất, còn phần Lyric trượt mượt sang phải rồi tự căn dừng đúng chính giữa màn hình (và đảo chiều mượt mà khi bật lại Video).

## v1.1.0
- **Thanh công cụ tối giản chuẩn Windows 11 với hiệu ứng di chuột mượt mà:** Bỏ toàn bộ viền/khung nút thô trên thanh công cụ — ở trạng thái thường các biểu tượng hiển thị gọn nhẹ trong suốt; khi di chuột vào nút nào sẽ nổi nền tương ứng, riêng nút đóng **`X`** đổi nền **đỏ (`#e81123`)** cùng dấu **`X` màu trắng** sắc nét.
- **Bổ sung cụm nút điều khiển cửa sổ (`—` Thu nhỏ, `□`/`❐` Phóng to / Thu gọn, `✕` Đóng):** Hỗ trợ thu nhỏ cửa sổ xuống thanh tác vụ và biểu tượng vector nét mảnh đồng bộ trên cả Mode 1 và Mode 2.
- **Chuẩn hóa quy tắc đánh số phiên bản:** Từ bản này áp dụng quy tắc tăng số theo mốc 9 (`1.0.9` -> `1.1.0`, tiếp theo `1.1.1` ... `1.1.9` -> `1.2.0`).

## v1.0.10
- **Bắt đúng nhịp & đúng câu hát khi mở app ở bất kỳ đoạn nào (kể cả MV dài hơn bản Audio):** Ưu tiên đối khớp chính xác thời lượng giữa video YouTube (như *Lỡ Say Bye Là Bye* MV `4:08` hay *Đừng Làm Trái Tim Anh Đau* MV `5:26`) với bản lời có cùng thời lượng MV thay vì chọn nhầm bản audio studio ngắn hơn 30–45 giây bị lệch nhịp.
- **Tự cập nhật lại bản lời khớp thời lượng khi Chrome báo trễ `duration`:** Khi mới chuyển bài mà trình duyệt chưa kịp gửi độ dài video, app sẽ tự căn chỉnh lại ngay khi có thời lượng thật và tự làm mới cache cũ bị lệch thời lượng.
- **Hỗ trợ tốc độ phát (`playback_rate`):** Đồng bộ chính xác cả khi bạn mở app giữa bài hoặc tăng/giảm tốc độ phát nhạc (1.25x, 1.5x...).

## v1.0.9
- **Nút kéo âm lượng hình tròn mượt mà:** Thiết kế lại thanh âm lượng với nút kéo tròn mịn (khắc phục lỗi hiển thị ô vuông và lỗi số `%` đè lên thanh trượt khi thu nhỏ cửa sổ), màu thanh âm lượng đồng bộ theo tông màu video và hỗ trợ bấm chọn nhanh mức âm lượng.
- **Tự động đồng bộ âm lượng theo thiết bị phát đang dùng (Loa máy / Tai nghe):** Tự động nhận diện khi chuyển đổi giữa loa máy tính và tai nghe Bluetooth / tai nghe dây, cập nhật thời gian thực mức âm lượng và trạng thái tắt tiếng (Mute) theo hệ thống Windows (sửa lỗi hiển thị `0%` khi đang nghe nhạc bằng tai nghe, đồng thời sửa lỗi nhận trạng thái Mute `GetMute`).
- **Tự động ghi chú cập nhật cho mỗi bản Release:** GitHub Release nay tự động trích xuất nội dung cập nhật chi tiết của từng phiên bản từ `CHANGELOG.md`.

## v1.0.8
- **Nền mờ & đổi màu tự động cho Mode 2:** Mode 2 (chỉ hiện Lyric) nay có cùng nền mờ theo ảnh/video bài hát và tự đổi màu chữ, viền, nút chọn giống hệt Mode 1 mà không cần giải mã luồng video tốn CPU.

## v1.0.7
- **Hiển thị phiên bản ứng dụng:** Thêm dòng chữ phiên bản gọn đẹp ở góc dưới bên trái cửa sổ ứng dụng (hiển thị trên cả Mode 1, Toàn màn hình và Mode 2).

## v1.0.6
- **Nhận diện chuẩn phiên bản bài hát & xem trước lời trực tiếp:** Giữ nguyên nhãn phiên bản (`Solo Version`, `Remix`, `Acoustic`, `Demo`...) khi tự động tải và tìm kiếm; thêm khung xem trước lời ngay trong hộp thoại tìm kiếm; sửa phím `Enter` và lọc khớp ca sĩ chính xác hơn.

## v1.0.5
- **Sửa lỗi chọn sang lời bài hát khác trong ô tìm kiếm:** Loại bỏ các mục rỗng lời từ ZingMP3/LRCLIB, hiển thị thời lượng + câu lời xem trước, cập nhật lời tức thì ngay khi bấm Áp dụng và lưu cache lựa chọn thủ công.

## v1.0.4
- **Sửa lỗi nền mờ dính logo Chrome/Google khi chuyển bài:** Lọc bỏ biểu tượng trình duyệt khi chuyển tab, ưu tiên tải thumbnail HD theo video và khóa chống ghi đè ngược từ GSMTC.

## v1.0.3
- **Sửa lỗi đồng bộ nhảy sớm & nhận diện bài hát:** Cố định đồng hồ thời gian thực khi chuyển bài trên Chrome, chặn nhận nhầm lời tiếng Hàn/Trung cho bài hát tiếng Việt và lọc bài Demo/Remix chuẩn hơn.

## v1.0.2
- **Nhận diện bài hát chính xác hơn:** Cải thiện đối khớp tên bài & nghệ sĩ (như *Đừng Làm Trái Tim Anh Đau - Sơn Tùng M-TP*), tách rõ tên bài có dấu gạch nối.

## v1.0.1
- **Cải thiện đồng bộ thời gian thực & lời đa ngôn ngữ:** Sửa kẹt lời ở câu đầu khi mở giữa bài, tự bù intro cho video cắt ngắn, cải thiện chất lượng dịch 3 tầng (Lời gốc + Phiên âm + Bản dịch).

## v1.0.0
- **Phát hành đầu tiên:** Ứng dụng lời bài hát nổi `LyricNow.exe` chạy độc lập trên Windows 10/11 với 2 chế độ hiển thị, dịch lời đa ngôn ngữ và theo dõi pin tai nghe Bluetooth.

