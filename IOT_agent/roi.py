# CELL 15: XUẤT ROI.PY CHO PI
# Mục đích: Ghi code YuNet ROI dùng trên Raspberry Pi, cùng thuật toán với lúc chuẩn bị dữ liệu.
# Kết quả: File roi.py; không mở camera Colab.

"""Shared training/Pi YuNet ROI. Missing faces remain unknown, never full-frame."""
import hashlib
from pathlib import Path
import cv2

MODEL_NAME = 'face_detection_yunet_2023mar.onnx'
MODEL_SHA256 = '8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4'


class FaceCropper:
    def __init__(self):
        model = Path(__file__).with_name(MODEL_NAME)
        if not model.is_file() or hashlib.sha256(model.read_bytes()).hexdigest() != MODEL_SHA256:
            raise RuntimeError('Missing/mismatched YuNet weights. Rerun notebook setup or use the complete Pi bundle.')
        self.detector = cv2.FaceDetectorYN.create(str(model), '', (320, 320), .7, .3, 5000)

    def __call__(self, bgr):
        h, w = bgr.shape[:2]
        scale = 320 / max(h, w)
        sw, sh = max(1, round(w * scale)), max(1, round(h * scale))
        small = cv2.resize(bgr, (sw, sh))
        left_pad, top_pad = (320 - sw) // 2, (320 - sh) // 2
        square = cv2.copyMakeBorder(small, top_pad, 320 - sh - top_pad,
                                   left_pad, 320 - sw - left_pad, cv2.BORDER_CONSTANT, value=(0, 0, 0))
        _, faces = self.detector.detect(square)
        if faces is None or not len(faces):
            return None
        # Largest face is the documented single-person assumption.
        x, y, fw, fh = max(faces, key=lambda box: box[2] * box[3])[:4]
        x, y = (x - left_pad) / scale, (y - top_pad) / scale
        fw, fh = fw / scale, fh / scale
        pad_x, pad_y = fw * .15, fh * .15
        left, top = max(0, int(x - pad_x)), max(0, int(y - pad_y))
        right, bottom = min(w, int(x + fw + pad_x)), min(h, int(y + fh + pad_y))
        return bgr[top:bottom, left:right].copy() if right > left and bottom > top else None
