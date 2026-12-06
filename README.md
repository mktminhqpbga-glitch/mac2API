# MUSE2API

Bản tổng hợp mac2API 1.6.33 gồm mã máy chủ, bảng quản trị, tiện ích Chrome/Edge 1.0.15 và các adapter MacFlow/Toonflow. [Nhật ký phiên bản](CHANGELOG.md)

MUSE2API cung cấp API kiểu OpenAI để gọi các tính năng chat, tạo ảnh và tạo video của [Muse.ai](https://muse.ai/). Máy chủ Python chạy FastAPI và điều khiển Chromium qua Chrome DevTools Protocol (CDP). Muse.ai thực hiện việc tạo nội dung. Dịch vụ quản lý cookie, hàng đợi, tài khoản, proxy và kết quả tải về.

## Chạy trực tiếp trên Mac

Giải nén cả gói và mở Terminal tại thư mục chứa `app.py`, `admin.html` và `start-mac2api.command`. Cài thư viện lần đầu rồi khởi động dịch vụ.

```bash
python3 -m venv venv
venv/bin/python -m pip install -r requirements.txt
bash start-mac2api.command
```

Mở địa chỉ Terminal in ra, mặc định là [http://127.0.0.1:18610/admin](http://127.0.0.1:18610/admin). Nếu cổng đang được dùng, chờ tác vụ của bản cũ kết thúc rồi dừng tiến trình đó trước khi chạy lại.

Nếu bạn để trống khóa quản trị, mở tệp `data/admin-key.json` tại đường dẫn Terminal in ra và sao chép giá trị `key`. Khóa tự tạo và khóa đã đổi trong bảng quản trị được lưu trong thư mục dữ liệu để dùng lại sau khi khởi động.

Khi mac2API đang chạy, mở tab Terminal khác trong cùng thư mục và chạy `bash start-mac2api.command --copy-admin-key` để xác minh và sao chép khóa. Nếu đã đặt `MUSE2API_HOME` lúc khởi động, dùng cùng giá trị khi chạy lệnh này.

Để dùng lại cấu hình và dữ liệu, đặt `MUSE2API_HOME` thành thư mục chứa `.env` và `data/` của bản cũ khi chạy lệnh khởi động. Bảng quản trị vẫn được đọc từ thư mục mã mới.

```bash
MUSE2API_HOME="/duong/dan/ban-cu" bash start-mac2api.command
```

## Triển khai bằng Docker Compose

Docker Compose là cách được khuyến nghị. Image đã có Chromium và FFmpeg.

```bash
git clone https://github.com/mktminhqpbga-glitch/mac2API.git
cd mac2API
cp .env.example .env
```

Điền `MUSE2API_KEY` của bạn trong `.env`, rồi khởi động:

```bash
docker compose up -d
```

Mở `http://<máy-chủ>:18610/admin` và nhập API Key. Kiểm tra `/healthz` để xác nhận HTTP hoạt động và `/readyz` để xem có tài khoản Muse đang bật hay chưa.

Docker Compose giữ dữ liệu trong `data/` và giữ hồ sơ trình duyệt trong volume `browser-profiles`. Khi cập nhật, dựng lại image với `docker compose up -d --build`.

## Triển khai trực tiếp trên Debian hoặc Ubuntu

```bash
sudo apt-get update
sudo apt-get install -y chromium ffmpeg fonts-wqy-zenhei python3 python3-pip python3-venv
python3 -m venv venv
venv/bin/pip install -r requirements.txt
venv/bin/python -m uvicorn app:app --host 127.0.0.1 --port 18610
```

Nếu Chromium nằm ngoài PATH, đặt `MUSE2API_CHROMIUM` thành đường dẫn đến tệp thực thi. Để chạy dưới systemd, điều chỉnh đường dẫn và người dùng trong [tệp dịch vụ mẫu](deploy/muse2api.service). Nếu dùng Nginx, tham khảo [cấu hình mẫu](deploy/nginx.example.conf). Đặt `proxy_read_timeout` và `proxy_send_timeout` thành `600s`, tắt `proxy_buffering` cho phản hồi SSE và đặt giới hạn kích thước tải lên theo nhu cầu.

## Nhập tài khoản Muse

1. Trong **Muse → Tiện ích nhập tài khoản Muse**, tải tiện ích rồi nạp thư mục giải nén vào Chrome hoặc Edge.
2. Đăng nhập Muse.ai và mở tiện ích **v1.0.15** trong chính cửa sổ đó. Với chế độ ẩn danh hoặc InPrivate, hãy cấp quyền chạy tiện ích trong chế độ tương ứng.
3. Điền địa chỉ dịch vụ và khóa quản trị. Bấm **Kiểm tra kết nối**, rồi **Muse** để nhập tài khoản.
4. Trong mục **Muse**, bấm **Kiểm tra** để mở Muse bằng Chromium trên máy chủ và xác minh phiên.

Cookie bắt buộc là `hatch_sess`. `hatch_vml` và `hatch_gw` có thể vắng mặt. Bạn cũng có thể dùng [tập lệnh Tampermonkey](tools/muse2api_cookie_importer.user.js), [tập lệnh Python](tools/get_muse_cookie.py) hoặc biểu mẫu dán cookie trong bảng quản trị. Sau khi cập nhật máy chủ, hãy tải lại tiện ích đã giải nén trong từng hồ sơ trình duyệt.

## Proxy theo tài khoản

Trong mục **Quản lý tài khoản**, mở **Proxy** bên cạnh tài khoản và chọn **Dùng proxy**. Máy chạy dịch vụ phải truy cập được endpoint HTTP, SOCKS5 hoặc SOCKS5h. Bạn có thể dán dạng `IP:PORT:USER:PASS` cho proxy HTTP (ví dụ `192.0.2.10:8080:user:pass`), dán URL đầy đủ hoặc điền thông tin xác thực riêng. Với định dạng bốn phần, mật khẩu được đọc nguyên văn, kể cả dấu hai chấm. Với SOCKS5, dùng URL có tiền tố `socks5://` hoặc `socks5h://`. Mã hóa phần trăm các ký tự đặc biệt trong thông tin đăng nhập khi đặt chúng trong URL. Endpoint proxy HTTPS, VLESS, VMess và liên kết đăng ký cần một cổng HTTP hoặc SOCKS5 trung gian.

1. Bấm **Kiểm tra kết nối** trước khi lưu. Kết quả ghi riêng kết nối proxy, IP đầu ra và phiên Muse. HTTP 407 nghĩa là proxy từ chối xác thực. Hãy kiểm tra tên đăng nhập và mật khẩu.
2. Bấm **Lưu** để áp dụng cho yêu cầu tiếp theo.
3. Bấm **Kiểm tra** trên tài khoản để xác minh tải được ô chat trong Chromium.

Chat, ảnh, video, tải xuống trong trình duyệt, hạn mức và duy trì phiên dùng proxy của tài khoản. Nếu proxy gặp lỗi, dịch vụ báo lỗi và giữ nguyên tuyến kết nối. Việc tải tệp tham chiếu từ URL bên ngoài có thể đi theo tuyến khác vì được thực hiện trước khi chọn tài khoản. Địa chỉ `127.0.0.1` là máy chạy MUSE2API. API trả HTTP 409 nếu tài khoản đang bận khi đổi proxy.

Gọi API quản trị bằng `Authorization: Bearer <key>`. `PATCH /admin/accounts/{account_id}` nhận `{"proxy":{"server":"socks5://proxy.example.com:1080","username":"user","password":"password"}}`. Giá trị `{"proxy":null}` xóa proxy. `POST /admin/accounts/{account_id}/proxy/test` kiểm tra cấu hình đã lưu hoặc đối tượng `proxy` gửi kèm. Khi địa chỉ và tên đăng nhập giữ nguyên, để trống mật khẩu để giữ mật khẩu đã lưu.

## Gọi API

Mở **API đầu ra** trong trang Muse, ChatGPT hoặc Gemini để lấy Base URL và tạo khóa người dùng `m2c_…`. Xem [tài liệu API mac2API v1](MAC2API_API_CONTRACT_TESTS.md) để kiểm tra kết nối, thử chat, gửi ảnh hoặc video và tải tệp kết quả. Dùng cùng tài liệu khi nhập các nhà cung cấp media vào Toonflow hoặc MacFlow.

## Ngôn ngữ chỉ dẫn Muse

Trong **Muse → Cài đặt nâng cao**, chọn **Ngôn ngữ chỉ dẫn Muse** rồi bấm **Lưu ngôn ngữ chỉ dẫn**. Có ba lựa chọn là tiếng Việt (mặc định), tiếng Anh và tiếng Trung. Cài đặt lưu trong `data/muse-prompt.json`, áp dụng cho yêu cầu Muse mới và giữ nguyên prompt đầu vào. Phần chỉ dẫn tạo ảnh/video đề nghị Muse xác nhận bằng ngôn ngữ đã chọn. Muse tự quyết định lời đáp thực tế. Chat chỉ có một tin nhắn người dùng vẫn gửi trực tiếp. Khóa và tin nhắn gửi tới OpenAI hoặc Gemini sử dụng luồng riêng.

## Bảng quản trị API

### Luồng tự động

1. Mở **Luồng tự động**. Nhập nội dung và ngữ cảnh chung. Ví dụ `[Sản phẩm A] [Sản phẩm B]` tạo hai mục khi **Tách mỗi cụm [ ... ]** đang bật.
2. Thêm các bước theo thứ tự và chọn kết quả cần tạo ở mỗi bước. Ví dụ **Văn bản → Ảnh → Video**. Mỗi bước nhận nội dung của mục, ngữ cảnh chung, kết quả văn bản đã hoàn tất trước đó và chỉ dẫn riêng. Trong **Cài đặt nâng cao**, chọn mô hình, tỉ lệ, thời lượng hoặc dùng ảnh của bước trước khi bước hiện tại chạy qua Muse.
3. Bấm **Chạy luồng**. **Tiến độ** hiển thị từng mục và bước. **Tạm dừng** để bước đang chạy kết thúc rồi mới dừng. Nếu một bước lỗi, các bước sau của mục đó chờ và các mục khác vẫn chạy. Bấm **Chạy lại bước này** sau khi xử lý nguyên nhân.
4. Sao chép hoặc tải kết quả trong mục **Kết quả**. Dùng **Luồng đã lưu** để mở lại lần chạy trước. Bản nháp lưu trong trình duyệt và các lần chạy lưu trên máy chủ. Sau khi mac2API khởi động lại, bấm **Tiếp tục** để đọc lại biên nhận media. Bước văn bản bị gián đoạn cần xem lại rồi chạy lại thủ công.

### Tổng quan và lịch sử

Trang **Tổng quan** hiển thị trạng thái kết nối AI và báo cáo lượt API theo hôm nay, 7 ngày hoặc 30 ngày gần đây. Báo cáo gồm số lượt hoàn tất, ảnh tạo được, thời lượng video và token khi có số đo. Bảng khách hàng hiển thị lượt gọi gần nhất trong kỳ, tác vụ đang chờ hoặc chạy, tiền thu và hạn mức ngày đã dùng/còn lại theo mô hình. Bảng tài khoản AI dùng trạng thái và hạn mức đã ghi nhận, kèm thời điểm đọc hạn mức nếu có.

**Quyền sử dụng** quản lý quyền của từng khách hàng. **Lịch sử sử dụng** đối chiếu kết quả và chi phí, còn **Tác vụ** lọc yêu cầu ảnh và video theo nhà cung cấp, trạng thái hoặc mã. Bấm **Xem kết quả** ở **Lịch sử sử dụng** hoặc **Lượt gọi gần đây** để mở phản hồi đã lưu hoặc xem trước tệp. Quản trị viên có thể mở cả tệp ảnh/video còn trong kho của tác vụ bất đồng bộ. Phản hồi văn bản chỉ xem được nếu đã bật lưu nội dung lúc gọi và còn trong thời hạn lưu.

Chọn **API chính thức** để đặt model mặc định và lưu hoặc kiểm tra khóa OpenAI và Gemini. Khóa được cấp qua biến môi trường hiển thị nguồn cấu hình để quản trị viên biết cần đổi ở đâu. Trong **Thử API**, chọn **Khóa của người dùng**, nhập khóa của khách rồi bấm **Kiểm tra và tải mô hình** để kiểm tra đúng quyền trước khi gửi yêu cầu thử.

## Base URL dùng chung hoặc riêng theo nhà cung cấp

Dùng khóa mac2API có quyền gọi nhà cung cấp tương ứng. Thay `http://127.0.0.1:18610` bằng tên máy chủ đang chạy dịch vụ khi truy cập từ xa.

| Base URL | Mô-đun |
|---|---|
| `http://127.0.0.1:18610/v1` | Tất cả mô-đun. Chỉ định trường `model` để chọn dịch vụ |
| `http://127.0.0.1:18610/muse/v1` | Muse Text, Ảnh, Video |
| `http://127.0.0.1:18610/chatgpt/v1` | ChatGPT Văn bản, Ảnh |
| `http://127.0.0.1:18610/gemini/v1` | Gemini Web Text, Ảnh |

Mỗi địa chỉ riêng có `GET /models` và chỉ chấp nhận mô-đun phù hợp. Nếu bỏ `model`, API riêng tự chọn theo đường dẫn và loại tác vụ. Ví dụ, `POST /gemini/v1/chat/completions` mặc định dùng `gemini-web/text`. Tạo và thăm dò tác vụ ảnh với cùng Base URL. URL tải tệp kết quả vẫn có dạng `/v1/media/...`. Có thể nhập một trong các Base URL này vào trường **Base URL mac2API** của adapter MacFlow.

### Cấp khóa API cho nhiều người dùng

Để cấp khóa cho một nhà cung cấp, mở **Muse**, **ChatGPT** hoặc **Gemini Web** rồi bấm **Tạo khóa riêng** trong **API đầu ra**. Nhập tên khách, chọn tài khoản được phép dùng và xác nhận. Hộp thoại hiện địa chỉ riêng cùng khóa mới để sao chép vào MacFlow. Nếu đã đặt `MUSE2API_PUBLIC_BASE`, địa chỉ sao chép dùng tên máy chủ đó.

Trong bảng quản trị, mở **Khóa người dùng**, nhập tên rồi chọn nhà cung cấp và các tài khoản được dùng. Nhà cung cấp mới dùng các khả năng văn bản, ảnh và video theo cấu hình hiện có. Với ChatGPT và Gemini Web, chọn hồ sơ Chrome đã liên kết hoặc kết nối API chính thức của dịch vụ đó. OpenAI API và Gemini API dùng thông tin xác thực chính thức đã cấu hình trên máy chủ. Sao chép mã `m2c_…` ngay sau khi tạo và điền vào trường **API Key** trong MacFlow hoặc ứng dụng gọi API.

Bấm **Chỉnh sửa** để thay tên và quyền truy cập. Khóa đã giới hạn theo mô hình giữ phạm vi đang có. Nếu nhà cung cấp hiện một phần khả năng, bấm ô của nhà cung cấp để cấp thêm các khả năng đã cấu hình. **Cài đặt khóa** gồm hạn mức ngày, giá, trạng thái và số ngày lưu nội dung. Thay đổi quyền được áp dụng lúc chọn tài khoản và trước khi gửi nội dung. Tạm khóa hoặc bỏ quyền chặn yêu cầu chưa gửi. Yêu cầu đã gửi vẫn được theo dõi. **Đổi mã khóa** thay mã bí mật trên cùng một bản ghi và hết hiệu lực mã cũ cùng các liên kết ký cũ. **Thu hồi** vô hiệu hóa khóa vĩnh viễn và giữ lịch sử cho quản trị viên.

Mục **Lịch sử API** cho phép lọc theo khóa, mô hình, tài khoản, trạng thái và ngày. Chi tiết hiển thị tài khoản theo lần xử lý, thời gian, lỗi và mức sử dụng. API khách đọc lịch sử của chính khóa qua `GET /v1/usage` hoặc `GET /v1/usage/{id}`. Phản hồi tạo ảnh đồng bộ và chat có header `X-Mac2API-Usage-Id` để tra cứu. Tác vụ media bất đồng bộ dùng chính ID tác vụ. Có thể chọn lưu prompt và phản hồi dạng văn bản tối đa 30 ngày. Lịch sử media giữ số lượng tệp tham chiếu và có liên kết kết quả khi bật lưu nội dung và tệp vẫn còn trong kho.

Hạn mức ngày tính theo số yêu cầu được tiếp nhận cho từng mô hình và đặt lại lúc 00:00 giờ Việt Nam. Ảnh và video bất đồng bộ gửi lại với cùng `Idempotency-Key` dùng biên nhận cũ. Tiền thu và giá ước tính phía AI tính bằng VND theo mức giá lúc nhận yêu cầu. Số giây dùng thời lượng tệp video đã đo. Token dùng số liệu do API chính thức trả về. Tác vụ thất bại xác định có tiền thu 0 đồng. Tác vụ cần đối chiếu, tác vụ thiếu số liệu tính giá và chi phí AI chưa cấu hình hiện **Chưa xác định**.

Lịch sử nằm trong `data/api-usage.sqlite3`. Khi cập nhật, mac2API nhập dữ liệu vận hành của tác vụ media còn lưu từ phiên bản cũ. Khóa quản trị `m2a_…` vẫn dùng để vận hành dịch vụ và quản lý toàn bộ tác vụ.

Khóa người dùng chỉ xem được tác vụ của chính khóa đó. Tải tệp bằng URL đã ký hoặc Bearer của chủ tệp hay quản trị viên. Chữ ký có hiệu lực tối đa 7 ngày. Gọi lại API tác vụ để lấy URL mới nếu tệp vẫn còn. Khi thu hồi khóa người dùng, các URL ký cho khóa đó hết hiệu lực. URL quản trị chưa ký từ bản cũ có thể tải với Bearer quản trị hoặc lấy lại từ bảng điều khiển. Khi cần thời gian chuyển đổi, đặt `MUSE2API_ALLOW_LEGACY_PUBLIC_MEDIA=1` cho các URL quản trị cũ.

Dùng HTTPS khi gửi Bearer từ xa. Với proxy ngược, chuyển scheme qua proxy tin cậy để ứng dụng nhận biết HTTPS. Thêm từng origin được phép vào `MUSE2API_CORS_ORIGINS`, cách nhau bằng dấu phẩy. Bảng quản trị giữ khóa trong phiên của tab hiện tại.

Mỗi khóa có tối đa 20 yêu cầu `POST` mỗi phút và 2 yêu cầu `POST` đồng thời. Hàng đợi tạo ảnh chứa tối đa 20 tác vụ đang chờ hoặc chạy trên máy chủ, tối đa 4 tác vụ ảnh mỗi khóa. Hàng đợi video chứa tối đa 8 tác vụ, với ngưỡng 2 tác vụ media mỗi khóa khi nhận video. Việc đọc trạng thái dùng `GET`. Các khóa cùng chia sẻ tài khoản nhà cung cấp, hạn mức upstream, kho media và khe Chromium của tiến trình. Một máy chủ chạy một tiến trình ứng dụng trên mỗi thư mục dữ liệu để các khóa dùng chung trạng thái hàng đợi và giới hạn đồng thời.

## Kết nối ChatGPT và Gemini

Trong mac2API, mở **ChatGPT** hoặc **Gemini Web** và chọn cách kết nối mặc định. MacFlow dùng địa chỉ của mac2API và khóa người dùng do mac2API cấp.

| Dịch vụ | Địa chỉ riêng | Mô hình văn bản | Mô hình ảnh |
| --- | --- | --- | --- |
| ChatGPT | `/chatgpt/v1` | `chatgpt/text` | `chatgpt/image` |
| Gemini Web | `/gemini/v1` | `gemini-web/text` | `gemini-web/image` |

### Gọi API chính thức trực tiếp từ mac2API

1. Mở **Cài đặt nâng cao** trong mục **ChatGPT** hoặc **Gemini**. Chọn **OpenAI API trực tiếp** hoặc **Google Gemini API trực tiếp**.
2. Tạo và nhập khóa tại trang của nhà cung cấp. Nếu máy chủ đã đặt `OPENAI_API_KEY` hoặc `GEMINI_API_KEY`, mac2API dùng khóa đã đặt. [OpenAI Platform](https://platform.openai.com/api-keys) · [Google AI Studio](https://aistudio.google.com/apikey)
3. Bấm **Lưu và kiểm tra kết nối**. mac2API kiểm tra quyền đọc mô hình văn bản và ảnh trước khi kích hoạt cấu hình mới. Dùng **Thử API** để gửi tác vụ đầu tiên.
4. Với khóa MacFlow đã giới hạn theo tài khoản, dùng **Sửa** trong mục **Quyền sử dụng** để cấp **OpenAI API** hoặc **Google Gemini API**.

Lượt gọi qua kết nối trực tiếp được tính theo tài khoản API của nhà cung cấp. Mục **Cài đặt mô hình** cho phép đổi mô hình văn bản và ảnh. Mô hình ảnh mặc định là `gpt-image-1.5` cho OpenAI và `gemini-2.5-flash-image` cho Gemini. Cách kết nối mặc định áp dụng cho quản trị viên và khóa chỉ phân quyền theo nhà cung cấp. Khóa đã chọn tài khoản cụ thể chỉ dùng tài khoản được cấp.

### Đăng nhập ChatGPT trực tiếp bằng OAuth (không qua ChatGPT2API)

Mở **ChatGPT → Cài đặt nâng cao → Đăng nhập ChatGPT trực tiếp**, bấm
**Đăng nhập bằng ChatGPT**. Trình duyệt hiện tại chỉ được dùng để xác thực
trên `auth.openai.com`. OpenAI chuyển hướng về
`http://127.0.0.1:18610/auth/callback`; mac2API tự kiểm tra OAuth
`state`, PKCE và chữ ký ID token, nhận access/refresh token rồi lưu
an toàn. Giao diện tự cập nhật trạng thái, không cần dán token hay callback.
Luồng dành cho ứng dụng mã nguồn mở chạy cục bộ đăng ký
`dynamic_agent_client` lần đầu, lưu client ID được cấp và host ID cố định
cho lần đăng nhập sau; không yêu cầu API key OpenAI riêng.

* Việc đăng nhập có thể hoàn tất nhưng chưa được cấp quyền
  `chatgpt.tokens.use.direct`. mac2API **không tự kích hoạt** nếu chưa
  được cấp quyền và chưa xác nhận danh sách model bằng GET
  `https://api.openai.com/v1/models`. Kiểm thử này **không gọi tạo nội dung**.
* Sau khi có phiên sẵn sàng, nút **Dùng kết nối HTTP trực tiếp cho văn bản**
  sẽ sao lưu `api-clients.json`, chuyển riêng quyền
  `chatgpt/text` từ Chrome sang `chatgpt-native:pool` và không tự chuyển
  về Chrome nếu HTTP lỗi. **Tạo ảnh vẫn dùng kết nối Chrome hiện tại**,
  vì luồng chia sẻ hạn mức ChatGPT chưa hỗ trợ công cụ tạo ảnh.
* Lệnh văn bản dùng `POST https://api.openai.com/v1/responses` với
  `store:false`, `stream:true` và model có trong danh sách của tài khoản.
  Mỗi lần chỉ một tác vụ; kết quả chưa rõ không được gửi lại tự động.
  Yêu cầu OpenAI Chat Completions có `tools` kiểu `function` được chuyển
  thành namespace tool của Responses API. mac2API chuyển cả `tool_calls`
  theo SSE và `function_call_output` ở lượt tiếp theo, **không tự chạy
  công cụ**: ứng dụng khách thực thi và gửi kết quả về. Những công cụ
  không được OAuth hỗ trợ (như hosted MCP, file_search, image_generation)
  sẽ báo lỗi rõ ràng, không bị tự động bỏ đi. Kiểm thử offline:
  `venv/bin/python tests/test_native_chatgpt_tools.py`.
* Tài khoản, client ID được cấp và refresh token lưu trong
  `data/chatgpt-native-accounts.json` (quyền `0600`), không trả token
  ra trang quản trị. Khoá `m2c_…`, Muse và Gemini không đổi.

Đây là quyền truy cập theo gói ChatGPT nếu tài khoản đủ điều kiện và
cho phép chia sẻ hạn mức, **không phải API key tính phí chính thức**.
Mọi kiểm thử tự động trong repo đều offline, không gửi prompt thật.
Tài liệu OpenAI:
`https://developers.openai.com/siwc/token-sharing-open-source/sign-in`.

### Tạo ảnh ChatGPT qua Codex CLI OAuth — không cần Chrome khi gửi lệnh

mac2API có thể sử dụng **phiên ChatGPT đã đăng nhập bằng Codex CLI**
để gửi ảnh trực tiếp tới endpoint Codex Images HTTP nội bộ
`https://chatgpt.com/backend-api/codex/images/generations`.
Đây là luồng khác với quyền OAuth OSS dùng Responses API cho văn bản.
Không cần nhập API key tính phí, không cần chạy ChatGPT2API ngoài, không mở
tab Chrome khi tạo ảnh. **Bản này chưa gửi ảnh thật để kiểm tra quyền**.
Đường Codex Images không phải API công khai có cam kết ổn định.

- Đăng nhập Codex CLI bằng ChatGPT một lần (nếu chưa có):
  `codex login`. mac2API đọc `~/.codex/auth.json` (hoặc
  `$CODEX_HOME/auth.json`) có quyền `0600`, chỉ đọc, không sửa file,
  không sao chép token vào dữ liệu mac2API.
- Mở **ChatGPT → Cài đặt nâng cao → Tạo ảnh HTTP bằng tài khoản ChatGPT
  (Codex CLI)**. Bấm **Ưu tiên ảnh qua Codex HTTP**. Văn bản OAuth giữ
  nguyên. mac2API sao lưu `api-clients.json` rồi cập nhật riêng quyền
  `chatgpt/image` đang cấp cho tiện ích Chrome sang `chatgpt-codex:image`;
  không chỉnh quyền Muse, Gemini hoặc `chatgpt/text`.
- Gọi `POST /chatgpt/v1/images/generations` với
  `{"model":"chatgpt/image","prompt":"..."}` theo API mac2API.
  Tạo ảnh trả về tệp media như trước, hoặc `b64_json` nếu yêu cầu.
  mac2API không tự retry POST ảnh khi hết hạn, timeout hoặc chưa xác định
  backend đã nhận lệnh.
- Khi token Codex CLI hết hạn, mac2API **dừng trước khi gửi** thay vì
  tự mở Chrome hoặc đổi sang phiên OAuth văn bản không tương thích.
  Đăng nhập/gia hạn lại trong Codex CLI rồi kiểm tra trạng thái.

Chỉ **đọc thấy** một phiên Codex CLI không làm mac2API tự đổi đường
tạo ảnh đang hoạt động. Phải chọn nút ưu tiên HTTP riêng; trạng thái
được lưu trong `runtimeData/mac2api/data/chatgpt-codex-image.enabled`.
Điều này bảo vệ các tác vụ tạo ảnh đang dùng Chrome cho đến khi người
dùng quyết định bật đường Codex chưa được kiểm tra bằng ảnh thật.

Các bước trên chỉ sẵn sàng gửi nếu Codex CLI đang có phiên ChatGPT hợp lệ
trên máy; quyền tạo ảnh thực tế còn phụ thuộc tài khoản và endpoint.
Chi tiết kiểm thử: `venv/bin/python tests/test_codex_image_http.py`.
Nguồn tham khảo upstream: `openai/codex` mục
`codex-rs/codex-api/src/endpoint/images.rs`.

### ChatGPT Web HTTP nhúng từ ChatGPT2API (AGPL-3.0-only)

mac2API có thêm lựa chọn **ChatGPT Web HTTP (nhúng AGPL-3.0)**. Tính năng
này sử dụng mã nguồn ChatGPT2API trực tiếp trong **cùng tiến trình Python
trên cổng 18610**; **không** chạy dịch vụ nền ChatGPT2API, không gọi cổng
3180 và không tự mở một phiên Chrome khác để xử lý nội dung.
**Toàn bộ 427 tệp nguồn được Git theo dõi** ở bản upstream cố định
đã được đưa vào `third_party/chatgpt2api/`, gồm mã backend, API,
Vue frontend, tài liệu, cấu hình build, giấy phép và NOTICE.
Danh sách từng tệp nằm trong `UPSTREAM_FILES.txt`. Chỉ phần backend Web
HTTP/OAuth cần thiết được nạp vào mac2API; không khởi chạy giao diện
quản trị hoặc server riêng của upstream.

mac2API đã nối `chatgpt/text` và `chatgpt/image` tới adapter
ChatGPT Web nhúng (ảnh dùng pipeline `gpt-image-2.6` của upstream).
Route `POST /chatgpt/v1/images/generations` được kiểm thử offline với
ảnh giả lập qua API của mac2API, không cần Chrome và không gọi AI thật.
**Chỉ sử dụng được tạo ảnh Web HTTP thực tế khi có một phiên ChatGPT Web
riêng đã được xác minh.** Token OAuth OSS dành cho văn bản không được
tự chuyển sang backend Web ảnh; nếu chưa có phiên, mac2API trả lỗi rõ
ràng và giữ cấu hình hiện có.

**Cảnh báo xác thực (30/11/2026):** phương thức đăng nhập Web HTTP của
ChatGPT2API dùng OAuth Client ID của OpenAI Platform và callback
`platform.openai.com/auth/callback`. Với mac2API, màn hình OpenAI báo
“Mã token xác thực của bạn không còn hợp lệ” ngay khi đăng nhập, trước
khi máy chủ nhận callback. Tạo liên kết mới hoặc xóa token ở mac2API không
chữa được việc OpenAI từ chối bước này. Không nên tiếp tục thử nhiều lần.
Giao diện chuyển **Đăng nhập ChatGPT (OAuth chính thức)** lên thành hành
động chính; người dùng chỉ có thể thử cách Web không chính thức sau khi
chủ động mở mục thử nghiệm. OAuth chính thức dùng client ID đăng ký riêng,
chỉ áp dụng cho văn bản; tạo ảnh tiếp tục qua Chrome.

Để kiểm tra hoặc kích hoạt: mở **ChatGPT → Cài đặt nâng cao → ChatGPT Web
HTTP nhúng (thử nghiệm)**. Nếu tài khoản ChatGPT Web đã liên kết, nhấn
**Kiểm tra phiên** (chỉ GET danh sách model, không tạo nội dung).
Sau khi phiên được xác minh, nhấn **Kích hoạt ChatGPT Web cho văn bản và
ảnh**. mac2API sao lưu `api-clients.json`, chỉ chuyển quyền
ChatGPT đã liên kết sang `chatgpt-web:pool`, giữ nguyên khóa `m2c_…`
cùng Muse/Gemini. Nếu chưa có phiên Web và OpenAI từ chối đăng nhập,
**không nên thử mã OAuth Platform lặp đi lặp lại**. Dùng OAuth OSS cho
văn bản và kết nối Chrome đã mở cho ảnh cho tới khi có phương thức
xác thực Web hợp lệ.

Giao thức ChatGPT Web là **không chính thức**: có thể yêu cầu CAPTCHA,
thay đổi endpoint, giới hạn tài khoản hoặc trả lỗi không xác định. mac2API
không vượt qua bước xác minh của website và **không tự POST lại** khi
không biết upstream đã nhận tác vụ hay chưa. Kiểm thử offline dùng
mô phỏng thay vì gọi tác vụ trả phí; không thể xác nhận hoạt động với tài
khoản thật cho đến khi người dùng chủ động đăng nhập.

**Giấy phép và mã nguồn:** ChatGPT2API (Copyright 2026 yukkcat và các
đóng góp viên) được tích hợp từ commit
`caa25f4708c9d672e940d8b400a254fd0b01f0a3` theo
**GNU AGPL-3.0-only**, kèm NOTICE ghi nhận các phần MIT upstream.
Giấy phép và mã nguồn nguyên gốc trong `third_party/chatgpt2api/`;
các thay đổi tích hợp được ghi trong `NOTICE_CHATGPT_WEB.md`.
Tính năng mạng của bản tích hợp chịu các nghĩa vụ AGPL-3.0, bao gồm
việc cung cấp mã nguồn tương ứng cho người tương tác qua mạng; bản
mã nguồn hiện tại có tại:
`http://127.0.0.1:18610/legal/chatgpt-web/source`.
Giấy phép: `/legal/chatgpt-web/license`, bản quyền:
`/legal/chatgpt-web/notice`. Mã mac2API có trước khi tích hợp giữ
nguyên thông báo MIT trong `LICENSE`. Không push hoặc phát hành tự động.

### Dùng tài khoản web đã đăng nhập

**Gemini Web2API HTTP nhúng, nhiều tài khoản:** Vào **Gemini → Cài đặt nâng cao →
Gemini Web2API HTTP trực tiếp**, thêm cookie phiên của tài khoản Google do bạn
chủ động cung cấp, kiểm tra trạng thái rồi kích hoạt. Chế độ này hỗ trợ tuyến
chat/stream, ảnh và ảnh tham chiếu/chỉnh ảnh qua HTTP trong cùng tiến trình Python,
không cần Google AI Studio API key hoặc Chrome lúc gửi tác vụ; Veo hiện trả `501`
vì chưa xác minh được khả năng tạo video. Xem [chi tiết nghiên cứu, triển khai
và kiểm thử](docs/gemini-web-http.md). Bộ kết nối ảnh Gemini HTTP một tài khoản
dưới đây vẫn được giữ để tương thích với cấu hình đã sử dụng.

#### Tạo ảnh Gemini Web HTTP — không mở tab Chrome khi gửi

mac2API tích hợp adapter Gemini Web HTTP bằng thư viện `gemini-webapi==1.21.0`
(giao thức Google Gemini Web không chính thức, **không** dùng Gemini API key).
Khác với ChatGPT Codex OAuth, Gemini Web cần cookie phiên của chính
tài khoản Google đang đăng nhập. Cookie `__Secure-1PSID` (và tùy chọn
`__Secure-1PSIDTS`) chỉ được đồng bộ **khi người dùng chọn**.
Không tự đọc, gửi hoặc đồng bộ cookie ngầm. Không cần Chrome đang chạy khi
gửi lệnh ảnh nếu phiên HTTP tiếp tục hợp lệ.

1. Cài/tải lại tiện ích **1.0.15** vào chính Chrome Profile đang dùng.
   Đăng nhập `https://gemini.google.com/app` trong Chrome.
2. Mở popup tiện ích ở tab Gemini, nhập địa chỉ và khóa quản trị mac2API
   như trước, bấm **Đồng bộ phiên Gemini HTTP (không cần mở tab khi tạo ảnh)**.
   Tiện ích chỉ chuyển hai cookie phiên kể trên về `127.0.0.1:18610`,
   không gửi chúng ra máy chủ khác. Nếu không dùng tiện ích, có biểu mẫu
   nhập cookie thủ công tại **Gemini → Cài đặt nâng cao**.
3. Trong mac2API, vào **Gemini → Cài đặt nâng cao**, bấm
   **Kiểm tra kết nối HTTP**, rồi **Ưu tiên ảnh Gemini qua HTTP**.
   mac2API giữ kết nối văn bản hiện tại, sao lưu các khóa `m2c_` có
   phân quyền Gemini và chỉ chuyển `gemini-web/image` sang
   `gemini-web:http-image`. Không thay đổi Muse hoặc ChatGPT.
4. Tạo ảnh bằng model `gemini-web/image` tại **Thử API** hoặc qua
   `POST /gemini/v1/images/generations`. Yêu cầu được gửi qua HTTPS trực
   tiếp trong tiến trình mac2API và chỉ gửi một lần. Nếu Google chặn
   tải tệp ảnh HTTP (ví dụ HTTP 403), mac2API báo lỗi có thể kiểm tra,
   không tự mở Chrome, không gửi trùng yêu cầu.

**Lưu ý:** Thư viện Gemini Web HTTP không chính thức; Google có thể thay đổi
giao thức, captcha hoặc ngăn tải ảnh ngoài trình duyệt. Kiểm thử tự động
chỉ mô phỏng giao thức, **chưa khẳng định tạo ảnh thật** trên tài khoản của
người dùng. Không có tác vụ AI có phí nào được gọi trong quá trình tích hợp.
Cookie chỉ lưu trong `runtimeData/mac2api/data/gemini-image-http.json`
với quyền `0600`, không trả lại qua API quản trị. Có nút
**Xóa phiên HTTP đã lưu** để thu hồi bản sao cục bộ.

1. Trong mục **ChatGPT** hoặc **Gemini**, mở **Cài đặt nâng cao**. Chọn và lưu **Tài khoản web** nếu đang dùng cách kết nối khác. Chọn **Tải tiện ích Chrome** rồi cài hoặc tải lại tiện ích **1.0.15**.
2. Mở `chatgpt.com` hoặc `gemini.google.com` đã đăng nhập trong cửa sổ Chrome thường, trên cùng máy chạy mac2API. Mở tiện ích, dán khóa quản trị mac2API rồi bấm **ChatGPT** hoặc **Gemini**. Địa chỉ mặc định của tiện ích là `http://127.0.0.1:18610`.
3. Trong **Khóa người dùng**, cấp quyền cho hồ sơ đã liên kết. Giữ Chrome mở khi xử lý tác vụ và dùng **Thử API** để kiểm tra văn bản hoặc ảnh.

Tiện ích mở tab riêng cho mỗi tác vụ, gửi vào ô chat của phiên đang đăng nhập và đọc kết quả. Chế độ này dùng quyền tạo nội dung của hồ sơ Chrome đã liên kết.

### Dùng cấu hình dịch vụ ngoài đã lưu

Các máy đã cấu hình ChatGPT2API hoặc Gemini Web To API có thể chỉnh sửa địa chỉ, khóa và mô hình qua lựa chọn **dịch vụ ngoài đã lưu** trong **Cài đặt nâng cao**.

### Kết nối qua Chrome DevTools

Máy có Chrome 144 trở lên có thể dùng luồng Chrome DevTools sẵn có. Bật gỡ lỗi từ xa tại `chrome://inspect/#remote-debugging`, mở **Kết nối qua Chrome DevTools** trong tab dịch vụ của mac2API và bấm **Kết nối Chrome → Cho phép**. Trong **Tùy chọn kết nối nâng cao** của tiện ích, bỏ chọn chế độ chạy trực tiếp trước khi bấm **Gemini** để xác minh tab đã đăng nhập. Cấu hình cổng cục bộ `MUSE2API_WEB_CDP_PORT` cũng được hỗ trợ.

Khi kết nối qua Chrome, ChatGPT và Gemini tạo một ảnh từ mô tả tùy quyền của tài khoản, và trả lời khi nội dung đã hoàn tất. Mỗi yêu cầu mở và đóng tab riêng. mac2API xóa bản nháp và kiểm tra ô nhập trước khi gửi. Muse thử mở một phiên riêng mới nếu vẫn còn tệp hoặc nội dung cũ. Nếu còn bị kẹt, tác vụ dừng và giải thích trong phần **Chi tiết lỗi**. Chỉ các tệp trong ô nhập của tác vụ mới được dọn.

### Hồ sơ riêng và proxy cho ChatGPT hoặc Gemini

1. Mở **ChatGPT** hoặc **Gemini**, nhập tên rồi bấm **Thêm hồ sơ**. Nếu đang dùng cách kết nối khác, chọn và lưu **Tài khoản web** trong **Cài đặt nâng cao**.
2. Bấm **Đăng nhập** trên dòng hồ sơ mới. Đăng nhập trong cửa sổ Chromium mà mac2API mở trên máy đang chạy ứng dụng.
3. Quay lại bảng điều khiển, bấm **Kiểm tra** rồi bấm **Bật**. Khi thấy **Sẵn sàng**, mở **Thử API** để gửi một yêu cầu. Phiên được lưu trong thư mục `web-accounts` dưới `MUSE2API_PROFILE_ROOT`.

Nếu cần proxy, mở **Cài đặt tài khoản → Proxy** trên dòng hồ sơ. Kiểm tra lại phiên sau khi đổi proxy. Để chuyển một hồ sơ đã liên kết qua tiện ích sang hồ sơ riêng và giữ quyền đã cấp cho khóa người dùng, mở **Cài đặt nâng cao** rồi bấm **Proxy** trên dòng tài khoản của tiện ích.

Khi có hồ sơ tiện ích đang kết nối và được cấp quyền, mac2API ưu tiên các hồ sơ này. Khi chưa có hồ sơ tiện ích phù hợp, mac2API dùng kho Chromium hoặc kết nối DevTools theo cấu hình và quyền của khóa. Để khóa khách hàng chỉ chạy qua một proxy cụ thể, chọn đúng hồ sơ đó khi cấp quyền.

Để thêm media trong MacFlow/Toonflow, nhập tệp theo dịch vụ bạn muốn dùng.

- Muse **2.0.12** tạo ảnh, video, nhận tối đa 20 ảnh cho tác vụ ảnh hoặc một khung đầu cho video. Base URL mặc định là `http://127.0.0.1:18610/muse/v1`. [mac2ApiMuse.ts](adapters/2.0.7/mac2ApiMuse.ts)
- ChatGPT Web **2.0.9** tạo ảnh từ mô tả. Base URL mặc định là `http://127.0.0.1:18610/chatgpt/v1`. [mac2ApiChatGpt.ts](adapters/2.0.7/mac2ApiChatGpt.ts)
- Gemini Web **2.0.9** tạo ảnh từ mô tả. Base URL mặc định là `http://127.0.0.1:18610/gemini/v1`. [mac2ApiGemini.ts](adapters/2.0.7/mac2ApiGemini.ts)

Trong mac2API, bấm **Tạo khóa riêng** ở trang dịch vụ rồi nhập khóa `m2c_…` vào nhà cung cấp tương ứng trong Toonflow. Chép Base URL từ mục **API đầu ra** nếu mac2API chạy ở địa chỉ khác. Giữ Base URL gốc khi tiếp tục một tác vụ đã lưu.

Tỷ lệ, độ phân giải và thời lượng video tùy chỉnh được gửi dưới dạng lựa chọn mong muốn của tác vụ. Kích thước và thời lượng thực tế do nhà cung cấp trả về. Adapter tải tệp từ mac2API, nhận diện định dạng từ dữ liệu tệp rồi trả ảnh hoặc video cho Toonflow. Khi host hỗ trợ khôi phục, adapter lưu mã yêu cầu trước khi gửi và mã tác vụ ngay sau khi nhận biên nhận.

Các mô-đun chat dùng cấu hình nhà cung cấp văn bản với giao thức OpenAI Chat Completions. Cấu hình media tổng hợp cũ dùng tệp riêng. [mac2Api.ts](adapters/mac2Api.ts)

## Tương thích với kết nối API chính thức đã có

Các model dạng `openai/<model>` và `gemini/<model>` dành cho ứng dụng đã cấu hình khóa API chính thức. Các lệnh gọi này có thể tính phí theo gói API. Thuê bao ChatGPT Plus và API OpenAI được thanh toán riêng.

Có thể cấp khóa qua `OPENAI_API_KEY` hoặc `GEMINI_API_KEY`. Khóa từ môi trường được ưu tiên. Model mặc định có thể đặt qua `OPENAI_MODEL` hoặc `GEMINI_MODEL`. Khóa API đã cấu hình ở các bản trước được lưu tại `data/chat-providers.json` và chỉ ghi xuống máy chủ. Hãy bảo vệ thư mục dữ liệu và bản sao lưu. Khi nhập khóa từ xa, dùng HTTPS hoặc đường hầm SSH.

Cả hai dùng `POST /v1/chat/completions` với khóa mac2API. Đặt `MAC2API_ORIGIN` và `MAC2API_KEY` như trong [ví dụ kiểm tra kết nối](MAC2API_API_CONTRACT_TESTS.md#kiểm-tra-kết-nối). Thêm tiền tố vào tên model để chọn nhà cung cấp. Ví dụ `openai/gpt-4.1-mini` hoặc `gemini/gemini-2.5-flash`. Thay model theo danh sách tài khoản của bạn. Bật `"stream":true` để nhận SSE. `GET /v1/models` hiển thị model mặc định của các nhà cung cấp đã cấu hình.

```bash
curl -N "$MAC2API_ORIGIN/v1/chat/completions" \
  -H "Authorization: Bearer $MAC2API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"model":"openai/gpt-4.1-mini","messages":[{"role":"user","content":"Xin chào!"}],"stream":true}'
```

Tên không có tiền tố như `gpt-4o` vẫn theo ánh xạ Muse cũ. Bạn cũng có thể chỉ định `muse/muse-spark` cho chat. OpenAI và Gemini dùng kết nối HTTPS từ máy chủ đến `api.openai.com` và `generativelanguage.googleapis.com`. Proxy Zing gắn với tài khoản Muse chỉ áp dụng ở luồng Muse. Hai kết nối mới hỗ trợ Chat Completions. Các luồng Responses, ảnh và video dùng tích hợp Muse hiện có.

Tài liệu chính thức [OpenAI Chat Completions](https://platform.openai.com/docs/api-reference/chat) và [Gemini OpenAI compatibility](https://ai.google.dev/gemini-api/docs/openai).

## Dung lượng thư viện ảnh và video

Thư viện hiển thị tệp mới nhất trước. Kho kết quả tối đa 5 GB (5.000.000.000 byte). Khi khởi động hoặc khi tệp mới khiến dung lượng đạt 70% (3,5 GB), kho xóa tệp cũ nhất trước, kèm ảnh thu nhỏ, đến khi xuống dưới ngưỡng. Một tệp duy nhất có thể dùng tới 5 GB. Tệp lớn hơn giới hạn bị từ chối. Lịch sử tác vụ vẫn hiển thị sau khi tệp bị dọn theo dung lượng và liên kết của tệp đã dọn sẽ trả HTTP 404.

## Tệp tham chiếu

Muse nhận tối đa 20 tệp tham chiếu cho tác vụ ảnh và 10 tệp cho tác vụ video gọi qua API cũ. Các adapter video có thể có giới hạn thấp hơn. Mỗi tệp tối đa 40 MiB, tổng 100 MiB mỗi yêu cầu. URL công khai, Data URL và Base64 hợp lệ được hỗ trợ. Tránh trộn mảng `images` với các trường một ảnh cũ như `image` hoặc `reference_image`. Mặc định, đường dẫn tệp trên máy chủ và URL mạng riêng hoặc localhost bị từ chối.

Tệp được tải lên theo thứ tự các trường `images`, `videos`, `audios`, `files`. Mỗi phần tử có thể là chuỗi URL, Data URL, Base64 hoặc đối tượng như `{"url":"https://example.com/ref.png"}`. Với multipart, có thể lặp các trường `image`, `video`, `audio` và `file`.

| Loại | Định dạng |
|---|---|
| Ảnh | JPG, PNG, GIF, WebP, HEIC, HEIF, AVIF |
| Video | MP4, MOV, WebM, 3GP. Thời lượng đọc được tối đa 120 giây |
| Âm thanh | MP3, WAV, M4A, OGG, FLAC, AAC, Opus |
| Tài liệu | PDF, DOC, DOCX |

Trình duyệt và dịch vụ cần truy cập cùng tệp tham chiếu. Tệp tạm được dọn sau khi tác vụ kết thúc. Nếu dùng Nginx với tệp lớn, đặt `client_max_body_size` khoảng `200M` để tránh HTTP 413.

### Tạo ảnh qua CDN hoặc proxy ngược

Dùng `POST /images/tasks` trên Base URL của dịch vụ để nhận mã tác vụ ngay. Khi mất phản hồi POST, tra biên nhận bằng `GET /tasks/by-request` với UUID đã gửi. [Theo dõi tác vụ, mất kết nối và hủy](MAC2API_API_CONTRACT_TESTS.md#theo-dõi-tác-vụ-mất-kết-nối-và-hủy)

### Chẩn đoán phiên Muse

- **401 từ `/api/session`**. Kiểm tra đăng nhập trên Muse.ai rồi nhập lại cookie.
- **403**. Kiểm tra quyền, IP đầu ra và khả năng truy cập từ khu vực triển khai.
- **429, 5xx, timeout hoặc phản hồi ngoài dự kiến**. Lần kiểm tra chưa xác minh được phiên. Trạng thái xác nhận gần nhất được giữ lại.
- **Hạn mức**. Kiểm tra thời điểm truy vấn và thông báo lỗi. Khi đọc không thành công, số liệu đã lưu vẫn được hiển thị.
- **Duy trì phiên**. Thời hạn chỉ được cập nhật từ cookie Muse thực sự trả về. Hệ thống xác minh trạng thái máy ảo trước khi báo đã đánh thức thành công.

## Cấu hình

| Biến | Công dụng |
|---|---|
| `MUSE2API_KEY` | Khóa API và bảng quản trị, tự tạo nếu bỏ trống |
| `MUSE2API_HOST`, `MUSE2API_PORT` | Địa chỉ và cổng dịch vụ |
| `MUSE2API_PUBLIC_BASE` | URL công khai dùng cho các liên kết được tạo |
| `MUSE2API_CHROMIUM`, `MUSE2API_CDP_PORT` | Tệp thực thi Chromium và cổng DevTools |
| `MUSE2API_CHROMIUM_IDLE_SECONDS` | Tắt Chromium khi không có tác vụ Muse, mặc định 60 giây. Đặt `0` để giữ Chromium chạy |
| `MUSE2API_CONCURRENCY` | Số tác vụ chạy đồng thời |
| `MUSE2API_IMAGE_TIMEOUT`, `MUSE2API_VIDEO_TIMEOUT`, `MUSE2API_CHAT_TIMEOUT` | Thời gian xử lý tính theo giây |
| `MUSE2API_REF_IMAGE_LOCAL_FILES`, `MUSE2API_REF_IMAGE_PRIVATE_FETCH` | Quyền đọc tệp cục bộ và URL mạng riêng. Mặc định là `0` |
| `MUSE2API_REPOSITORY`, `MUSE2API_REPO_REF` | Nguồn và nhánh dùng để kiểm tra cập nhật |
| `MUSE2API_MANAGED_DEPLOYMENT` | Đặt `1` khi cập nhật bằng cách dựng lại image |

Để kiểm tra cập nhật từ fork của bạn, đặt `MUSE2API_REPOSITORY=mktminhqpbga-glitch/mac2API` và `MUSE2API_REPO_REF=main`. Kiểm tra phiên bản chỉ đọc thông tin. Xem [quy trình cập nhật](VERSION_REPORTING.md). Video trong thư viện dùng FFmpeg để tạo ảnh đại diện theo nhu cầu.

## Kiểm thử

```bash
python tests/test_ref_image_safety.py
python tests/test_media_selection.py
node --test tests/*.mjs
```

Bài kiểm tra chọn media cần Chromium. Các bài kiểm tra này dùng dữ liệu mô phỏng và không tiêu hao hạn mức Muse.

Cookie, mật khẩu proxy, tác vụ và tệp kết quả được lưu trong `data/`. Bảo vệ thư mục và bản sao lưu. Chỉ dùng dịch vụ cho tác vụ phù hợp với điều khoản của Muse và pháp luật áp dụng.

Dự án gốc [muse2api](https://github.com/czg86389-hub/muse2api) được phát hành theo [giấy phép MIT](LICENSE).

## Ghi nhận đóng góp

Cảm ơn các tác giả đã đóng góp vào dự án gốc.

- [@cpt-kenvie](https://github.com/cpt-kenvie) và [@djs-91](https://github.com/djs-91) sửa cấu hình Docker Compose và URL bảng quản trị.
- [@toby-bridges](https://github.com/toby-bridges), [@LF2023](https://github.com/LF2023), [@Yeadon8888](https://github.com/Yeadon8888) và [@Roins-hub](https://github.com/Roins-hub) cải thiện xử lý tệp tham chiếu, lựa chọn kết quả và quản lý phiên.
- [@wuliaolaozi](https://github.com/wuliaolaozi), [@CarloCPP](https://github.com/CarloCPP) và [@gr219](https://github.com/gr219) đóng góp truy vấn hạn mức, tập lệnh nhập cookie và giao diện đa ngôn ngữ.
- [@pandalaohe](https://github.com/pandalaohe), [@QuartzWarrior](https://github.com/QuartzWarrior), [@WXJJ0520](https://github.com/WXJJ0520) và [@ALight777](https://github.com/ALight777) đóng góp bảo vệ tệp tham chiếu, proxy theo tài khoản, kiểm thử Chromium, cách ly cookie, hàng đợi, phiên bản và hình thu nhỏ.
