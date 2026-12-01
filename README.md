# Shorts Manager (MVP 0.1.0)

Ứng dụng local để quản lý video ngắn, nhiều tài khoản YouTube / TikTok / Facebook Page, đăng ngay hoặc lên lịch.

> Đây là MVP chạy tại máy tính, giao diện web local. Chưa phải file `.app` macOS độc lập.

## 1. Yêu cầu

- macOS 13+ (có thể chạy trên Linux/Windows nếu cài dependencies tương ứng)
- Python 3.11 trở lên
- Kết nối Internet khi cài package và khi upload video
- `ffmpeg` (khuyến nghị để đọc metadata video bằng `ffprobe`)

Cài FFmpeg trên macOS:

```bash
brew install ffmpeg
```

## 2. Chạy ứng dụng trên macOS

Giải nén source, mở Terminal tại thư mục dự án:

```bash
chmod +x run.sh
./run.sh
```

Hoặc nhấp đúp `Start Shorts Manager.command` trong Finder để khởi động. Ứng dụng sẽ tự mở trình duyệt tại:

```text
http://127.0.0.1:8765
```

Dừng ứng dụng bằng `Ctrl + C` trong Terminal.

Nếu muốn hạn chế Mac ngủ trong lúc chờ lịch đăng:

```bash
caffeinate -dimsu ./run.sh
```

Lịch đăng chỉ được chạy khi ứng dụng đang hoạt động và máy không ngủ/ngắt mạng. Nếu máy tắt hoặc sleep tại thời điểm đăng, worker sẽ chạy bù khi ứng dụng mở lại.

## 3. Nơi lưu dữ liệu

Mặc định:

```text
~/Library/Application Support/ShortsManager/
├── shorts_manager.sqlite3
├── videos/
└── .local-encryption-key   # chỉ dùng khi Keychain không khả dụng
```

Trên macOS, `keyring` ưu tiên lưu khóa mã hóa trong Keychain. Thông tin token/secret của từng account được mã hóa bằng Fernet trước khi ghi vào SQLite. Nếu Keychain không dùng được, ứng dụng tạo file khóa local với quyền `0600` và tiếp tục dùng khóa đó để mở dữ liệu đã lưu.

Backup thủ công: thoát ứng dụng, sau đó sao lưu toàn bộ thư mục `ShortsManager`. Không chỉ sao lưu SQLite mà bỏ quên video. Trên máy dùng macOS Keychain, hãy giữ lại Keychain item `ShortsManager / credential-encryption-key` khi chuyển máy; file backup thư mục không tự chứa khóa Keychain.

Có thể đổi thư mục dữ liệu bằng biến môi trường `SHORTS_MANAGER_HOME` trước khi chạy.

## 4. Kết nối nền tảng

### YouTube

1. Tạo project trong Google Cloud Console và bật **YouTube Data API v3**.
2. Trong **Google Auth Platform → Audience**, chọn đối tượng phù hợp. Với Gmail cá nhân, chọn **External** và thêm địa chỉ quản lý kênh vào **Test users** nếu đang để **Testing**.
3. Tạo OAuth Client ID loại **Desktop app** để dùng địa chỉ chuyển hướng local do ứng dụng tự xử lý. Nếu dùng Client ID loại **Web application**, thêm `http://127.0.0.1:8765/api/accounts/youtube/oauth/callback` vào **Authorized redirect URIs**.
4. Cấu hình OAuth theo một trong hai cách:
   - Điền trực tiếp trong app tại **Tài khoản → Cấu hình OAuth**. Client Secret chỉ được lưu mã hóa sau khi kết nối thành công.
   - Hoặc điền file `.env` ở thư mục dự án. App đọc file mỗi lần bắt đầu đăng nhập. File này được bỏ qua khi dùng Git.

   ```dotenv
   YOUTUBE_CLIENT_ID=
   YOUTUBE_CLIENT_SECRET=
   YOUTUBE_CLIENT_TYPE=desktop
   YOUTUBE_PRIVACY_STATUS=private
   ```

   Dùng `YOUTUBE_CLIENT_TYPE=web` nếu OAuth Client là **Web application**.

   Loại client trong app phải khớp với loại đã tạo trong Google Console. Nếu chọn sai, Google trả `redirect_uri_mismatch`; xem mục xử lý lỗi bên dưới.
5. Mở Shorts Manager tại [127.0.0.1:8765](http://127.0.0.1:8765) và vào **Tài khoản → Đăng nhập Google để kết nối YouTube**. Chọn tài khoản hoặc kênh thương hiệu và cấp quyền đọc thông tin kênh và tải video. Shorts Manager hiện tên và ID do YouTube trả về, nhóm kênh theo tài khoản Google và mã hóa refresh token trước khi lưu.
6. Nếu Google trả nhiều kênh cho một lần cấp quyền, app liệt kê các kênh và mời kết nối lại. Đăng nhập lại, chọn đúng kênh đích trong màn hình chọn tài khoản của Google. Mỗi kênh xác minh được sẽ xuất hiện trong **Tài khoản**.

Ứng dụng yêu cầu scope `youtube.readonly` để đọc tên và ID kênh, cùng scope `youtube.upload` để tải video, kèm `openid email profile` để nhận diện tài khoản Google sở hữu kênh. Với **External + Testing**, refresh token hết hạn sau 7 ngày. Quyền hiển thị mặc định cho lượt kết nối mới là `private`.

#### Nhiều tài khoản Google và nhiều kênh

YouTube API gắn mỗi refresh token với **một kênh**. Một lần cấp quyền không thể kết nối nhiều kênh cùng lúc, kể cả các kênh thương hiệu nằm dưới cùng một tài khoản Google. Vì vậy:

- Mỗi kênh cần một lượt đăng nhập Google riêng. Trong màn hình Google, chọn đúng tài khoản/kênh trước khi cấp quyền.
- App nhóm các kênh theo tài khoản Google. Nhấn **＋ Thêm kênh** trong nhóm để kết nối thêm kênh của cùng tài khoản; app gửi `login_hint` để Google gợi ý đúng email.
- Nhấn **↻ Kết nối lại** trên một kênh để làm mới token mà không tạo bản trùng. Nếu token cũ đã hết hạn, thao tác này là bắt buộc trước khi đăng.
- Nhấn **⚙ Cài đặt** trên kênh để đổi quyền riêng tư, category ID và thông báo subscriber cho các lần đăng sau.
- Khi chọn kênh đích, dùng checkbox của nhóm để chọn/bỏ chọn toàn bộ kênh thuộc một tài khoản Google, hoặc **Chọn tất cả**.

Lưu ý quota: mỗi video tải lên tốn khoảng **1.600 units** trong hạn mức **10.000 units/ngày** của Google Cloud project. Hạn mức này dùng chung cho mọi kênh của cùng OAuth client. Nếu đăng nhiều kênh, hãy chia sang nhiều OAuth client/project hoặc giảm số video mỗi ngày.

#### Lỗi 400: redirect_uri_mismatch

Lỗi này do `redirect_uri` gửi lên Google không khớp với OAuth client, không phải lỗi mạng hay lỗi token. Cách xử lý:

- **Nếu OAuth client là Web application:**
  1. Mở Google Cloud Console → **APIs & Services → Credentials** (hoặc **Google Auth Platform → Clients**) → chọn client đang dùng.
  2. Trong **Authorized redirect URIs**, thêm chính xác:
     ```text
     http://127.0.0.1:8765/api/accounts/youtube/oauth/callback
     ```
  3. Trong Shorts Manager, chọn **Web application** ở mục **Loại OAuth client**.
  4. Lưu, đợi 1–5 phút rồi thử lại. URI phải giống tuyệt đối: dùng `http` (không phải `https`), `127.0.0.1` (không phải `localhost`), không thêm dấu `/` ở cuối.
- **Nếu OAuth client là Desktop app:**
  - Tạo OAuth client mới loại **Desktop app** (không phải Web application), dán lại Client ID/Secret và chọn **Desktop app** trong app. Desktop client dùng loopback `http://127.0.0.1:8765` và không cần đăng ký redirect URI.
- Nếu vừa sửa URI trong Console, hãy đợi vài phút; Google có thể cần thời gian cập nhật cấu hình.
- App kiểm tra redirect URI trước khi chuyển sang Google. Nếu sai, app báo lỗi ngay trong giao diện kèm URI cần đăng ký, thay vì để bạn kẹt ở trang lỗi của Google.

### TikTok (MVP: Upload bản nháp vào Inbox)

1. Đăng ký ứng dụng trong TikTok for Developers.
2. Thêm sản phẩm **Content Posting API**.
3. Xin scope `video.upload` và hoàn tất OAuth consent cho từng tài khoản TikTok.
4. Lấy `access_token`, `refresh_token` và `open_id` từ quy trình OAuth.
5. Thêm TikTok account trong Shorts Manager. Nhập `open_id`, `access_token`; nhập thêm `refresh_token`, `client_key`, `client_secret` để bật tự làm mới access token.
6. Sau khi worker upload xong, mở TikTok Inbox để review và hoàn tất đăng.

MVP cố ý dùng endpoint Upload-to-Inbox thay vì Direct Post. Vì vậy trạng thái `Đã gửi Inbox` không có nghĩa video đã được xuất bản công khai. TikTok Direct Post có quy định audit, privacy và UX riêng, và TikTok nêu rõ trường hợp utility tool chỉ phục vụ tài khoản do chính người phát triển/nhóm quản lý là mục đích không được chấp nhận trong Direct Post guidelines. Không có bảo đảm ứng dụng cá nhân sẽ được duyệt Direct Post.

### Facebook Reels

1. Tạo ứng dụng tại Meta for Developers.
2. Cấu hình quyền/Page access token phù hợp. Đối với publish video lên Page, thường cần `pages_show_list`, `pages_read_engagement`, `pages_manage_posts` và tài khoản cấp token phải có task `CREATE_CONTENT` trên Page.
3. Lấy **Page ID** và **Page Access Token**.
4. Thêm Facebook Page trong Shorts Manager. Graph API version mặc định `v27.0`; có thể sửa theo phiên bản đang được Meta hỗ trợ cho app của bạn.

MVP đăng lên Facebook Page/Reels; không đăng lên profile cá nhân hoặc Group. Nếu Meta app ở development mode, chỉ các vai trò được cấp trong app mới có thể sử dụng quyền hạn chế.

## 5. Quy trình dùng ứng dụng

1. Vào **Tài khoản** và thêm một hoặc nhiều account. Các kênh YouTube được nhóm theo tài khoản Google; nhấn **＋ Thêm kênh** để kết nối kênh tiếp theo của cùng tài khoản.
2. Nhấn **Kiểm tra kết nối** để kiểm tra token. Với kênh YouTube vừa kết nối, ứng dụng xác thực quyền OAuth và đối chiếu tên, ID kênh đã lưu. Với TikTok, ứng dụng xác nhận thông tin đã lưu và chỉ xác thực quyền upload khi gửi video.
3. Vào **Thư viện video**, nhập file MP4/MOV/M4V/WEBM.
4. Vào **Tạo lịch đăng**, chọn video, chọn nhiều kênh đích. Có thể chọn nhanh cả nhóm Google hoặc **Chọn tất cả**.
5. Chọn **Đăng ngay** hoặc **Lên lịch**, sau đó xác nhận.
6. Theo dõi trạng thái từng nền tảng trong **Lịch sử đăng**.

Một lịch tạo một tác vụ cho mỗi tài khoản. Lỗi ở một tài khoản không chặn các tài khoản còn lại. Chỉ có thể hủy lịch đang chờ, trước khi worker bắt đầu xử lý. Với TikTok và Facebook, ứng dụng hiển thị **Chờ nền tảng xác nhận** sau khi gửi và tiếp tục kiểm tra trạng thái khi đang chạy. Với các tác vụ lỗi, hãy kiểm tra nền tảng đích trước khi thử lại vì yêu cầu trước đó có thể đã được chấp nhận trong lúc mất kết nối.

## 6. Phạm vi MVP và giới hạn đã biết

- Có: nhập video, thư viện local, nhiều tài khoản, nhóm kênh theo tài khoản Google, cài đặt đăng riêng từng kênh, mã hóa credential, đăng ngay, lên lịch local, worker tuần tự, retry target lỗi, lịch sử trạng thái.
- YouTube: direct upload qua YouTube Data API.
- Facebook: direct publish Reels lên Page qua Graph API.
- TikTok: upload-to-Inbox (draft), người dùng phải hoàn tất trong ứng dụng TikTok.
- Chưa có: tự chọn Page qua Graph API, refresh token Meta, editor/transcoding video, thumbnail editor, analytics, cloud sync, multi-user permissions, auto-updater, đóng gói `.app`.
- Không tự ý tải lại hoặc đăng lại nội dung của bên thứ ba. Bạn cần có quyền sử dụng nội dung và tuân thủ chính sách của từng nền tảng.
- Tool không tự cắt video hoặc đảm bảo một video bất kỳ đủ điều kiện trở thành Shorts/Reel. Nên chuẩn bị video dọc 9:16, MP4/H.264, âm thanh và khung hình phù hợp.

## 7. Kiểm tra kỹ thuật

```bash
python -m pip install -r requirements-dev.txt
python -m compileall -q app
python -m pytest -q tests
```

Ứng dụng chỉ bind `127.0.0.1`, không mở dashboard ra mạng LAN/Internet. Không thay `--host` thành `0.0.0.0` nếu chưa bổ sung authentication, HTTPS và kiểm soát truy cập.

## 8. Cấu trúc source

```text
shorts-manager/
├── app/
│   ├── main.py              # FastAPI routes
│   ├── db.py                # SQLite schema + transactions
│   ├── config.py            # Local paths / runtime config
│   ├── security.py          # Credential encryption + Keychain
│   ├── media.py             # ffprobe metadata
│   ├── worker.py            # Local scheduler + publishing queue
│   ├── connectors/
│   │   ├── base.py
│   │   ├── youtube.py
│   │   ├── tiktok.py
│   │   └── facebook.py
│   └── static/
│       ├── index.html
│       ├── styles.css
│       └── app.js
├── tests/
├── requirements.txt
├── run.sh
└── README.md
```
