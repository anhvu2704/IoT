"""YuNet face detection + SFace identity vectors, shared by the agent and the enrollment service.

SFace outputs 128-d vectors like the dlib model the DriverHub dashboard was written for, so the
MySQL `face_embedding` column and the backend stay unchanged. Vectors are L2-normalised and
compared with cosine similarity; `distance` = 1 - cosine.
"""
from __future__ import annotations

import hashlib
import threading
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent
YUNET = ROOT / 'face_detection_yunet_2023mar.onnx'
YUNET_SHA256 = '8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4'
SFACE = ROOT / 'face_recognition_sface_2021dec.onnx'
COSINE_THRESHOLD = 0.363  # OpenCV SFace recommendation
DISTANCE_THRESHOLD = 1 - COSINE_THRESHOLD


class FaceEngine:
    def __init__(self, score_threshold=.7):
        if hashlib.sha256(YUNET.read_bytes()).hexdigest() != YUNET_SHA256:
            raise RuntimeError('Missing/mismatched YuNet weights.')
        if not SFACE.is_file():
            raise RuntimeError(f'Thiếu {SFACE.name}.')
        self.detector = cv2.FaceDetectorYN.create(str(YUNET), '', (320, 320), score_threshold, .3, 5000)
        self.recognizer = cv2.FaceRecognizerSF.create(str(SFACE), '')
        # OpenCV DNN objects are not thread-safe; agent threads share one engine.
        self.lock = threading.Lock()

    def detect(self, bgr):
        """All faces as YuNet rows (x, y, w, h, 5 landmarks, score) in original-image coordinates,
        largest first. Same 320x320 letterbox as roi.FaceCropper used for training data."""
        h, w = bgr.shape[:2]
        scale = 320 / max(h, w)
        sw, sh = max(1, round(w * scale)), max(1, round(h * scale))
        lp, tp = (320 - sw) // 2, (320 - sh) // 2
        square = cv2.copyMakeBorder(cv2.resize(bgr, (sw, sh)), tp, 320 - sh - tp, lp, 320 - sw - lp,
                                    cv2.BORDER_CONSTANT, value=(0, 0, 0))
        with self.lock:
            _, faces = self.detector.detect(square)
        if faces is None or not len(faces):
            return []
        faces = faces.astype(np.float32).copy()
        xs, ys = [0, 4, 6, 8, 10, 12], [1, 5, 7, 9, 11, 13]  # box corner + 5 landmarks
        faces[:, xs] = (faces[:, xs] - lp) / scale
        faces[:, ys] = (faces[:, ys] - tp) / scale
        faces[:, 2:4] /= scale  # box width/height: scale only
        return sorted(faces, key=lambda r: r[2] * r[3], reverse=True)

    def feature(self, bgr, row):
        with self.lock:
            aligned = self.recognizer.alignCrop(bgr, row)
            f = self.recognizer.feature(aligned).reshape(-1).astype(np.float32)
        return f / (np.linalg.norm(f) + 1e-9), aligned

    @staticmethod
    def cosine(a, b):
        a, b = np.asarray(a, np.float32), np.asarray(b, np.float32)
        return float(a @ b / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-9))


def crop_box(row, shape, margin=.15):
    """Face crop with margin, clipped to the image; None when empty."""
    h, w = shape[:2]
    x, y, fw, fh = (float(v) for v in row[:4])
    l, t = max(0, int(x - fw * margin)), max(0, int(y - fh * margin))
    r, b = min(w, int(x + fw * (1 + margin))), min(h, int(y + fh * (1 + margin)))
    return (l, t, r, b) if r > l and b > t else None
