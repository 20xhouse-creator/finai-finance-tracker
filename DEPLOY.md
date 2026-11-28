# Hướng dẫn Deploy FinAI lên Cloud miễn phí 24/7 & Dùng như App trên Điện thoại

Tài liệu này hướng dẫn bạn đưa **FinAI** lên **Render.com** (hoặc **Railway**) hoàn toàn miễn phí với **HTTPS chuẩn**, hỗ trợ đầy đủ **Ghi âm giọng nói**, **Chụp ảnh hóa đơn**, **Khóa mã PIN** và **Ghim ra màn hình chính iPhone / Android**.

---

## Bước 1: Chuẩn bị nơi lưu trữ dữ liệu trên Cloud (chọn 1 trong 2)

> **Quan trọng:** Gói miễn phí của Render sẽ reset ổ đĩa tạm khi máy chủ ngủ/khởi động lại, nên bạn cần lưu dữ liệu trên **Google Sheets** hoặc **Supabase** để không bao giờ mất dữ liệu thu chi.

### Lựa chọn A — Google Sheets (Dễ nhất, xem/sửa trực tiếp trên Excel/Sheets)
1. Mở [sheets.new](https://sheets.new) để tạo 1 bảng tính mới.
2. Vào **Tiện ích mở rộng (Extensions) → Apps Script**.
3. Dán toàn bộ nội dung file `integrations/google_apps_script.gs` vào (có thể điền thêm `SECRET_TOKEN` nếu muốn) rồi bấm **Lưu**.
4. Bấm **Triển khai (Deploy) → Tùy chọn triển khai mới → Ứng dụng web**:
   - Thực thi dưới tên: **Tôi (Me)**
   - Ai có quyền truy cập: **Bất kỳ ai (Anyone)**
5. Copy đường link `https://script.google.com/macros/s/.../exec` để dùng ở Bước 3.

### Lựa chọn B — Supabase (Tốc độ nhanh hơn, chuẩn cơ sở dữ liệu PostgreSQL)
1. Tạo dự án miễn phí tại [supabase.com](https://supabase.com).
2. Vào **SQL Editor → New query**, dán toàn bộ file `integrations/supabase_schema.sql` và nhấn **Run**.
3. Vào **Project Settings → API** để lấy `Project URL` và `anon public key`.

---

## Bước 2: Đẩy mã nguồn lên GitHub (Private Repository)

Thư mục dự án đã có sẵn file `.gitignore` chặn toàn bộ thư mục `data/` (không bao giờ lộ API Key hay file SQLite cục bộ).

1. Tạo một repository **Private** mới trên GitHub (VD: `finai-finance-tracker`).
2. Chạy các lệnh sau trong thư mục dự án:
   ```powershell
   git init
   git add .
   git commit -m "Initial FinAI cloud deploy with PIN lock"
   git branch -M main
   git remote add origin https://github.com/<ten-github-cua-ban>/finai-finance-tracker.git
   git push -u origin main
   ```

---

## Bước 3: Deploy miễn phí 24/7 lên Render.com (có sẵn `render.yaml`)

1. Đăng nhập [render.com](https://render.com) bằng tài khoản GitHub.
2. Nhấn **New + → Blueprint** (hoặc **Web Service**) và chọn repository `finai-finance-tracker` của bạn.
   - Nếu chọn **Web Service** thủ công:
     - **Runtime:** Python 3
     - **Build Command:** *(để trống — không cần cài thư viện ngoài)*
     - **Start Command:** `python server.py`
     - **Instance Type:** Free
3. Vào mục **Environment Variables** và nhập các biến sau (tham khảo `.env.example`):
   - `FINAI_PIN` = mã PIN 4–8 chữ số của riêng bạn (VD: `258099`) — **khóa toàn bộ ứng dụng & API**
   - `AI_PROVIDER` = `gemini` *(hoặc `openai`)*
   - `GEMINI_API_KEY` = API key Gemini của bạn
   - `OPENAI_API_KEY` = API key OpenAI của bạn *(tùy chọn nếu dùng cả hai)*
   - `STORAGE_PROVIDER` = `google_sheets` *(hoặc `supabase`)*
   - Nếu dùng Google Sheets: thêm `GOOGLE_SHEETS_WEBAPP_URL` (và `GOOGLE_SHEETS_TOKEN` nếu có)
   - Nếu dùng Supabase: thêm `SUPABASE_URL` và `SUPABASE_ANON_KEY`
4. Nhấn **Deploy**. Sau khoảng 30–60 giây, Render sẽ cấp cho bạn địa chỉ **`https://finai-finance-tracker-xxxx.onrender.com`**.

> **Mẹo giữ app thức (tùy chọn):** Gói Free của Render sẽ ngủ sau 15 phút không dùng (mở lại mất khoảng 20–30 giây). Bạn có thể tạo tài khoản miễn phí tại [cron-job.org](https://cron-job.org) hoặc UptimeRobot để ping `https://<ten-app>.onrender.com/api/health` mỗi 14 phút.

---

## Bước 4: Cài như App thật trên Điện thoại (PWA)

1. Mở link `https://...onrender.com` trên điện thoại:
   - **iPhone (Safari):** Bấm nút **Chia sẻ (Share)** ở thanh dưới → chọn **Thêm vào Màn hình chính (Add to Home Screen)** → **Thêm**.
   - **Android (Chrome):** Bấm menu **⋮** góc trên phải → chọn **Cài đặt ứng dụng / Thêm vào màn hình chính**.
2. Mở biểu tượng **FinAI** trên màn hình chính → nhập **mã PIN** của bạn → sử dụng đầy đủ **Ghi âm giọng nói**, **Chụp ảnh hóa đơn**, **Văn bản**, **Dashboard** và **Ngân sách tháng** mọi lúc mọi nơi!

https://script.google.com/macros/s/AKfycbw_jgzANTruBqWbrOeDdulLqAwQoMOWaB1XpQ5tbTwti8HjAD5SIJ_9iaiefE5-H-0F8w/exec
