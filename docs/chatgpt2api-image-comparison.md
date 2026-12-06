# Đối chiếu tạo ảnh ChatGPT2API và mac2API — 30/11/2026

Nguồn: ChatGPT2API upstream commit `caa25f4708c9d672e940d8b400a254fd0b01f0a3` trong `third_party/chatgpt2api` (AGPL-3.0-only); đối chiếu mã mac2API trực tiếp trên máy. Không phát sinh tác vụ tạo AI thật.

## Đường tạo ảnh ChatGPT2API

- ChatGPT Web HTTP: `api/ai.py` → `services/protocol/openai_v1_image_generations.py:handle()` → `services/protocol/conversation.py:stream_image_outputs_with_pool()` → `_generate_single_image()` → `stream_image_outputs()` → `services/openai_backend_api.py:OpenAIBackendAPI`. Sử dụng access token Web, luồng chuẩn bị qua `/backend-api/sentinel/chat-requirements` và `/backend-api/f/conversation/prepare`, sau đó chạy tạo ảnh, poll, tải ảnh. Upstream có pool tài khoản, quota, quản lý tác vụ đồng thời và đổi tài khoản khi lỗi.
- Codex HTTP: với `codex-gpt-image-2`, upstream gọi `/backend-api/codex/responses` và gửi công cụ `image_generation`. `OpenAIBackendAPI._ensure_codex_source_account()` yêu cầu tài khoản có `source_type=codex`.
- Model mặc định tạo ảnh của ChatGPT2API gốc là `gpt-image-2` (được ánh xạ nội bộ tới model slug `gpt-5-3`); `gpt-image-2.6` đi qua model slug `auto`.

## Khác biệt mac2API và bản sửa

- OAuth OSS (Client ID `oaiapp_…`, scope `resource.invoke`, `chatgpt.tokens.use.direct`) chạy trên `https://api.openai.com/v1/responses` cho văn bản; nó **không phải** access token ChatGPT Web hoặc Codex image backend. Tài liệu OpenAI Sign in with ChatGPT Preview limitations xác nhận công cụ image generation không được hỗ trợ qua quyền dùng gói OAuth OSS này: https://developers.openai.com/siwc/token-sharing-open-source/preview-limitations.
- Adapter ChatGPT2API nhúng trước đó dùng model ảnh cứng `gpt-image-2.6`, bypass collector upstream và chỉ GET danh sách model để coi phiên đủ quyền ảnh. Bản hiện tại khớp mặc định `gpt-image-2`, gọi `collect_image_outputs()` và thêm `get_user_info()` đọc trạng thái/quota ảnh. Không dùng GET model đơn lẻ làm bằng chứng đã có quyền tạo ảnh.
- Giữ chính sách **một lần gửi**: không chạy lại POST ảnh khi chưa biết upstream đã nhận chưa. Không tự chuyển OAuth OSS token sang các endpoint ChatGPT Web tư nhân, không chạy server ChatGPT2API thứ hai.

## Bằng chứng vận hành ở bản ChatGPT2API độc lập trên máy

Tại thời điểm kiểm tra 30/11/2026: file `runtimeData/mac2api/chatgpt2api-service/data/chatgpt2api.db` có `accounts=0`, `call_records=0`; `service.log` hiện tại không có bản ghi `/v1/images/generations` hoặc `image_generation`. Đây là mô tả **các dữ liệu đang còn giữ**, không phủ định khả năng tạo ảnh của ChatGPT2API ở môi trường khác hoặc lịch sử cũ đã dọn.

## Kết luận

mac2API hiện có OAuth OSS văn bản đã xác minh nhưng chưa có tài khoản Web/Codex image riêng được xác minh. Mã nguồn và đường API tạo ảnh HTTP đã tích hợp, kiểm thử offline thành công; **chưa có kiểm chứng tạo ảnh thật** hoặc quyền tạo ảnh HTTP bằng OAuth hiện tại.
