# Android GPS thử nghiệm

Nhánh triển khai: `feature/android-gps-app`. App `QL Xe Tải GPS (Test)`, package
`vn.truckmanagement.gpstest`, phiên bản `0.1.0-test`, Android 8 / API 26 trở lên.

## Cài và sử dụng

1. Cập nhật backend của nhánh này lên môi trường thử nghiệm có HTTPS, sao lưu DB
   trước và chạy `flask --app run:app db upgrade` trong đúng môi trường đã cấu hình.
   Với Docker hiện tại, entrypoint đã chạy migration khi khởi động container.
   Không đổi deployment branch `main` của production chỉ để thử app.
2. Giữ file `app/downloads/ql-xe-tai-android-test.apk` trong bản triển khai. Admin
   mở menu tài khoản → **Tải APK Android**, hoặc **Android** trên máy tính;
   trên điện thoại mở **Thêm** → **Tải APK Android trực tiếp**.
3. Cho phép trình duyệt cài app từ nguồn này khi Android yêu cầu, rồi mở app.
4. Nhập địa chỉ gốc HTTPS của web, không thêm `/login` hoặc đường dẫn khác.
   Chứng chỉ TLS phải hợp lệ; app không hỗ trợ HTTP hoặc bỏ qua lỗi chứng chỉ.
5. Đăng nhập như trên web. Tài xế cần có xe và quản lý đang hoạt động, cùng phạm
   vi phân công. Admin có thể tự thử bằng tài khoản admin, không cần giao xe.
6. Bấm **Bật GPS**, đọc thông báo chia sẻ và cấp quyền vị trí chính xác.
   App dùng Android foreground location service, có thông báo đang chia sẻ;
   không tự bật lại sau khi khởi động máy hoặc bị buộc dừng.
7. Admin mở **GPS tài xế** (`/admin/gps`). Vị trí gần nhất có liên kết mở bản đồ,
   sai số, thời điểm thiết bị lấy GPS và thời điểm máy chủ nhận. Trang làm mới
   mỗi 30 giây khi đang hiển thị, thời gian theo Việt Nam.
8. Bấm **Dừng GPS** trong app/thông báo. Đăng xuất qua app cũng yêu cầu dừng.

App cố gắng gửi khoảng mỗi 30 giây khi có điểm GPS; khoảng thời gian thực tế do
Android, tín hiệu và kết nối quyết định. Khi mất mạng chỉ giữ điểm mới nhất trong
bộ nhớ và thử lại; không lưu hành trình offline. Điểm cũ quá 30 phút không gửi.
Đóng giao diện app không đồng nghĩa dừng foreground service. Buộc dừng, hết pin,
thu hồi quyền, mất GPS/mạng hoặc chế độ tiết kiệm pin có thể ngắt cập nhật.
GPS điện thoại phản ánh điện thoại, không chứng minh xe đang ở cùng vị trí.

## Build APK trên Windows

Cài JDK 17 và Android SDK từ nguồn chính thức, với `platforms;android-35` và
`build-tools;35.0.0`. Chạy từ repository root:

```powershell
./android/build-apk.ps1 -SdkRoot 'C:/path/to/Android/Sdk' -JavaHome 'C:/path/to/jdk17'
```

Nếu dùng SDK đã chuẩn bị trong workspace `.android-tools/sdk`, có thể bỏ
`-SdkRoot`. Thư mục `.android-tools/` chỉ dành cho máy local, được `.gitignore`
bỏ qua và không nằm trong Git; máy khác tự cài JDK 17 + Android SDK chính thức
(`platforms;android-35`, `build-tools;35.0.0`) hoặc chuẩn bị lại
`.android-tools/sdk`. Script biên dịch Java, đóng gói resource/DEX bằng SDK chính thức,
ký APK thử bằng khóa tại `android/.build-home/test-signing.jks`, xác minh chữ ký
v2/v3 và zip alignment trước khi cập nhật file tải trên web. Không cần tải
Gradle hoặc thư viện app bổ sung để dùng script này.

Giữ khóa ký thử nghiệm ở nơi an toàn để cài cập nhật đè cùng app. Khóa không nằm
trong Git/Docker. Máy khác cần có cùng khóa, hoặc gỡ app cũ trước khi cài bản ký
bằng khóa khác. Đây là khóa debug thử nghiệm, không dùng để phát hành chính thức.

Có project Gradle để mở trong Android Studio (Gradle 8.9+ phù hợp AGP 8.7.3).
Build bằng script trước để tạo khóa debug cùng tên; nếu build trong Android Studio,
APK nằm trong `android/app/build/outputs/apk/debug/`, cần chép bản đã xác minh vào
đường dẫn tải phía trên. File APK không nằm trong thư mục `static`.

## Giao tiếp và dữ liệu

- `POST /api/mobile/session`: đăng nhập web hiện có + CSRF, chỉ driver/admin;
  phát token ngẫu nhiên 24 giờ và thay thế phiên cũ. App đọc CSRF bằng
  `evaluateJavascript` ở đúng HTTPS origin, không cài JavaScript bridge.
- `POST /api/mobile/location`: chỉ chấp nhận bearer token GPS, không nhận cookie
  thay token, không cho chọn `user_id`/`truck_id`; kiểm tra tọa độ, sai số,
  timestamp UTC, thứ tự điểm và giới hạn kích thước/tần suất.
- `POST /api/mobile/stop`: thu hồi token, giữ điểm gần nhất để hiển thị đã dừng.
- Khóa tài khoản, đổi mật khẩu/vai trò, đổi xe hoặc mất phân công hợp lệ làm
  token không còn hiệu lực. Token chỉ được băm trong DB và mã hóa bằng Android
  Keystore trên điện thoại. Không lưu mật khẩu ở phần native.
- Bảng mới duy nhất `mobile_tracking_states`, mỗi tài khoản một hàng. Các bảng
  phơi, xăng, tài chính và phân công giữ nguyên. Chỉ admin xem GPS/tải APK;
  manager/accountant/driver không được mở trực tiếp các trang admin mới.
- Khi dừng mà mất mạng, điện thoại dừng lấy GPS ngay nhưng máy chủ có thể chưa
  nhận được yêu cầu thu hồi; trang admin sẽ báo mất cập nhật, phiên hết hạn sau
  tối đa 24 giờ. Điểm GPS không cập nhật quá 3 phút không hiển thị đang cập nhật.

## Xác thực và quay lui

Backend: `python -X utf8 -m unittest discover -s tests -p test_mobile_tracking.py -v`.
Kiểm thử URL native bằng `android/tests/ServerUrlTest.java` cùng `ServerUrl.java`.
Build script kiểm tra chữ ký và alignment APK.

Trước khi dùng thật, thử trên điện thoại: đăng nhập, cấp/từ chối quyền, tắt màn
hình/chuyển app, mất rồi có mạng, tắt GPS, dừng từ thông báo, đổi tài khoản,
thu hồi quyền và buộc dừng. Chưa có xác nhận trên thiết bị vật lý hoặc PostgreSQL
chỉ từ các kiểm thử SQLite/biên dịch.

Để quay lui: dừng chia sẻ trên các điện thoại và tắt bản triển khai thử; giữ bảng
mới nếu muốn bảo toàn điểm GPS. Sau khi hợp nhất `main`, head là `d8e9f0a1b2c3`.
Xuất dữ liệu cần giữ và lập kế hoạch riêng trước khi hạ schema có hai nhánh.
Hạ về `b8d2c4f6a091` sẽ xóa bảng GPS và hạ cả schema ngày hết hạn xe;
migration ngày hết hạn chặn quay lui nếu làm mất ngày đã sửa/tạo mới.
Không sửa migration cũ hoặc chạy downgrade toàn bộ cơ sở dữ liệu.
