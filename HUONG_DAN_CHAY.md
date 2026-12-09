# Hướng dẫn chạy DriverHub + agent DMS

```
IoT/CK/
├── IOT/            app demo cũ (độc lập, không dùng trong hệ thống này)
├── IOT_agent/      agent chạy trên Pi + face_service (model đăng ký khuôn mặt SFace)
├── iotdoan/        dashboard: backend NestJS (3000), frontend Next.js (3001)
└── start_pi.sh     chạy/dừng toàn bộ trên Pi
```

Thành phần và nơi chạy:

| Thành phần | Cách A: tất cả trên Pi | Cách B: dashboard trên Windows |
|---|---|---|
| MySQL/MariaDB | Pi | Windows |
| face_service.py (cổng 8000) | Pi | Windows (chạy cạnh backend) |
| Backend (3000) + Frontend (3001) | Pi | Windows |
| agent.py + USB camera | Pi | Pi |

`DEVICE_API_KEY` trong `iotdoan/backend/.env` và `IOT_agent/.env` **phải giống nhau**.

---

## Cách A: chạy tất cả trên Raspberry Pi (đã cài sẵn)

```bash
cd ~/IoT/CK
./start_pi.sh          # khởi động tất cả
./start_pi.sh stop     # dừng tất cả
tail -f logs/agent.log # xem log agent (logs/backend.log, logs/frontend.log, logs/face_service.log)
```

Mở dashboard từ máy bất kỳ trong LAN: `http://<IP Pi>:3001` → đăng nhập `ad` / `ad` → **Giám sát trực tiếp**.

Muốn dùng webcam của máy đang xem (đăng ký khuôn mặt) thì mở `https://<IP Pi>:3443`. Chứng chỉ tự ký nên trình duyệt sẽ cảnh báo lần đầu: bấm **Nâng cao → Tiếp tục truy cập**.

Sau khi sửa code dashboard thì build lại:
```bash
cd ~/IoT/CK/iotdoan/backend && npm run build
cd ~/IoT/CK/iotdoan/frontend && npm run build
```

---

## Cách B: dashboard trên Windows, Pi chỉ chạy agent

### 1. Cài trên Windows
- **Node.js 20 LTS trở lên**: https://nodejs.org
- **MySQL 8** hoặc MariaDB (hoặc XAMPP). Tạo user, ví dụ `driverhub` / `driverhub`.
- **Python 3.11+**: https://python.org (tick *Add to PATH*).

### 2. Chép mã nguồn sang Windows
- Cả thư mục `iotdoan` (bỏ `node_modules`, `.next`, `dist` nếu có).
- Từ `IOT_agent`, chỉ cần 4 file cho face_service, đặt chung một thư mục, ví dụ `C:\driverhub\face_service\`:
  `face_service.py`, `face_engine.py`, `face_detection_yunet_2023mar.onnx`, `face_recognition_sface_2021dec.onnx`

> Không dùng `iotdoan/ai_model/api.py` (dlib). Dashboard và agent phải cùng model SFace thì mới nhận ra nhau.

### 3. face_service (PowerShell)
```powershell
cd C:\driverhub\face_service
py -m venv .venv
.\.venv\Scripts\pip install opencv-python numpy pillow flask
.\.venv\Scripts\python face_service.py      # giữ cửa sổ này mở; nghe 127.0.0.1:8000
```

### 4. Backend (cửa sổ PowerShell mới)
Tạo `iotdoan\backend\.env`:
```dotenv
PORT=3000
NODE_ENV=production
MYSQL_HOST=127.0.0.1
MYSQL_PORT=3306
MYSQL_USER=driverhub
MYSQL_PASSWORD=driverhub
MYSQL_DB=iotdb
AI_MODEL_URL=http://127.0.0.1:8000
RECOGNITION_DEVICE_ID=raspi_cam_01
DEVICE_API_KEY=<giống hệt khóa trong IOT_agent/.env trên Pi>
ADMIN_USERNAME=ad
ADMIN_PASSWORD=ad
ADMIN_NAME=Administrator
```
```powershell
cd C:\driverhub\iotdoan\backend
npm ci
npm run db:init
npm run db:face-datasets
npm run build
npm run start:prod
```

### 5. Frontend (cửa sổ PowerShell mới)
`iotdoan\frontend\.env`:
```dotenv
BACKEND_URL=http://127.0.0.1:3000/api/v1
COOKIE_SECURE=false
```
```powershell
cd C:\driverhub\iotdoan\frontend
npm ci
npm run build
npm run start            # http://localhost:3001
```

### 6. Mở tường lửa Windows (PowerShell chạy *Run as Administrator*)
```powershell
New-NetFirewallRule -DisplayName "DriverHub backend" -Direction Inbound -Protocol TCP -LocalPort 3000 -Action Allow -Profile Private
New-NetFirewallRule -DisplayName "DriverHub web" -Direction Inbound -Protocol TCP -LocalPort 3001 -Action Allow -Profile Private
```
Mạng LAN trong Windows phải đặt là **Private**. Cổng 3000 cho Pi gọi vào; cổng 3001 cho máy khác xem dashboard.

### 7. Trên Pi: trỏ agent về Windows
Lấy IP máy Windows bằng `ipconfig` (ví dụ `192.168.1.20`). Sửa `~/IoT/CK/IOT_agent/.env`:
```dotenv
SERVER_URL=http://192.168.1.20:3000/api/v1
DEVICE_API_KEY=<cùng khóa với backend Windows>
```
```bash
cd ~/IoT/CK
./start_pi.sh stop       # tắt dashboard đang chạy trên Pi (nếu có)
./start_pi.sh agent      # chỉ chạy agent
tail -f logs/agent.log   # thấy "Agent raspi_cam_01 -> http://192.168.1.20:3000/api/v1" và không có cảnh báo lỗi kết nối
```
Kiểm tra từ Pi: `curl http://192.168.1.20:3000/api/v1/docs` phải trả về trang (không bị timeout).

---

## Sử dụng
1. **Đăng ký tài xế**: Quản lý tài xế → Thêm hồ sơ → tải 1–8 ảnh chân dung rõ mặt.
   Webcam trên web chỉ chạy ở `localhost` hoặc HTTPS. Trên máy Windows mở `http://localhost:3001` thì dùng webcam được.
2. **Giám sát trực tiếp**: video từ Pi, tên người lái, ngủ gật / ngáp / mất tập trung / điện thoại.
   Bấm **Hiệu chỉnh** khi tài xế nhìn thẳng, mắt mở bình thường. Agent cũng tự hiệu chỉnh ~2 giây đầu khi có người mới ngồi vào.
3. **Lịch sử vi phạm**: cảnh báo đã xác nhận, kèm ảnh (ảnh chỉ có khi nhận ra tài xế).
4. **Điểm danh**: tài xế đăng nhập → Điểm danh khuôn mặt → đứng trước camera Pi.

## Tuỳ chỉnh agent (`IOT_agent/.env`)
| Biến | Mặc định | Ý nghĩa |
|---|---|---|
| `VIEW` | `front` | `front`: webcam trước mặt; `side`: camera bên phải tài xế |
| `CAMERA_INDEX` | `0` | số thứ tự camera, hoặc đường dẫn file video để demo |
| `ANALYZE_HZ` | `4` | số khung phân tích mỗi giây |
| `STREAM_FPS` | `6` | khung/giây gửi lên dashboard khi có người xem |
| `ALERT_COOLDOWN` | `20` | giây tối thiểu giữa 2 cảnh báo cùng loại |
| `EMPTY_SEAT_S` | `10` | không thấy mặt quá số giây này = ghế trống, không cảnh báo |
| `AUTO_CALIBRATE` | `true` | tự hiệu chỉnh khi đổi người lái |

## Lỗi thường gặp
- **Dashboard báo thiết bị offline**: xem `logs/agent.log`. `Backend HTTP 401` = sai `DEVICE_API_KEY`; lỗi kết nối = sai `SERVER_URL` hoặc tường lửa.
- **Video đen**: phòng tối hoặc ống kính bị che; thử `CAMERA_INDEX` khác.
- **"Chưa kết nối được model nhận diện" khi đăng ký**: face_service chưa chạy hoặc `AI_MODEL_URL` sai.
- **Không có ảnh trong lịch sử vi phạm**: người lái chưa được nhận ra (chưa đăng ký hoặc khác góc/ánh sáng quá nhiều).
