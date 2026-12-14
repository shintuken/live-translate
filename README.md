# Live Translate (CN -> VI / EN)

Ứng dụng dịch trực tiếp chữ tiếng Trung trên cửa sổ giả lập (**MuMu, LDPlayer, BlueStacks, Nox, MEmu, GameLoop...**) hoặc **bất kỳ cửa sổ/game/app PC nào** trên Windows bằng OCR cục bộ (`RapidOCR`), API AI tùy chọn (Gemini, OpenAI, Anthropic, DeepSeek, Groq, Custom Proxy), và lớp phủ trong suốt xuyên chuột (`PySide6`).

## Tính năng chính
- **Bắt mọi giả lập & mọi cửa sổ:** Chọn `Auto Giả lập`, `Theo cửa sổ đang thao tác`, ghim 1 cửa sổ cụ thể, hoặc khoanh **`Chọn vùng`**.
- **Lọc nhiễu & Gộp đoạn văn:** Tự lọc bỏ ký tự gán phím giả lập / UID và tự gộp các dòng mô tả liền kề trước khi dịch.
- **Lớp phủ xuyên chuột & Chống nhấp nháy:** Lấy mẫu màu nền xung quanh chữ gốc (giữ nguyên màu nút đang chọn) và ẩn lớp overlay khỏi bộ chụp màn hình (`WDA_EXCLUDEFROMCAPTURE`) để giữ nguyên chữ dịch cho tới khi màn hình thay đổi.
- **Tiết kiệm token & Cache SQLite:** Không gọi API khi khung hình hoặc chữ OCR không đổi; lưu cache câu đã dịch vào `translation_cache.db`.
- **Hỗ trợ nhiều API & Tự chẩn đoán:** Chọn Provider tự điền sẵn Base URL và model gợi ý, có nút **`🧪 Test API`** và **`📋 Log`** ghi chi tiết ra `app.log`.
- **Phím tắt toàn cục tùy chỉnh:** Mặc định `F8` (Bật/Tắt), `F9` (Refresh), `F3` (Tắt ứng dụng) — đổi trực tiếp trong tab `⌨ Phím tắt`.

## Cài đặt & Chạy trên máy mới (1-Click)
Chỉ cần tải/clone repo về máy Windows 10/11 rồi **nhấp đúp `run.bat`** — file duy nhất này tự làm tất cả trong lần chạy đầu tiên:
- Tự kiểm tra & cài đặt **Python 3.12** nếu máy chưa có.
- Tự tạo môi trường ảo **`.venv`** và cài đầy đủ thư viện (**RapidOCR + ONNX Runtime**, **OpenCV**, **PySide6**, **mss**, **httpx**, **Pillow**; **SQLite** đã có sẵn trong Python).
- Tự kiểm tra & cài **Visual C++ Runtime** nếu máy thiếu DLL chạy OCR.
- Tự tạo `config.json` từ `config.example.json` (không bắt buộc có `.env`) rồi mở app.

```powershell
git clone https://github.com/shintuken/live-translate.git
cd live-translate
```
Sau khi mở bằng `run.bat`:
- Các lần chạy sau đã có sẵn môi trường nên app mở ngay lập tức và tự đóng cửa sổ CMD.
- Bấm **`⚙ Cài đặt`** trên thanh nổi để nhập API Key (hoặc tùy chọn copy `.env.example` $\rightarrow$ `.env` để điền `LIVE_TRANSLATE_API_KEY`), rồi nhấn `F8` để bắt đầu dịch. *(Khi bấm Pause / `F8`, chữ đã dịch tự ẩn ngay lập tức).*
