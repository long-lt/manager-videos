# Hoá Học 30 Giây v1.0.4 — Bản hợp nhất song ngữ (VI/EN)

Bản `1.0.4` hợp nhất những điểm mạnh nhất từ các phiên bản trước trên nền lõi **Python/Pillow + FFmpeg** nhẹ, nhanh, chất lượng cao (`crf 18`, 2× supersampling, stereo SFX):
- **Tất cả đầu ra gom vào đúng 1 thư mục cho mỗi nguyên tố** (`out/NN_ten/`):
  ```text
  out/01_hydrogen/
    ├── vi/   (01_hydrogen.mp4, 01_hydrogen.srt, thumb_doc.png, thumb_ngang.png, dang_video.md)
    ├── en/   (01_hydrogen.mp4, 01_hydrogen.srt, thumb_doc.png, thumb_ngang.png, dang_video.md)
    └── kich_ban.md
  out/TONG_HOP_vi.md
  out/TONG_HOP_en.md
  ```
- **1 nút “Tạo trọn bộ ▶” (`build`)** trên Web Dashboard (và CLI) để sinh đủ Video + Phụ đề `.srt` + Thumbnail dọc/ngang + Gói đăng bài + Kịch bản, kèm nút **📂 Mở thư mục** trực tiếp trên Finder/Explorer.
- **Song ngữ VI/EN hoàn chỉnh** từ 1 file JSON duy nhất (`elements/*.json`), tự động sao lưu vào `work/backup/` mỗi lần lưu.
- **Giọng đọc TTS thông minh** (`edge` có timeout 30s & tự thử lại 3 lần, `espeak`, `command`, `files`, `mock`): tự sinh lời đọc, chuẩn hoá ký hiệu hoá học, cache từng cảnh, kéo giãn cảnh & SFX tự nhiên (tối đa ×1.6).
- **Khởi chạy 1-click**: `Chem_Mac.command` (macOS) và `Chem_Windows.bat` (Windows).

## Khởi chạy nhanh (1-click)
- **macOS:** bấm đúp `Chem_Mac.command` (lần đầu tự tạo `.venv`, cài thư viện và mở trình duyệt).
- **Windows:** bấm đúp `Chem_Windows.bat`.

## Lệnh dòng lệnh (CLI)
```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

python render.py web                       # mở bảng điều khiển http://127.0.0.1:8765
python render.py build 1                   # TẠO TRỌN BỘ (video + srt + thumb + đăng bài + kịch bản) -> out/01_hydrogen/
python render.py build 1 --lang vi         # chỉ tạo trọn bộ bản tiếng Việt
python render.py check all                 # kiểm tra font, độ dài chữ, sót chữ Việt ở bản EN
python render.py preview 1                 # ảnh xem trước -> work/
python render.py tts 1                     # chỉ tạo giọng đọc VI/EN -> work/tts/
python render.py render 1                  # chỉ render video + .srt
python render.py thumbs all                # chỉ tạo thumbnail dọc/ngang + dang_video.md
python render.py script all                # chỉ sinh kich_ban.md
```

Tuỳ chọn: `--lang vi|en|all`, `--no-voice`, `--engine edge|espeak|command|files|mock`, `--force`, `CHEM_WORKERS=4`.
