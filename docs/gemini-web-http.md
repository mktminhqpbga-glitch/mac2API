# Gemini Web2API HTTP trực tiếp trong mac2API (30/11/2026)

## Nghiên cứu mã nguồn GitHub

Thời điểm dưới đây là `pushed_at` của nhánh mặc định theo GitHub API tại lúc kiểm tra, không phải bảo đảm dịch vụ Google vẫn hoạt động. Cả sáu repo đều chưa lưu trữ (not archived). Đã xem mã thực tế, dependency và giấy phép; không chỉ căn cứ README.

| Repo | Lần đẩy mã gần nhất (UTC) | Giấy phép | Mã đã kiểm tra và nhận xét |
| --- | --- | --- | --- |
| [HanaokaYuzu/Gemini-API](https://github.com/HanaokaYuzu/Gemini-API) | 16/11/2026 | AGPL-3.0 | Python: `src/gemini_webapi/client.py` dùng cookie, `generate_content`, `generate_content_stream`, `files` đính kèm; `types/image.py` lưu ảnh được tạo, `types/video.py` có parser/tải video. Không xác minh Veo chạy được với gói tài khoản hiện tại. |
| [zexadev/gemini-web2api-go](https://github.com/zexadev/gemini-web2api-go) | 25/11/2026 | MIT | Go: `internal/app/client.go`, `cookie_pool.go`, `proxy.go`, `media.go`, `videos.go` có pool cookie, proxy, tài nguyên ảnh/video. Yêu cầu Go/runtime riêng nên không chọn nhúng vào Python. Việc theo redirect tài nguyên có thể cần kiểm tra phạm vi chuyển cookie trước khi dùng. |
| [N1Moo/web2api](https://github.com/N1Moo/web2api) | 26/07/2026 | MIT | TypeScript/Worker: `src/completion/image-generation.ts` có logic ảnh và đầu vào, dùng Cloudflare Worker/Node thay vì Python. Chưa chứng minh Veo. |
| [Avasz/gemini-web-to-openai-proxy](https://github.com/Avasz/gemini-web-to-openai-proxy) | 26/11/2026 | MIT (wrapper) | Python: `app/generation.py` gọi `GeminiClient.generate_content` và `generate_content_stream`; `app/media.py` xử lý file ảnh đầu vào/đầu ra; `app/openai_api.py` cung cấp OpenAI chat. Dựa trên thư viện HanaokaYuzu (AGPL-3.0), cần xem nghĩa vụ giấy phép khi phân phối. |
| [akhsaul/gsb](https://github.com/akhsaul/gsb) | 12/11/2026 | MIT | Go: `internal/server/media.go` có handler ảnh/video; dùng uTLS/HTTP2, vẫn cần binary Go riêng; không xác minh video thật. |
| [qutek/gemini-web-api](https://github.com/qutek/gemini-web-api) | 06/06/2026 | MIT | TypeScript: `apps/server/src/routes/openai.ts` cung cấp chat/stream/image; có lớp proxy mạng cần rà soát quyền chuyển thông tin xác thực nếu tái sử dụng. |

**Lựa chọn:** tiếp tục dùng dependency Python `gemini-webapi==1.21.0` đã có trong `requirements.txt`/`venv`, dùng cách tổ chức xử lý hình ảnh của Avasz làm tham khảo kỹ thuật. Không sao chép mã của repo bên ngoài vào bộ kết nối mới. Thư viện upstream gắn AGPL-3.0; cần đánh giá giấy phép trước khi phân phối công khai hệ thống tích hợp. Giao thức Gemini Web là API không chính thức, có thể thay đổi hoặc không phù hợp với điều khoản dịch vụ ở một số hoàn cảnh.

## Cách dùng

Truy cập **mac2API → Gemini → Cài đặt nâng cao → Gemini Web2API HTTP trực tiếp**. Đăng nhập tài khoản Google/Gemini tại Chrome đang mở theo cách thông thường. Nhập cookie `__Secure-1PSID` và `__Secure-1PSIDTS` (nếu có), đặt tên, proxy tùy chọn, rồi bấm **Thêm tài khoản Gemini**. Bấm **Kiểm tra** để thử khởi tạo phiên (không gọi AI), sau đó **Chọn Gemini Web HTTP làm mặc định**. Không có tính năng làm mới cookie Google tự động có thể bảo đảm; nhập phiên mới khi Google yêu cầu đăng nhập lại.

- Chat và SSE: `POST /v1/chat/completions` hoặc `/gemini/v1/chat/completions`, `model: "gemini-web/text"`.
- Tạo ảnh: `POST /v1/images/generations` (hoặc `/gemini/v1/images/generations`), `model: "gemini-web/image"`.
- Chỉnh ảnh/ảnh tham chiếu: `POST /v1/images/edits` hoặc `/gemini/v1/images/edits`, dùng `image` hoặc `images` dưới dạng data URL, multipart upload, hoặc nguồn được bộ lọc an toàn sẵn có chấp nhận. `POST /v1/images/tasks` và `GET /v1/images/tasks/{id}` hoạt động theo contract bất đồng bộ cũ; `Idempotency-Key` giữ chống gửi trùng.
- Video Gemini/Veo, kể cả video từ ảnh: **chưa hỗ trợ và trả 501**. `gemini-web/video` và tên `veo...` tuyệt đối không gửi Muse. Không xuất video giả và không dùng Chrome làm tuyến dự phòng khi HTTP đã được chọn.
- `GET /v1/models` xuất các model module được cấp quyền; `GET /admin/gemini-http` trả trạng thái và danh sách tài khoản đã loại bỏ cookie/proxy bí mật. Các thao tác thêm/sửa/kiểm tra/ngắt/xóa tài khoản yêu cầu khóa quản trị.

Mỗi tài khoản lưu cookie và proxy riêng, có thể tắt, đổi phiên, ngắt kết nối, xóa. Tệp dữ liệu `gemini-web-http-accounts.json` chứa các trường nhạy cảm đã mã hóa Fernet; khóa máy cục bộ `gemini-web-http.key` và tệp dữ liệu đều ở quyền `0600`, nằm trong `CFG.data_dir`. Chỉ có quản trị viên có quyền vào API quản trị. Việc mã hóa tránh lộ cookie khi chỉ một tệp dữ liệu bị sao chép; người có quyền truy cập cả khóa và tệp vẫn có thể giải mã. Phiên Google không công bố mốc hết hạn đáng tin cậy, nên ứng dụng lưu trạng thái kiểm tra gần nhất thay vì đoán thời hạn.

**Chống gửi trùng sau khi mất mạng:** decorator `_generate` của thư viện Hanaoka tự retry các lỗi mạng (xem `src/gemini_webapi/utils/decorators.py`). Adapter tạo lớp `SingleSendGeminiClient` gọi trực tiếp phần generator chưa bọc retry, kiểm tra tồn tại ở runtime và dừng trước khi gửi nếu version mới không tương thích. Tác vụ mạng không rõ kết quả trả `DELIVERY_UNKNOWN` và không tự chạy lại. Các lỗi 401/403 và 429 được đổi thành thông báo Việt hóa, không đưa cookie/proxy/chi tiết request vào API/log.

**Quyền sử dụng và giới hạn phiên:** Tài khoản mới được lưu ở trạng thái `unverified` và chỉ được nhận việc sau khi bấm kiểm tra phiên thành công; nếu Google từ chối, phải nhập lại cookie. Bộ điều hợp chặn thư viện tùy chọn `browser-cookie3` có khả năng tự đọc cookie của các hồ sơ Chrome, để chỉ sử dụng phiên người dùng chủ động nhập. Bản `gemini-webapi==1.21.0` đã cài được kiểm tra trực tiếp trong `venv`: nó dùng `httpx`, còn mã nguồn nhánh mới trên GitHub đã đổi một số transport/dependency, nên cập nhật phiên bản phải rà soát lại và chạy test trước khi sử dụng.

## Kiểm thử và giới hạn

`venv/bin/python tests/test_gemini_web_http_route.py` đã kiểm thử mock chat, SSE, ảnh thường, ảnh tham chiếu, chỉnh ảnh, task idempotency, kiểm tra phiên không gửi AI, quản lý nhiều tài khoản, phân quyền admin, mã hóa, ngắt kết nối, lỗi truyền mạng và guard chống chuyển Gemini/Veo sang Muse. `tests/test_gemini_image_http_route.py` kiểm tra API ảnh Gemini cũ. Các kiểm thử khác liên quan ChatGPT OAuth/Web/Codex cũng dùng mock.

**Chưa có xác nhận tạo nội dung thực tế.** Không gọi Google để tạo chữ/ảnh/video trong quá trình triển khai. Việc tài khoản Plus/Pro có quyền tạo ảnh, chỉnh ảnh từ ảnh gốc, tải ảnh đầy đủ, tạo video Veo hoặc hoạt động qua proxy cụ thể chỉ có thể biết sau khi người dùng chủ động kiểm thử. `GeminiClient` có parser ảnh và video, nhưng không đồng nghĩa có endpoint Veo ổn định có thể sử dụng từ tài khoản này. CAPTCHA và các biện pháp bảo mật của Google phải được giải quyết bằng đăng nhập thủ công; không có cơ chế vượt qua.
