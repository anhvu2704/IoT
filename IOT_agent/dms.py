"""Driver monitoring pipeline (same logic as web_app.py of the standalone IOT demo, without Flask).

view='front': webcam facing the driver -> YOLO11n COCO phone detector + YuNet head pose (behavior),
              EAR/MAR from face landmarks (vigilance / yawn).
view='side':  camera on the driver's right (State Farm layout) -> the trained ONNX classifiers.
"""
from __future__ import annotations

import json
import os
import time

import cv2
import numpy as np
from PIL import Image

from benchmark_pi import Runner, preprocess, verify_model
from demo_pi_multitask import TemporalDecision
from face_engine import ROOT, crop_box
from face_mesh import FaceMesh

YOLO_MODEL = ROOT / 'yolo11n_coco_320.onnx'
LANDMARK_MODEL = ROOT / 'face_landmarker.task'
PHONE_CLASS, YOLO_SIZE = 67, 320
PHONE_CONF, PHONE_NEAR_FACE_CONF = 0.30, 0.12
EYE_R = (33, 160, 158, 133, 153, 144)  # p1..p6 of the EAR formula (Soukupová & Čech 2016)
EYE_L = (362, 385, 387, 263, 373, 380)
MOUTH = (78, 308, 13, 14, 82, 87, 312, 317)  # 2 inner corners + 3 upper/lower lip pairs
EAR_DEFAULT_THR, MAR_THR = 0.21, 0.55
POSE_LIMIT = dict(yaw=0.35, pitch=0.18)
NO_FACE_DISTRACTION = os.environ.get('NO_FACE_DISTRACTION', 'false').lower() == 'true'
# Dashboard labels: task class -> (telemetry flag, alert level)
ALERTS = {('vigilance', 'drowsy'): ('drowsiness', 'CRITICAL'),
          ('behavior', 'phone'): ('phone', 'CRITICAL'),
          ('behavior', 'distracted'): ('distraction', 'WARNING'),
          ('yawn', 'yawn'): ('yawn', 'WARNING')}


def _sigmoid(x):
    return float(1 / (1 + np.exp(-x)))


def _ear(p, idx):
    p1, p2, p3, p4, p5, p6 = (p[i] for i in idx)
    return float((np.linalg.norm(p2 - p6) + np.linalg.norm(p3 - p5)) / (2 * np.linalg.norm(p1 - p4) + 1e-6))


def _overlap(a, b):
    return not (a['x'] + a['w'] < b['x'] or b['x'] + b['w'] < a['x'] or
                a['y'] + a['h'] < b['y'] or b['y'] + b['h'] < a['y'])


def head_pose(row):
    """yaw ~ 0 looking straight (nose between eyes); pitch = nose position between eyes and mouth."""
    re, le, nose = row[4:6], row[6:8], row[8:10]
    mouth = (row[10:12] + row[12:14]) / 2
    eye_mid = (re + le) / 2
    eye_dist = float(np.linalg.norm(le - re)) + 1e-6
    return (float((nose[0] - eye_mid[0]) / eye_dist),
            float((nose[1] - eye_mid[1]) / (mouth[1] - eye_mid[1] + 1e-6)))


class DmsPipeline:
    def __init__(self, engine, view='front', config='deployment_resource.json', threads=4,
                 phone_interval=.5):
        import onnxruntime as ort
        self.engine, self.view, self.phone_interval = engine, view, phone_interval
        opt = ort.SessionOptions()
        opt.intra_op_num_threads, opt.inter_op_num_threads = threads, 1
        opt.add_session_config_entry('session.intra_op.allow_spinning', '0')
        self.yolo = ort.InferenceSession(str(YOLO_MODEL), sess_options=opt, providers=['CPUExecutionProvider'])
        self.yolo_input = self.yolo.get_inputs()[0].name
        self.mesh = FaceMesh(LANDMARK_MODEL, threads)
        cfg = json.loads((ROOT / config).read_text(encoding='utf-8'))
        self.tasks = {}
        for task, item in cfg['tasks'].items():
            meta = json.loads((ROOT / item['metadata']).read_text(encoding='utf-8'))
            runner = None
            if view == 'side':
                verify_model(ROOT / item['model'], meta)
                runner = Runner(ROOT / item['model'], threads)
            self.tasks[task] = dict(item=item, meta=meta, runner=runner)
        self.baseline = dict(yaw=0.0, pitch=0.55, ear_thr=EAR_DEFAULT_THR)
        self.phone_cache = (-1e9, 0.0, None)
        self.reset()

    def reset(self):
        self.decisions = {t: TemporalDecision(window_s=v['item'].get('window_s', 1.),
                                              confirmation_s=v['item'].get('confirmation_s', .5),
                                              confidence=v['item'].get('confidence', .65))
                          for t, v in self.tasks.items()}

    # ---------------- front-camera components ----------------
    def detect_phone(self, bgr, face_zone):
        h, w = bgr.shape[:2]
        scale = YOLO_SIZE / max(h, w)
        nw, nh = round(w * scale), round(h * scale)
        px, py = (YOLO_SIZE - nw) // 2, (YOLO_SIZE - nh) // 2
        img = cv2.copyMakeBorder(cv2.resize(bgr, (nw, nh)), py, YOLO_SIZE - nh - py, px, YOLO_SIZE - nw - px,
                                 cv2.BORDER_CONSTANT, value=(114, 114, 114))
        x = cv2.cvtColor(img, cv2.COLOR_BGR2RGB).astype(np.float32).transpose(2, 0, 1)[None] / 255.
        out = self.yolo.run(None, {self.yolo_input: x})[0][0]  # (84, 2100)
        scores = out[4 + PHONE_CLASS]
        for i in np.argsort(scores)[::-1][:10]:
            conf = float(scores[i])
            if conf < PHONE_NEAR_FACE_CONF:
                break
            cx, cy, bw, bh = out[:4, i]
            l, t = (cx - bw / 2 - px) / scale, (cy - bh / 2 - py) / scale
            box = dict(x=int(max(0, l)), y=int(max(0, t)), w=int(bw / scale), h=int(bh / scale))
            # A phone at the ear is often half hidden by the hand: lower threshold near the face.
            if conf >= PHONE_CONF or (face_zone and _overlap(box, face_zone)):
                return conf, box
        return float(scores.max()), None

    def front_behavior(self, bgr, row, now):
        if now - self.phone_cache[0] >= self.phone_interval:
            zone = None
            if row is not None:
                x, y, w, h = (float(v) for v in row[:4])
                zone = dict(x=x - w, y=y - .3 * h, w=3 * w, h=2.8 * h)
            self.phone_cache = (now, *self.detect_phone(bgr, zone))
        _, conf, phone_box = self.phone_cache
        p_phone = float(np.clip(.6 + conf * 1.2, 0, .99)) if phone_box else 0.0
        pose = None
        if row is None:
            # Không thấy mặt thì không đủ căn cứ để báo mất tập trung (có thể là ghế trống, ngược sáng,
            # camera lệch). Mất tập trung chỉ được tính từ góc quay đầu khi thấy rõ mặt.
            # NO_FACE_DISTRACTION=true để bật lại cách cũ (mất mặt = quay đi = mất tập trung).
            p_dist = 0.8 if NO_FACE_DISTRACTION else 0.0
        else:
            yaw, pitch = head_pose(row)
            dev = max(abs(yaw - self.baseline['yaw']) / POSE_LIMIT['yaw'],
                      abs(pitch - self.baseline['pitch']) / POSE_LIMIT['pitch'])
            p_dist = float(np.clip(.75 * dev, 0, .98))
            pose = dict(yaw=round(yaw, 3), pitch=round(pitch, 3), deviation=round(dev, 2))
        rest = 1 - p_phone
        probs = np.array([rest * p_dist, rest * (1 - p_dist), p_phone], np.float32)  # distracted, normal, phone
        return probs, phone_box, round(conf, 3), pose

    def eye_mouth(self, bgr, row):
        p = self.mesh(bgr, row)
        if p is None:
            return None, None, None
        ear = (_ear(p, EYE_R) + _ear(p, EYE_L)) / 2
        gaps = [np.linalg.norm(p[a] - p[b]) for a, b in zip(MOUTH[2::2], MOUTH[3::2])]
        mar = float(np.mean(gaps) / (np.linalg.norm(p[MOUTH[0]] - p[MOUTH[1]]) + 1e-6))
        p_closed = _sigmoid((self.baseline['ear_thr'] - ear) / 0.015)
        p_yawn = _sigmoid((mar - MAR_THR) / 0.05)
        info = dict(ear=round(ear, 3), mar=round(mar, 3), ear_thr=round(self.baseline['ear_thr'], 3), mar_thr=MAR_THR)
        return (np.array([1 - p_closed, p_closed], np.float32),
                np.array([1 - p_yawn, p_yawn], np.float32), info)

    def calibrate(self, pose, ear):
        """Driver looks straight with eyes open: store head pose and a personal eye-closed threshold."""
        if pose:
            self.baseline.update(yaw=pose['yaw'], pitch=pose['pitch'])
        if ear:
            self.baseline['ear_thr'] = float(np.clip(.7 * ear, .15, .26))
        self.reset()

    # ---------------- one analysed frame ----------------
    def analyse(self, bgr, row, timestamp):
        """Per-task probabilities + temporal decisions. `row` is the driver's YuNet face (or None)."""
        out = dict(phone=None, pose=None, eyes=None, tasks={})
        probs = {}
        if self.view == 'front':
            p_beh, phone_box, phone_conf, pose = self.front_behavior(bgr, row, timestamp)
            probs['behavior'] = p_beh
            out.update(phone=phone_box and dict(phone_box, conf=phone_conf), pose=pose)
            if row is not None:
                p_vig, p_yawn, info = self.eye_mouth(bgr, row)
                out['eyes'] = info
                probs['vigilance'], probs['yawn'] = p_vig, p_yawn
        else:
            face = None
            if row is not None and (box := crop_box(row, bgr.shape)):
                l, t, r, b = box
                face = Image.fromarray(cv2.cvtColor(bgr[t:b, l:r], cv2.COLOR_BGR2RGB))
            whole = Image.fromarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
            for task, v in self.tasks.items():
                roi = whole if v['meta']['roi'] == 'whole_frame' else face
                probs[task] = None if roi is None else v['runner'](preprocess(roi, v['meta']))
        for task, v in self.tasks.items():
            p = probs.get(task)
            classes = v['meta']['classes']
            out['tasks'][task] = dict(
                classes=classes, probs=None if p is None else [round(float(x), 4) for x in p],
                label=None if p is None else classes[int(np.argmax(p))],
                temporal=self.decisions[task].update(timestamp, p, classes))
        return out

    @staticmethod
    def active_alerts(result):
        """Confirmed alerts as {flag: level}."""
        active = {}
        for task, r in result['tasks'].items():
            t = r['temporal']
            if t['confirmed'] and (task, t['label']) in ALERTS:
                flag, level = ALERTS[(task, t['label'])]
                active[flag] = level
        return active
