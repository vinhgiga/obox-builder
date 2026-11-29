# Obox v0.1 — 100 use case nghiệm thu trên Chinook

## 1. Phạm vi nghiệm thu

- Danh sách gồm 70 use case Phổ biến (C01–C70), 20 Vừa (M01–M20) và 10 Nâng cao (A01–A10).
- v0.1 đạt khi cả **79 use case bắt buộc** đều qua kiểm thử, gồm 68 Phổ biến, 7 Vừa và 4 Nâng cao. 21 use case đánh dấu **Hoãn** thuộc phạm vi sau v0.1.
- Danh sách ghi tiêu chí nghiệm thu. Một mã chỉ được đánh dấu đạt khi có test tự động mang mã tương ứng và kết quả đạt trên cả SQLite lẫn PostgreSQL.

## 2. Fixture và cách kiểm thử

- Nạp đủ 11 bảng Chinook với tên bảng và cột `snake_case` gồm `artist`, `album`, `genre`, `media_type`, `track`, `playlist`, `playlist_track`, `employee`, `customer`, `invoice` và `invoice_line`. Các mã dùng tên lớp như `Album` khi nói về model và tên `album` khi nói về bảng hoặc slug.
- Giữ dữ liệu và ràng buộc Chinook. `playlist_track` giữ khóa ghép `(playlist_id, track_id)` và được nghiệm thu qua quan hệ của `Playlist`. `employee.reports_to` tham chiếu chính bảng `employee`. Các FK nullable như `track.album_id`, `track.genre_id` và `customer.support_rep_id` có ca thử với `NULL`.
- DB sinh khóa chính nguyên cho bản ghi dùng khóa đơn. SQLite dùng khóa nguyên tự sinh. PostgreSQL dùng identity hoặc sequence được đồng bộ sau khi nạp dữ liệu. Bật kiểm tra FK trên SQLite và giữ ràng buộc xóa cha khi còn con ở cả hai DB.
- Tiền dùng `NUMERIC(10,2)`. Timestamp Chinook thiếu offset được hiểu là UTC khi nạp. `customer.email` bắt buộc. Tên như `playlist.name` có thể trùng.
- Dùng truy vấn SQL viết tay trên chính fixture để đối chiếu số dòng, thứ tự, số lượng theo nhóm và tổng tiền. Chọn bản ghi thử theo dữ liệu đã nạp và thêm dòng biên khi cần. Cô lập các ca ghi để chúng chạy độc lập.
- Kiểm tra service và SQL cho quy tắc dữ liệu, HTTP cho API, DOM cho HTML và dùng trình duyệt cho các tương tác như Sort, điều hướng bằng bàn phím và field điều kiện.
- Ví dụ đường dẫn dùng prefix mặc định `/admin` cho HTML, `/v0/admin` cho API resource và slug khai báo tường minh khi đăng ký. `/v0/meta` nằm dưới prefix API `/v0`.

## 3. Nhóm Phổ biến (C01–C70)

### 3.1 Đăng ký model và suy luận field (C01–C06)

- **C01 · Đăng ký model.** Một khai báo cho `Genre` tạo grid và form tạo, sửa, xác nhận xóa. OpenAPI có đủ sáu thao tác REST gồm list, retrieve, create, PUT, PATCH và delete.
- **C02 · Danh mục tài nguyên.** Trang chủ hiển thị app Chinook cho người có quyền. Danh mục app dẫn tới 10 resource khóa đơn. Cả 11 bảng có dữ liệu đối chiếu bằng `COUNT(*)`, gồm `playlist_track` qua `Playlist`.
- **C03 · Suy luận kiểu field.** Xác nhận Integer, Text/String, `Numeric(10,2)` và DateTime lần lượt sinh field số nguyên, văn bản, decimal và datetime trên các resource khóa đơn. FK dùng kiểu của khóa tham chiếu và có thể cấu hình điều khiển quan hệ trong form.
- **C04 · Quy ước tên field.** DB, ORM, tên field trong form, filter và ordering dùng `snake_case`, ví dụ `album_id` và `invoice_date`. Body và response JSON dùng `camelCase`, ví dụ `albumId` và `invoiceDate`. Tham số projection dùng tên JSON theo C60.
- **C05 · Cấu hình nhãn, ẩn và thứ tự.** Cấu hình nhãn `unit_price` thành “Giá”, ẩn `fax` và đổi thứ tự cột trên các view tương ứng. Kiểm tra kết quả trên HTML với schema DB hiện có.
- **C06 · Nhãn bản ghi.** Cấu hình nhãn Artist từ `name`, Album từ `title` và Customer từ họ tên. Các link, ô chọn quan hệ và tiêu đề chi tiết có cấu hình hiển thị cùng nhãn cho cùng bản ghi.

### 3.2 Grid và tìm kiếm (C07–C18)

- **C07 · Phân trang cơ bản.** Grid Artist với 50 dòng mỗi trang báo tổng khớp SQL và hiển thị đúng số dòng ở trang cuối. Link Trước/Sau dẫn tới trang liền kề và chỉ xuất hiện khi trang đó tồn tại.
- **C08 · Kích thước trang.** Grid dùng kích thước khai báo bằng code. Kiểm tra cấu hình 25, 50 và 100. API mặc định 50, giới hạn `limit` vượt 100 về 100 và trả 422 cho `limit` nhỏ hơn 1.
- **C09 · Sort một cột.** Dùng menu Sort để sắp `Track.unit_price` giảm dần. Mở URL chứa `ordering=-unit_price` ở tab khác cho cùng thứ tự bản ghi.
- **C10 · Sort nhiều cột.** Sắp Customer theo `country` tăng rồi `last_name` tăng. So danh sách ID trả về với SQL dùng cùng thứ tự ưu tiên.
- **C11 · Thứ tự ổn định.** Sắp `Track.composer` theo cả hai chiều. `NULL` nằm cuối và khóa chính tăng dần phân định giá trị đồng hạng. Duyệt hết các trang trên dữ liệu cố định cho đủ mỗi bản ghi đúng một lần.
- **C12 · Tìm kiếm cơ bản.** Search Artist theo `name`. “iron” tìm được “Iron Maiden” và “MOTÖRHEAD” tìm được “Motörhead”. Hai dạng Unicode tương đương của cùng chuỗi cho cùng kết quả khi chuẩn hóa.
- **C13 · Search nhiều cột.** Customer tìm theo `first_name`, `last_name`, `email` và `company`. Mỗi từ khóa có thể khớp một trong các field và tất cả từ khóa phải khớp. Search “KÖHLER” tìm được “Köhler”. Search “Kohler” không khớp “Köhler”. Kết hợp search với sort và phân trang, rồi đối chiếu tổng đã lọc.
- **C14 · Ký tự đặc biệt khi tìm.** Kiểm tra `%`, `_`, dấu nháy, gạch chéo ngược và emoji trong dữ liệu thử. Kết quả chỉ gồm các bản ghi có ký tự literal tương ứng.
- **C15 · Giá trị rỗng.** Grid để trống ô của `Track.composer` và `Customer.company` khi giá trị là `NULL`. Trang chi tiết có cấu hình hiển thị dấu “—” cho giá trị rỗng.
- **C16 · Định dạng theo kiểu.** HTML hiển thị `Invoice.total` với hai chữ số thập phân, `Track.milliseconds` theo phút và giây, kích thước theo đơn vị dễ đọc và datetime theo múi giờ cấu hình.
- **C17 · Nhãn và link FK.** Grid Album hiển thị tên Artist và link tới bản ghi tương ứng cho người có quyền. Đếm truy vấn với trang một dòng và trang nhiều dòng để xác nhận số truy vấn tải quan hệ không tăng theo số Album.
- **C18 · Mở bản ghi và quay lại.** Link trên grid mở luồng bản ghi. Route bản ghi mặc định chuyển tới trang sửa bằng 307. Với view chỉ đọc được khai báo, URL bản ghi hiển thị trang chi tiết. Nút Quay lại dẫn tới grid với trạng thái mặc định.

### 3.3 Filter và cấu hình view (C19–C26)

- **C19 · Filter bằng.** Lọc `Customer.country` bằng toán tử `is` với “Brazil”. Danh sách ID và tổng số dòng khớp SQL.
- **C20 · Filter text.** Kiểm tra `contains`, `does_not_contain`, `is_empty` và `is_not_empty` trên `Track.composer`. Hai toán tử tìm chuỗi dùng Unicode casefold và chuẩn hóa, giữ dấu. Hai toán tử kiểm rỗng phân loại cả `NULL` và chuỗi rỗng. `is` và `is_not` so sánh giá trị chính xác.
- **C21 · Filter số.** Kiểm tra `gt`, `gte`, `lt` và `lte` trên `unit_price`. Ghép hai cận bằng AND để lọc khoảng và kiểm tra `milliseconds > 300000`. Các giá trị đúng tại cận cho kết quả theo toán tử đã chọn.
- **C22 · Filter ngày.** Lọc `Invoice.invoice_date` trước, sau hoặc trong một khoảng ngày hay một năm. Khoảng ngày dùng đầu ngày bao gồm và đầu ngày kế tiếp loại trừ, với các mốc theo múi giờ cấu hình quy đổi sang UTC. Kiểm tra các timestamp ngay tại và sát hai biên.
- **C23 · Filter theo quan hệ.** Lọc Album theo `artist_id` của AC/DC và Track theo tập `genre_id` của Rock và Jazz. Bộ lọc quan hệ hiển thị nhãn trong UI và kết quả khớp truy vấn SQL theo FK.
- **C24 · Điều kiện AND/OR.** Lọc `(country = 'USA' AND support_rep_id = 3) OR country = 'Canada'` bằng cây điều kiện lồng một cấp. Kết quả khớp SQL theo đúng nhóm.
- **C25 · Kết hợp truy vấn trên URL.** Dùng `page`, `filter`, `q` và `ordering` cùng lúc. Mở lại URL cho cùng kết quả. Xóa riêng bộ lọc giữ search và sort. Tên field hoặc toán tử filter sai trả 422.
- **C26 · Cấu hình view bằng code.** Khai báo grid “Track dài hơn 5 phút, Rock” với tập cột, filter, ordering và kích thước trang cố định. Mở URL grid mới với cấu hình mặc định cho đúng tập bản ghi, thứ tự và cột đã khai báo.

### 3.4 Chi tiết bản ghi và quan hệ (C27–C33)

- **C27 · Chi tiết theo nhóm.** View chỉ đọc của Customer trình bày các nhóm Danh tính, Địa chỉ và Liên hệ. Giá trị chỉ đọc hiển thị dưới dạng văn bản.
- **C28 · Danh sách con.** Cấu hình danh sách phân trang riêng cho Artist–Album, Album–Track, Customer–Invoice, Invoice–InvoiceLine và Playlist–Track. Tập bản ghi, tổng và thứ tự từng danh sách con khớp SQL.
- **C29 · FK nullable.** Track có `album_id = NULL` hiển thị quan hệ trống. Ô chọn cho phép bỏ chọn, và sau khi lưu DB ghi `NULL`.
- **C30 · Không tồn tại và sai kiểu ID.** Artist mang ID nguyên ngoài fixture trả 404 trên HTML và API. ID sai kiểu trả 404 trên HTML và 422 trên API.
- **C31 · Xem và xóa qua khóa ghép.** **Hoãn.** Xem và xóa dòng `PlaylistTrack` bằng đúng cặp `(playlist_id, track_id)`. Cặp không tồn tại trả 404. Khi hai dòng có chung `playlist_id`, xóa một dòng vẫn giữ dòng kia.
- **C32 · Tiêu đề và breadcrumb.** Trang chi tiết Album dùng `title` của bản ghi ở tiêu đề, breadcrumb và tab trình duyệt. Giá trị hiển thị khớp dòng Album đã chọn.
- **C33 · FK tự tham chiếu.** `Employee.reports_to` hiển thị tên quản lý và link tới bản ghi quản lý cho người có quyền. Quan hệ rỗng được hiển thị trống.

### 3.5 Form tạo, sửa và xóa (C34–C45)

- **C34 · Tạo bản ghi.** Form Artist cho phép `name` rỗng theo schema mặc định và có thể khai báo bắt buộc trong form. POST hợp lệ nhận 303 về grid. DB sinh khóa cho dòng mới và grid hiển thị bản ghi.
- **C35 · Form có FK.** Form tạo Album yêu cầu `title` và một Artist từ ô chọn có nhãn. Tập lựa chọn khớp các Artist được phép đọc. Khi submit lỗi, form hiển thị lỗi tại field và giữ dữ liệu đã nhập.
- **C36 · Form nhiều kiểu.** Tạo Track với `name`, `album_id`, `media_type_id`, `genre_id`, `composer`, `milliseconds`, `bytes` và `unit_price`. Đối chiếu giá trị lưu, kiểu dữ liệu và các FK tùy chọn với DB.
- **C37 · Sửa có giá trị sẵn.** Form Customer nạp giá trị hiện tại, gồm các field `NULL`. Sửa một field và kiểm tra các field còn lại giữ giá trị cũ trong DB.
- **C38 · Validate ở trình duyệt và server.** HTML khai báo field bắt buộc và giới hạn chiều dài `Track.name` 200, `Album.title` 160. Kiểm tra đúng cận và vượt cận. POST bỏ qua trình duyệt vẫn bị server từ chối bằng lỗi tại field.
- **C39 · Email.** Cấu hình quy tắc của app để kiểm tra định dạng và cắt khoảng trắng đầu cuối khi lưu email của Customer và Employee. `Customer.email` bắt buộc, còn `Employee.email` cho phép rỗng.
- **C40 · Số và decimal.** Cấu hình `Track.unit_price` từ chối số âm và giá trị vượt độ chính xác của `NUMERIC(10,2)`. `milliseconds` từ chối số lẻ và chuỗi chữ. Form chỉ rõ field lỗi.
- **C41 · Quy tắc ngày chéo field.** Form Employee có điều khiển chọn ngày cho `birth_date` và `hire_date`. Khi cả hai có giá trị, ngày sinh phải trước ngày vào làm. Ngày không hợp lệ và ngày vi phạm thứ tự đều hiện lỗi tại field.
- **C42 · Xóa có xác nhận.** Mở trang xác nhận xóa Genre rồi POST. Thành công trả 303 về grid. Mở lại hoặc lặp POST tới URL của bản ghi đã xóa trả 404.
- **C43 · Xóa bị FK chặn.** Xóa Artist đang có Album trả 409. HTML báo xung đột và API có mã lỗi ổn định. Kiểm tra Artist và các Album liên quan vẫn tồn tại sau rollback.
- **C44 · CSRF và gửi lại form tạo.** POST ghi qua phiên cookie thiếu token CSRF hợp lệ trả 403. Gửi lại form tạo Artist với cùng khóa gửi và cùng nội dung nhận cùng 303, kể cả hai POST đồng thời, và chỉ có một dòng được tạo. Dùng cùng khóa với nội dung khác trả 409.
- **C45 · Unicode và văn bản dài.** Lưu rồi đọc lại đúng “Motörhead”, tên Track ở cận 200 ký tự và chuỗi có dấu nháy, chữ viết phải sang trái hoặc emoji. Kiểm tra giá trị trong form, grid và JSON.

### 3.6 REST CRUD (C46–C55)

- **C46 · List.** `GET /v0/admin/artist` trả 200 với `items`, `limit`, `offset`, `hasMore` và `total`. Mặc định sắp theo khóa chính tăng dần và `total` là `null`.
- **C47 · Get one.** `GET /v0/admin/artist/{id}` trả đúng tập field công khai và kiểu đã khai báo, gồm `artistId` số nguyên và `name` là chuỗi hoặc `null`. Bản ghi không tồn tại trả 404.
- **C48 · Create.** `POST /v0/admin/artist` với body hợp lệ trả 201, `Location` dẫn tới URL bản ghi và body có `artistId`. Tạo Album thiếu field bắt buộc hoặc chứa field lạ trả 422 với lỗi tại field.
- **C49 · PATCH.** `PATCH /v0/admin/customer/{id}` chỉ đổi field đã gửi. Gửi `null` cho `company` xóa giá trị cũ. Field vắng mặt giữ nguyên.
- **C50 · PUT.** `PUT` nhận toàn bộ field ghi được, gồm các field nullable. Thiếu một field ghi được trả 422. Gửi `null` tường minh cho field nullable đặt lại giá trị đó.
- **C51 · Delete.** Xóa Genre không còn tham chiếu trả 204 với body rỗng. Lặp lại trả 404. Xóa bản ghi còn tham chiếu trả 409 với `code` đọc được bằng máy.
- **C52 · Khóa ghép qua REST.** **Hoãn.** API tra cứu và xóa `PlaylistTrack` bằng cả `playlist_id` và `track_id`. Tạo lại cặp đã tồn tại trả 409.
- **C53 · Serialize.** Tiền DECIMAL trả chuỗi JSON, ví dụ `"1.99"` cho `total`. Datetime trả ISO 8601 UTC. Field nullable có giá trị rỗng xuất hiện dưới dạng `null`.
- **C54 · OpenAPI.** Khi app bật tài liệu, `/openapi.json` hợp lệ và `/docs` mở được cho người có quyền. Đối chiếu từng thao tác đã bật và kiểu field với response thật, gồm Decimal dạng chuỗi và projection theo C60.
- **C55 · Body và header sai.** JSON hỏng trả 400 với `code`. Sai Content-Type khi gửi body trả 415. Method không hỗ trợ trả 405 và có header `Allow`.

### 3.7 REST truy vấn danh sách (C56–C63)

- **C56 · Limit và offset.** `?limit=50&offset=100` trả các dòng ở vị trí 101–150 theo thứ tự truy vấn. `limit` vượt 100 trả cửa sổ tối đa 100 dòng. `limit=0` và giá trị âm trả 422.
- **C57 · Toán tử lọc.** Kiểm tra `is`, `is_not`, `gt`, `gte`, `lt`, `lte`, `contains`, `does_not_contain`, `in`, `is_empty` và `is_not_empty` trên các kiểu field tương ứng. Đối chiếu giá trị biên, chuỗi rỗng và `NULL`.
- **C58 · AND và OR.** Truyền một tham số `filter` chứa cây JSON với nhóm `conjunction`, `children` và các điều kiện `field`, `op`, `value`. Kiểm tra cây AND/OR lồng nhau khớp SQL. Field hoặc toán tử lạ trả 422.
- **C59 · Ordering.** `?ordering=country,-last_name` sắp đúng theo hai field. Tên field ngoài danh sách được phép hoặc biểu thức ở vị trí tên field trả 422.
- **C60 · Projection theo request.** Trên API list, `?fields=trackId,name,unitPrice` chỉ trả ba field này trong từng item. Khi yêu cầu `fields=name`, item chỉ có `name`. Bỏ tham số thì trả tập field công khai đầy đủ. Field lạ, trùng hoặc ngoài tập đọc được trả 422.
- **C61 · Search qua API.** `?q=iron` tìm trên các field searchable đã cấu hình. Áp dụng quy tắc Unicode của C12–C14 và kết hợp được với `filter`, `ordering`, `limit` và `offset`.
- **C62 · Tổng số sau khi lọc.** `includeTotal=true` trả `total` khớp `COUNT(*)` của tập đã lọc trước phân trang. Khi bỏ tham số, `total` là `null` và `hasMore` vẫn đúng.
- **C63 · Lọc theo FK và tập ID.** Dùng `filter` với toán tử `is` trên `album_id` để lấy Track của một Album, và `in` trên `track_id` để lấy tập ID đã chọn. Đối chiếu tập kết quả với SQL.

### 3.8 Lỗi, an toàn và tích hợp (C64–C70)

- **C64 · Lỗi API thống nhất.** Response lỗi dùng `application/problem+json` với `type`, `title`, `status`, `code`, `detail`, `instance`, `traceId` và `errors`. Kiểm tra 401, 403, 404, 409 và 422 theo ngữ nghĩa. Lỗi 500 trả thông điệp chung và mã truy vết.
- **C65 · FK sai khi ghi.** Tạo Album với ID Artist không tồn tại trả 422. HTML hiện lỗi tại ô Artist, API trả lỗi có pointer `#/artistId`, và DB không tạo Album lỗi.
- **C66 · NOT NULL và sai kiểu.** Track thiếu `media_type_id` hoặc có `milliseconds` sai kiểu trả 422 với lỗi tại field tương ứng trên HTML và API. Kiểm tra lỗi trường bắt buộc và lỗi sai kiểu riêng.
- **C67 · An toàn truy vấn.** Dùng ít nhất 20 đầu vào kiểm tra trải qua search, filter, ordering, path và JSON body, phủ các luồng tương ứng của 11 bảng. Đầu vào được xử lý như dữ liệu hoặc nhận lỗi 4xx phù hợp. Kết quả và DB giữ đúng phạm vi được phép.
- **C68 · Escape văn bản trong HTML.** Lưu tên Artist chứa cú pháp HTML và kiểm tra nó được hiển thị dưới dạng văn bản trong grid, chi tiết, form, ô chọn và breadcrumb. DOM không tạo phần tử hoặc thuộc tính chạy mã từ giá trị đã lưu.
- **C69 · Xác thực.** Khi cấu hình auth, request chưa đăng nhập tới route HTML được bảo vệ chuyển tới trang đăng nhập. API trả 401 dạng Problem Details. Cookie phiên có `HttpOnly` và `SameSite=Lax`.
- **C70 · Tích hợp vào app hiện hữu.** Gắn Obox vào app FastAPI có sẵn với prefix cấu hình. Kiểm tra route đã có, route mới, asset tĩnh và template được override qua thư mục của app.

## 4. Nhóm Vừa (M01–M20)

### 4.1 View ngoài grid (M01–M06)

- **M01 · Kanban theo FK.** **Hoãn.** Nhóm Customer theo `support_rep_id` và có lane “Chưa gán” khi có `NULL`. Kéo thẻ cập nhật FK và giữ kết quả sau khi tải lại. Lỗi lưu đưa thẻ về lane cũ.
- **M02 · Gallery.** Gallery Album hiển thị thẻ có tiêu đề, tên Artist, số Track và ảnh mặc định. Dùng chung phân trang, search, filter, sort và quyền của grid. Đối chiếu tập Album và số Track với SQL.
- **M03 · Calendar.** **Hoãn.** Hiển thị Invoice theo `invoice_date` ở chế độ tháng và tuần, kèm số hóa đơn từng ngày. Chọn ngày mở form tạo với ngày đã điền. Lọc được theo `billing_country`.
- **M04 · List.** Hiển thị tên Playlist và số Track. Dùng cùng phân trang, search, filter, sort và quyền như grid. Phím lên/xuống di chuyển giữa các mục và người dùng mở được bản ghi đang chọn.
- **M05 · Kanban lane lớn.** **Hoãn.** Nhóm Track theo `media_type_id`. Mỗi lane tải tối đa 50 thẻ ở lần đầu và có “Tải thêm” khi còn kết quả. Tổng từng lane khớp SQL.
- **M06 · View làm tham số API.** **Hoãn.** `?view=<tên>` áp filter, sort và tập field của view đã lưu lên API. Các bản ghi và thứ tự khớp grid của view đó trong cùng phạm vi truy cập.

### 4.2 Form nâng cao (M07–M11)

- **M07 · Field điều kiện.** Trên form tạo Customer, `country = "USA"` hiển thị và bắt buộc `state`. Với nước khác, form ẩn `state` và server trả 422 nếu POST gửi giá trị khác rỗng. Form sửa giữ và cho sửa dữ liệu địa chỉ hiện có.
- **M08 · Prefill từ URL.** Form tạo Customer nhận `country` và `support_rep_id` làm giá trị ban đầu có thể sửa và bỏ qua tham số lạ. Nếu app khóa `support_rep_id`, giá trị lấy từ ngữ cảnh server. URL không ghi đè được field khóa, POST sửa field khóa trả 403 và FK ngoài phạm vi được phép bị từ chối.
- **M09 · Tìm trong ô chọn FK.** **Hoãn.** Form Album tải từng nhóm lựa chọn Artist theo từ khóa khi người dùng tìm. Người có quyền tạo Artist có thể tạo bản ghi trong luồng chọn và dùng bản ghi mới ngay.
- **M10 · Sửa quan hệ nhiều-nhiều.** **Hoãn.** Qua form Playlist, thêm hoặc bớt Track qua `playlist_track`. Thêm 20 Track trong một giao dịch và kiểm tra không trùng cặp khóa.
- **M11 · Ô chọn phụ thuộc.** **Hoãn.** Chọn Artist trong form Track giới hạn Album thuộc về Artist đó. Chọn quốc gia thanh toán giới hạn gợi ý thành phố theo dữ liệu có sẵn.

### 4.3 API nâng cao (M12–M16)

- **M12 · Upsert.** **Hoãn.** Với khóa khớp `Genre.name`, “Rock” cập nhật dòng sẵn có và “Vaporwave” tạo dòng mới. Response phân biệt hai kết quả. Nếu một tên Playlist khớp nhiều dòng, request báo lỗi và rollback. ID được chỉ định nhưng không tồn tại trả 404.
- **M13 · Ghi theo lô.** **Hoãn.** Tạo, sửa và xóa theo lô có giới hạn cấu hình. Một dòng sai khiến cả lô rollback và lỗi chỉ rõ vị trí dòng. Lô vượt giới hạn trả 422.
- **M14 · Mở rộng quan hệ.** **Hoãn.** API list Track cho phép mở rộng Album, Artist của Album và Genre thành đối tượng lồng nhau, đồng thời chọn field con. Số truy vấn tải quan hệ không tăng theo số Track.
- **M15 · Link phân trang và tổng qua HEAD.** **Hoãn.** List có tổng số và link trang tiếp theo. `HEAD` trả tổng qua header với body rỗng. Đi theo các link trang tiếp theo duyệt đủ Track trong fixture.
- **M16 · Metadata resource.** `GET /v0/meta` chỉ liệt kê resource người gọi có quyền list và các field công khai của chúng. Mỗi field mô tả tên JSON, kiểu, nullable, bắt buộc khi tạo, chỉ đọc, quan hệ và các lựa chọn được khai báo. Đối chiếu metadata với schema dùng để sinh form và kiểm tra theo hai tài khoản có quyền khác nhau.

### 4.4 Quyền và chia sẻ (M17–M20)

- **M17 · CRUD theo vai trò.** Viewer có quyền list và read. Editor có thêm create, update và patch. Admin có thêm delete và quản lý cấu hình quyền. HTML chỉ hiện hành động được phép. API trả 403 khi người đã xác thực gọi thao tác ngoài quyền.
- **M18 · View khóa và cá nhân.** **Hoãn.** Chỉ chủ view được sửa cấu hình view khóa. View cá nhân chỉ hiện cho chủ và chỉ chủ được sửa.
- **M19 · Link chia sẻ view.** **Hoãn.** Link chỉ đọc giới hạn theo field và filter của view, có thể yêu cầu mật khẩu. Truy cập API bằng quyền của link chỉ đọc giữ cùng giới hạn hàng và field.
- **M20 · CSV theo view.** Xuất Customer với filter `country = 'Brazil'` theo quyền, thứ tự và tập cột đang hiển thị. CSV chứa toàn bộ kết quả sau lọc, đúng UTF-8, dấu phân cách, dấu nháy và giá trị số. Ô text bắt đầu bằng ký tự giống công thức như `=`, `+`, `-`, `@` được đọc như văn bản khi mở trong bảng tính.

## 5. Nhóm Nâng cao (A01–A10)

- **A01 · Lưu hóa đơn và các dòng trong một giao dịch.** **Hoãn.** Tạo Invoice với ba InvoiceLine trong cùng form. Tính lại `total` từ `unit_price × quantity` khi thêm hoặc xóa dòng. Một dòng lỗi khiến cả giao dịch rollback.
- **A02 · Xung đột ghi đồng thời.** **Hoãn.** Hai phiên cùng mở và sửa một Customer. Sau khi phiên đầu lưu, phiên sau nhận lỗi xung đột có thể nhận biết và dữ liệu của phiên đầu được giữ lại.
- **A03 · Quyền theo hàng và quyền ghi field.** Tài khoản Sales Support chỉ thấy Customer được gán cho mình trên HTML và REST, kể cả khi mở URL trực tiếp. Kiểm tra form Invoice hiển thị `total` chỉ đọc, POST gửi field này và API PATCH gửi `total` đều trả 403, còn dữ liệu giữ nguyên.
- **A04 · Cây phân cấp.** **Hoãn.** Hiển thị ít nhất ba cấp quản lý từ `Employee.reports_to` hoặc mở rộng quan hệ đệ quy có giới hạn độ sâu. Form từ chối gán chính mình hoặc một cấp dưới làm quản lý.
- **A05 · Nhóm và tổng hợp.** Cấu hình Analytics nhóm Invoice theo `billing_country` rồi `billing_city`. Với cùng filter và phạm vi truy cập, `COUNT(*)` và `SUM(total)` của từng nhóm khớp SQL.
- **A06 · Field tính toán.** **Hoãn.** Hiển thị `Album.track_count`, `Album.total_duration` và tổng tiền Invoice của Customer. Sort và filter được theo các field này, với số truy vấn không tăng theo số dòng.
- **A07 · Ngân sách hiệu năng.** **Hoãn.** Grid Track hiển thị dữ liệu Album, Artist, Genre và MediaType với tối đa bốn truy vấn mỗi trang. Export `PlaylistTrack` theo luồng. Đo p95 trong môi trường CI với ngưỡng được chốt khi đưa mã vào phạm vi.
- **A08 · SQLite và PostgreSQL.** Chạy bộ nghiệm thu v0.1 với cùng dữ liệu trên cả hai DB. Kiểm tra cùng kết quả cho Unicode casefold, vị trí `NULL`, Decimal, UTC, phân trang và ràng buộc khi ghi.
- **A09 · Cursor trên thứ tự ổn định.** **Hoãn.** Duyệt Track theo `(name, track_id)` bằng cursor trong lúc có chèn và xóa xen kẽ. Mỗi dòng ban đầu còn tồn tại và giữ nguyên khóa sắp xếp suốt lần duyệt xuất hiện đúng một lần.
- **A10 · Điểm mở rộng bằng code.** Khai báo form, widget và view riêng cho app, kiểm tra hook trước và sau khi lưu qua luồng CRUD. Sau khi thêm một cột công khai vào model và DB, khởi động lại và kiểm tra các adapter suy luận field cập nhật grid, form, API và OpenAPI.
