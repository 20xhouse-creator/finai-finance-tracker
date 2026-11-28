# FinAI — Công cụ Quản lý Tài chính Cá nhân Thông minh

Ứng dụng Web Responsive quản lý thu chi cá nhân sử dụng **Gemini API** và **OpenAI (ChatGPT) API**, hỗ trợ bóc tách và phân loại giao dịch tự động từ **Văn bản**, **Giọng nói (ghi âm trực tiếp hoặc tải tệp audio)** và **Hình ảnh (hóa đơn, biên lai chuyển khoản)**.

## Tính năng nổi bật

- **Nhập liệu đa phương thức bằng AI**:
  - **Văn bản tự nhiên**: Gõ như nhắn tin (VD: *"Sáng ăn phở 55k, đổ xăng 100k, nhận thưởng 2 triệu"*), tự tách nhiều giao dịch, hiểu tiếng Việt lóng (`k`, `tr`, `củ`, `hôm qua`).
  - **Giọng nói**: Ghi âm trực tiếp bằng micro trên máy tính/điện thoại hoặc tải lên tệp ghi âm (`.mp3`, `.m4a`, `.wav`, `.webm`). Gemini xử lý âm thanh trực tiếp; OpenAI dùng Whisper + GPT.
  - **Hình ảnh hóa đơn / Bill chuyển khoản**: Chụp ảnh, kéo thả, chọn tệp hoặc **dán trực tiếp bằng Ctrl+V**.
- **Chuyển đổi linh hoạt AI API**: Chọn **Gemini API** (`gemini-2.5-flash`, `gemini-2.5-pro`, ...) hoặc **OpenAI API** (`gpt-4o-mini`, `gpt-4o`, ...) ngay trong phần Cài đặt.
- **Dashboard & Biểu đồ trực quan**: Biểu đồ cơ cấu chi tiêu theo danh mục, xu hướng thu/chi theo ngày trong tháng và 6 tháng gần nhất.
- **Ngân sách tháng & Cảnh báo vượt mức**: Đặt hạn mức tổng tháng và hạn mức từng danh mục, tự động cảnh báo khi đạt ngưỡng (mặc định 80%) hoặc vượt 100%.
- **Lưu trữ linh hoạt (Local & Cloud)**:
  - Mặc định chạy ngay với **SQLite cục bộ** (`data/finance.db`).
  - Hỗ trợ đồng bộ trực tiếp lên **Google Sheets** (qua Google Apps Script — không cần OAuth phức tạp) hoặc **Supabase** (PostgreSQL REST API).
  - Hỗ trợ **đồng bộ dữ liệu từ Local lên Cloud** chỉ với 1 nút bấm và **xuất file CSV chuẩn tiếng Việt cho Excel**.

## Cách chạy nhanh

Không cần cài đặt thư viện ngoài (chỉ cần Python 3.10+ đã có sẵn):

1. Nhấp đúp vào `start.bat` (Windows) **hoặc** chạy lệnh trong terminal:
   ```powershell
   python server.py
   ```
2. Mở trình duyệt tại: `http://127.0.0.1:8787`
3. Vào mục **Cài đặt** để dán **Gemini API Key** (lấy miễn phí tại Google AI Studio) hoặc **OpenAI API Key**.

## Kết nối Cloud (Tùy chọn)

- **Google Sheets**: Mở mục **Cài đặt -> Lưu trữ -> Google Sheets** trong ứng dụng để sao chép file `integrations/google_apps_script.gs` và làm theo 4 bước hướng dẫn.
- **Supabase**: Mở mục **Cài đặt -> Lưu trữ -> Supabase** để sao chép `integrations/supabase_schema.sql`, chạy trong SQL Editor rồi dán Project URL & Anon Key.
