"""DriverHub DMS agent for Raspberry Pi: camera -> on-device models -> DriverHub dashboard.

One process owns the camera and does everything the Pi is responsible for:
  * driver monitoring (drowsy / yawn / distracted / phone) with temporal confirmation,
  * identifying who is driving with the SFace vectors registered on the dashboard,
  * POST /telemetry with a snapshot when an alert is confirmed (with a per-type cooldown),
  * live status every second and an annotated MJPEG-ready frame stream while an admin watches,
  * check-in/check-out VERIFY jobs from the dashboard queue (replaces iotdoan/ai_model/pi_worker.py,
    because two programs cannot share the camera).

Configuration: .env next to this file (see .env.example). Run: .venv/bin/python agent.py
"""
from __future__ import annotations

import base64
import logging
import os
import queue
import threading
import time
from pathlib import Path

env_file = Path(__file__).with_name('.env')
if env_file.exists():
    for line in env_file.read_text(encoding='utf-8').splitlines():
        if '=' in line and not line.lstrip().startswith('#'):
            key, value = line.split('=', 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))

import cv2
import numpy as np
import requests

from dms import DmsPipeline
from face_engine import COSINE_THRESHOLD, FaceEngine
from voice import VoiceAlerts

SERVER_URL = os.environ.get('SERVER_URL', 'http://127.0.0.1:3000').rstrip('/')
if not SERVER_URL.endswith('/api/v1'):
    SERVER_URL += '/api/v1'
DEVICE_ID = os.environ.get('DEVICE_ID', 'raspi_cam_01')
DEVICE_KEY = os.environ.get('DEVICE_API_KEY', '')
CAMERA = os.environ.get('CAMERA_INDEX', '0')
VIEW = os.environ.get('VIEW', 'front')
ANALYZE_HZ = float(os.environ.get('ANALYZE_HZ', 4))
STREAM_FPS = float(os.environ.get('STREAM_FPS', 6))
ALERT_COOLDOWN = float(os.environ.get('ALERT_COOLDOWN', 20))
CAPTURE_TIMEOUT = min(30, max(3, float(os.environ.get('CAPTURE_TIMEOUT', 12))))
THREADS = int(os.environ.get('THREADS', os.cpu_count() or 4))
AUTO_CALIBRATE = os.environ.get('AUTO_CALIBRATE', 'true').lower() == 'true'
ID_INTERVAL, FACE_LOST_RESET = 1.0, 3.0
# Face missing for longer than this = empty seat: no alerts at all (no-face distraction is off by default, see dms.py).
EMPTY_SEAT_S = float(os.environ.get('EMPTY_SEAT_S', 10))
# Automatic attendance: check in a recognised driver after AUTO_CHECKIN_S seconds in the seat,
# check out after the seat has been empty for AUTO_CHECKOUT_S seconds (or another driver sits down).
AUTO_ATTENDANCE = os.environ.get('AUTO_ATTENDANCE', 'true').lower() == 'true'
AUTO_CHECKIN_S = float(os.environ.get('AUTO_CHECKIN_S', 3))
AUTO_CHECKOUT_S = float(os.environ.get('AUTO_CHECKOUT_S', 120))
# Seconds an alert must stay confirmed before it fires (a quick glance away is not distraction).
ALERT_DELAY = {'distraction': float(os.environ.get('DISTRACTION_DELAY_S', 2))}
# Dashboard on/off switch; kept on disk so a restarted agent stays paused.
PAUSE_FILE = Path(__file__).with_name('monitoring_paused')
LEVEL_COLOR = {'CRITICAL': (60, 60, 255), 'WARNING': (0, 176, 255)}
FLAG_TEXT = {'drowsiness': 'NGU GAT', 'phone': 'DIEN THOAI', 'distraction': 'MAT TAP TRUNG', 'yawn': 'NGAP'}

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
log = logging.getLogger('driverhub-agent')
session = requests.Session()
session.headers.update({'x-device-key': DEVICE_KEY, 'x-device-id': DEVICE_ID})


def cloud(method, path, **kwargs):
    response = session.request(method, f'{SERVER_URL}{path}', timeout=(5, 15), **kwargs)
    if not response.ok:
        # Never log headers or image payloads.
        raise RuntimeError(f'Backend HTTP {response.status_code} cho {path}')
    return response.json().get('data')


class Camera(threading.Thread):
    """Reads continuously and keeps only the newest frame, so analysis never lags behind."""

    def __init__(self):
        super().__init__(daemon=True)
        self.cap = cv2.VideoCapture(int(CAMERA) if CAMERA.isdigit() else CAMERA)
        if not self.cap.isOpened():
            raise SystemExit('Không mở được camera. Kiểm tra CAMERA_INDEX.')
        self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
        self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
        self.frame, self.seq, self.cond = None, 0, threading.Condition()
        # A video file (demo/test) is played at its own frame rate and looped, like a live camera.
        self.file_fps = self.cap.get(cv2.CAP_PROP_FPS) if not CAMERA.isdigit() else 0

    def run(self):
        while True:
            ok, frame = self.cap.read()
            if not ok:
                if self.file_fps:
                    self.cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                time.sleep(.2)
                continue
            if self.file_fps:
                time.sleep(1 / self.file_fps)
            with self.cond:
                self.frame, self.seq = frame, self.seq + 1
                self.cond.notify_all()

    def latest(self, after=-1, timeout=2.):
        with self.cond:
            self.cond.wait_for(lambda: self.seq > after, timeout)
            return self.frame, self.seq


class Agent:
    def __init__(self):
        self.engine = FaceEngine()
        self.dms = DmsPipeline(self.engine, view=VIEW, threads=THREADS)
        self.camera = Camera()
        self.voice = VoiceAlerts()  # spoken warnings on the 3.5 mm jack
        self.drivers, self.drivers_t = [], -1e9
        self.identity, self.id_t, self.face_seen = None, -1e9, -1e9
        self.calib = None  # samples collected for auto-calibration of the current driver
        self.overlay, self.status, self.lock = {}, {}, threading.Lock()
        self.prev_alerts, self.last_alert, self.alert_since = {}, {}, {}
        self.alerts_q = queue.Queue(maxsize=20)
        self.attendance_q = queue.Queue(maxsize=20)
        self.att_driver, self.att_candidate = None, None  # checked-in driver; (driver_id, since)
        self.watched, self.commands = False, []
        self.fps = 0.
        self.paused = PAUSE_FILE.exists()

    # ---------------- identity ----------------
    def refresh_drivers(self, now):
        if now - self.drivers_t < 30:
            return
        self.drivers_t = now
        try:
            rows = cloud('GET', '/device/drivers') or []
            self.drivers = [dict(r, vec=np.asarray(r['embedding'], np.float32)) for r in rows
                            if len(r.get('embedding') or []) == 128]
        except Exception as error:
            log.warning('Không tải được danh sách tài xế: %s', error)

    def identify(self, frame, row, now):
        if row is None:
            if now - self.face_seen > FACE_LOST_RESET and self.identity is not None:
                self.identity, self.calib = None, None
            return
        self.face_seen = now
        if now - self.id_t < ID_INTERVAL:
            return
        self.id_t = now
        feature, _ = self.engine.feature(frame, row)
        best, score = None, -1.
        for d in self.drivers:
            s = self.engine.cosine(feature, d['vec'])
            if s > score:
                best, score = d, s
        matched = best is not None and score >= COSINE_THRESHOLD
        new = dict(driver_id=best['id'] if matched else None, name=best['full_name'] if matched else None,
                   code=best.get('driver_code') if matched else None, score=round(score, 3), matched=matched)
        if self.identity is None or self.identity['driver_id'] != new['driver_id']:
            log.info('Người lái: %s (%.2f)', new['name'] or 'người lạ', score)
            self.calib = [] if AUTO_CALIBRATE else None  # new driver: re-learn head pose and open-eye EAR
            self.dms.reset()
        self.identity = new

    def auto_calibrate(self, result):
        """First ~2 s of a new driver looking roughly ahead, eyes open -> personal baseline."""
        if self.calib is None or not result['pose'] or not result['eyes']:
            return
        if result['pose']['deviation'] < 1.5:
            self.calib.append((result['pose'], result['eyes']['ear']))
        if len(self.calib) >= 8:
            yaw = float(np.median([p['yaw'] for p, _ in self.calib]))
            pitch = float(np.median([p['pitch'] for p, _ in self.calib]))
            ear = float(np.median([e for _, e in self.calib]))
            self.dms.calibrate(dict(yaw=yaw, pitch=pitch), ear)
            log.info('Hiệu chỉnh: yaw=%.2f pitch=%.2f EAR mở=%.3f -> ngưỡng nhắm %.3f',
                     yaw, pitch, ear, self.dms.baseline['ear_thr'])
            self.calib = None

    def set_paused(self, paused):
        if paused == self.paused:
            return
        self.paused = paused
        if paused:
            PAUSE_FILE.touch()
        else:
            PAUSE_FILE.unlink(missing_ok=True)
            # Start clean: no half-built alert from before the pause.
            self.dms.reset()
            self.prev_alerts, self.alert_since, self.att_candidate = {}, {}, None
            self.face_seen = time.monotonic()  # don't treat the pause as an empty seat
        log.info('Giám sát %s từ dashboard', 'TẠM DỪNG' if paused else 'BẬT LẠI')

    # ---------------- automatic attendance ----------------
    def auto_attendance(self, now):
        if not AUTO_ATTENDANCE:
            return
        ident = self.identity
        if ident and ident['matched']:
            if self.att_candidate is None or self.att_candidate[0] != ident['driver_id']:
                self.att_candidate = (ident['driver_id'], now)
            elif (ident['driver_id'] != (self.att_driver or {}).get('driver_id')
                  and now - self.att_candidate[1] >= AUTO_CHECKIN_S):
                if self.att_driver:
                    self.queue_attendance(self.att_driver, 'CHECK_OUT', None, 'Tự động: đổi người lái')
                self.att_driver = dict(driver_id=ident['driver_id'], name=ident['name'])
                self.queue_attendance(self.att_driver, 'CHECK_IN', ident['score'], 'Tự động: nhận diện khi ngồi vào ghế')
        elif now - self.face_seen > FACE_LOST_RESET:
            self.att_candidate = None
        if self.att_driver and now - self.face_seen >= AUTO_CHECKOUT_S:
            self.queue_attendance(self.att_driver, 'CHECK_OUT', None,
                                  f'Tự động: ghế trống {AUTO_CHECKOUT_S:.0f} giây')
            self.att_driver = None

    def queue_attendance(self, driver, check_type, score, notes):
        payload = dict(driver_id=driver['driver_id'], check_type=check_type, device_id=DEVICE_ID, notes=notes)
        if score is not None:
            payload['confidence_score'] = round(min(100., max(0., score * 100)), 2)
        try:
            self.attendance_q.put_nowait((payload, driver['name']))
        except queue.Full:
            log.warning('Hàng đợi điểm danh đầy, bỏ qua %s', check_type)

    def attendance_forever(self):
        while True:
            payload, name = self.attendance_q.get()
            for attempt in range(5):
                try:
                    data = cloud('POST', '/attendance/auto', json=payload) or {}
                    if data.get('recorded'):
                        log.info('Điểm danh tự động %s: %s', payload['check_type'], name)
                    else:
                        log.info('Bỏ qua %s cho %s (%s)', payload['check_type'], name, data.get('reason'))
                    break
                except Exception as error:
                    log.warning('Điểm danh tự động thất bại (%s), thử lại', error)
                    time.sleep(5 * (attempt + 1))

    # ---------------- main analysis loop ----------------
    def analyse_forever(self):
        seq, period, times = -1, 1 / ANALYZE_HZ, []
        while True:
            started = time.monotonic()
            frame, seq = self.camera.latest(seq)
            if frame is None:
                continue
            now = time.monotonic()
            self.refresh_drivers(now)
            for command in self.take_commands():
                if command == 'calibrate':
                    self.calib = []
                elif command in ('pause', 'resume'):
                    self.set_paused(command == 'pause')
            if self.paused:
                # Camera and video stay on; no analysis, alerts, voice or attendance.
                with self.lock:
                    self.overlay = dict(paused=True)
                    self.status = dict(view=VIEW, paused=True, faces=0, identity=None, alerts={}, tasks={},
                                       eyes=None, pose=None, phone=None, calibrating=False, baseline=self.dms.baseline,
                                       analyze_fps=0, analyze_ms=0, time=time.time())
                time.sleep(period)
                continue
            rows = self.engine.detect(frame)
            row = rows[0] if rows else None
            self.identify(frame, row, now)
            self.auto_attendance(now)
            result = self.dms.analyse(frame, row, now)
            self.auto_calibrate(result)
            present = now - self.face_seen < EMPTY_SEAT_S
            raw = self.dms.active_alerts(result) if present else {}
            self.alert_since = {f: self.alert_since.get(f, now) for f in raw}
            active = {f: lvl for f, lvl in raw.items() if now - self.alert_since[f] >= ALERT_DELAY.get(f, 0)}
            self.voice.update(active, now)
            for flag, level in active.items():
                if flag not in self.prev_alerts and now - self.last_alert.get(flag, -1e9) >= ALERT_COOLDOWN:
                    self.last_alert[flag] = now
                    self.queue_alert(frame, flag, level, result)
            self.prev_alerts = active
            times.append(time.monotonic())
            times = [t for t in times if times[-1] - t < 5]
            self.fps = (len(times) - 1) / max(1e-6, times[-1] - times[0]) if len(times) > 1 else 0.
            with self.lock:
                self.overlay = dict(row=row, faces=len(rows), result=result, active=active, identity=self.identity)
                self.status = self.build_status(result, active, len(rows), (time.monotonic() - started) * 1000)
                self.status['driver_present'] = present
            time.sleep(max(0., period - (time.monotonic() - started)))

    def build_status(self, result, active, faces, ms):
        return dict(view=VIEW, faces=faces, identity=self.identity, alerts=active,
                    tasks={t: dict(label=r['label'], probs=r['probs'], classes=r['classes'],
                                   state=r['temporal']['label'], confirmed=r['temporal']['confirmed'],
                                   confidence=r['temporal']['confidence'])
                           for t, r in result['tasks'].items()},
                    eyes=result['eyes'], pose=result['pose'], phone=result['phone'],
                    calibrating=self.calib is not None, baseline=self.dms.baseline,
                    analyze_fps=round(self.fps, 1), analyze_ms=round(ms, 1), time=time.time())

    # ---------------- overlay / snapshots ----------------
    def annotate(self, frame, overlay):
        img = frame.copy()
        if overlay.get('paused'):
            cv2.putText(img, 'TAM DUNG GIAM SAT', (10, 30), cv2.FONT_HERSHEY_SIMPLEX, .8, (200, 200, 200), 2)
            cv2.putText(img, time.strftime('%H:%M:%S'), (img.shape[1] - 95, img.shape[0] - 10),
                        cv2.FONT_HERSHEY_SIMPLEX, .5, (255, 255, 255), 1)
            return img
        row, ident, active = overlay.get('row'), overlay.get('identity'), overlay.get('active') or {}
        if row is not None:
            x, y, w, h = (int(v) for v in row[:4])
            color = (80, 200, 80) if ident and ident['matched'] else (0, 176, 255)
            cv2.rectangle(img, (x, y), (x + w, y + h), color, 2)
            label = ident['name'] if ident and ident['matched'] else 'Nguoi la'
            cv2.putText(img, _ascii(label), (x, max(18, y - 8)), cv2.FONT_HERSHEY_SIMPLEX, .6, color, 2)
        phone = (overlay.get('result') or {}).get('phone')
        if phone:
            cv2.rectangle(img, (phone['x'], phone['y']), (phone['x'] + phone['w'], phone['y'] + phone['h']), (60, 60, 255), 2)
        for i, (flag, level) in enumerate(active.items()):
            cv2.putText(img, FLAG_TEXT.get(flag, flag), (10, 30 + 30 * i), cv2.FONT_HERSHEY_SIMPLEX, .8,
                        LEVEL_COLOR[level], 2)
        cv2.putText(img, time.strftime('%H:%M:%S'), (img.shape[1] - 95, img.shape[0] - 10),
                    cv2.FONT_HERSHEY_SIMPLEX, .5, (255, 255, 255), 1)
        return img

    def queue_alert(self, frame, flag, level, result):
        with self.lock:
            overlay = dict(self.overlay, active={flag: level}, result=result, identity=self.identity)
        try:
            self.alerts_q.put_nowait((self.annotate(frame, overlay), flag, level, result, self.identity))
        except queue.Full:
            log.warning('Hàng đợi cảnh báo đầy, bỏ qua %s', flag)

    def send_alerts_forever(self):
        while True:
            img, flag, level, result, ident = self.alerts_q.get()
            payload = dict(device_id=DEVICE_ID, alert_level=level,
                           drowsiness_detected=flag == 'drowsiness',
                           distraction_detected=flag in ('distraction', 'phone'),
                           yawn_detected=flag == 'yawn')
            if flag == 'phone':
                payload['head_pose'] = 'using_phone'
            elif result['pose']:
                payload['head_pose'] = f"yaw={result['pose']['yaw']:+.2f} pitch={result['pose']['pitch']:.2f}"
            if result['eyes']:
                payload['eye_aspect_ratio'] = result['eyes']['ear']
            if ident and ident['matched']:
                # The backend files snapshots per driver, so a photo needs a recognised driver.
                payload['driver_id'] = ident['driver_id']
                ok, jpg = cv2.imencode('.jpg', img, [cv2.IMWRITE_JPEG_QUALITY, 82])
                if ok:
                    payload['snapshot_base64'] = 'data:image/jpeg;base64,' + base64.b64encode(jpg).decode('ascii')
            try:
                cloud('POST', '/telemetry', json=payload)
                log.info('Đã gửi cảnh báo %s (%s) tài xế=%s', flag, level, (ident or {}).get('name'))
            except Exception as error:
                log.warning('Gửi cảnh báo thất bại: %s', error)

    # ---------------- live status + stream ----------------
    def take_commands(self):
        with self.lock:
            commands, self.commands = self.commands, []
        return commands

    def live_forever(self):
        last_status, seq = 0., -1
        while True:
            started = time.monotonic()
            send_frame = self.watched
            if not send_frame and started - last_status < 1:
                time.sleep(.1)
                continue
            body = {}
            with self.lock:
                body['status'], overlay = self.status, self.overlay
            if send_frame:
                frame, seq = self.camera.latest(seq, timeout=1)
                if frame is not None:
                    ok, jpg = cv2.imencode('.jpg', self.annotate(frame, overlay), [cv2.IMWRITE_JPEG_QUALITY, 70])
                    if ok:
                        body['frame'] = base64.b64encode(jpg).decode('ascii')
            try:
                data = cloud('POST', '/device/live', json=body) or {}
                self.watched = bool(data.get('watched'))
                if data.get('commands'):
                    with self.lock:
                        self.commands += data['commands']
                last_status = started
            except Exception as error:
                self.watched = False
                log.warning('Không gửi được trạng thái live: %s', error)
                time.sleep(3)
            if send_frame:
                time.sleep(max(0., 1 / STREAM_FPS - (time.monotonic() - started)))

    # ---------------- check-in / check-out jobs ----------------
    def verify(self, embedding):
        registered = np.asarray(embedding, np.float32)
        deadline, seq, best = time.monotonic() + CAPTURE_TIMEOUT, -1, -1.
        error = 'Không tìm thấy khuôn mặt rõ nét trước camera Raspberry Pi.'
        while time.monotonic() < deadline:
            frame, seq = self.camera.latest(seq, timeout=1)
            if frame is None:
                continue
            faces = self.engine.detect(frame)
            if len(faces) != 1:
                error = 'Cần đúng một khuôn mặt trước camera.' if faces else error
                continue
            score = self.engine.cosine(registered, self.engine.feature(frame, faces[0])[0])
            best = max(best, score)
            if score >= COSINE_THRESHOLD:
                return dict(matched=True, distance=1 - score, similarity=round(min(100., score * 100), 2))
            error = 'Khuôn mặt không khớp tài khoản đã đăng nhập. Vui lòng kiểm tra hồ sơ.'
        raise RuntimeError(error)

    def jobs_forever(self):
        while True:
            try:
                job = cloud('GET', '/device/recognition/jobs')
                if not job:
                    time.sleep(1)
                    continue
                try:
                    if job['operation'] != 'VERIFY' or not job['payload'].get('embedding'):
                        raise RuntimeError('Thao tác không được agent hỗ trợ.')
                    log.info('Yêu cầu %s cho tài xế %s', job['payload'].get('check_type'), job['payload'].get('driver_name'))
                    result = dict(self.verify(job['payload']['embedding']), device_id=DEVICE_ID)
                    response = dict(lease=job['lease'], result=result)
                except Exception as error:
                    response = dict(lease=job['lease'], error=str(error)[:500])
                cloud('POST', f"/device/recognition/jobs/{job['id']}/result", json=response)
                log.info('Hoàn tất %s: %s', job['operation'], 'lỗi' if response.get('error') else 'khớp')
            except Exception as error:
                log.warning('Hàng đợi điểm danh: %s', error)
                time.sleep(5)

    def run(self):
        if not DEVICE_KEY:
            raise SystemExit('Thiếu DEVICE_API_KEY trong .env.')
        log.info('Agent %s -> %s (view=%s, %d luồng)', DEVICE_ID, SERVER_URL, VIEW, THREADS)
        if self.paused:
            log.info('Giám sát đang TẠM DỪNG (bật lại trên dashboard)')
        self.camera.start()
        self.voice.start()
        for target in (self.send_alerts_forever, self.live_forever, self.jobs_forever, self.attendance_forever):
            threading.Thread(target=target, daemon=True).start()
        self.analyse_forever()


def _ascii(text):
    """cv2.putText cannot draw Vietnamese diacritics."""
    import unicodedata
    text = text.replace('đ', 'd').replace('Đ', 'D')
    return unicodedata.normalize('NFKD', text).encode('ascii', 'ignore').decode()


if __name__ == '__main__':
    try:
        Agent().run()
    except KeyboardInterrupt:
        log.info('Agent dừng.')
