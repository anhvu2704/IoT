"""MediaPipe Face Landmarker without the mediapipe package (Raspberry Pi 4 friendly).

mediapipe wheels for aarch64 / Python 3.13 require the ARMv8 AES extension, which the Pi 4
(Cortex-A72, BCM2711) lacks, so they abort with SIGILL. This module runs the same
face_landmarks_detector.tflite (taken from face_landmarker.task) on LiteRT/XNNPACK and reuses the
YuNet face box + eye landmarks as the ROI, so MediaPipe's own face detector is not needed.
"""
from __future__ import annotations

import zipfile
from pathlib import Path

import cv2
import numpy as np

SIZE = 256
ROI_SCALE = 1.5  # MediaPipe FaceDetectionFrontDetectionToRoi: square_long, scale 1.5


class FaceMesh:
    def __init__(self, task_path, threads=4):
        try:
            from ai_edge_litert.interpreter import Interpreter
        except ImportError:
            from tflite_runtime.interpreter import Interpreter
        with zipfile.ZipFile(Path(task_path)) as z:
            content = z.read('face_landmarks_detector.tflite')
        self.interpreter = Interpreter(model_content=content, num_threads=threads)
        self.interpreter.allocate_tensors()
        self.input_index = self.interpreter.get_input_details()[0]['index']
        outs = {tuple(o['shape']): o['index'] for o in self.interpreter.get_output_details()}
        self.landmarks_index = outs[(1, 1, 1, 1434)]
        self.presence_index = outs[(1, 1, 1, 1)]
        self.interpreter.set_tensor(self.input_index, np.zeros((1, SIZE, SIZE, 3), np.float32))
        self.interpreter.invoke()

    def __call__(self, bgr, row, min_presence=0.5):
        """478 landmarks (x, y) in the rotated 256x256 ROI, or None.

        `row` is a YuNet face row in original-image coordinates. EAR/MAR are scale and rotation
        invariant, so callers can use ROI coordinates directly.
        """
        x, y, w, h = (float(v) for v in row[:4])
        center = (x + w / 2, y + h / 2)
        side = max(w, h) * ROI_SCALE
        angle = float(np.degrees(np.arctan2(row[7] - row[5], row[6] - row[4])))  # level the eyes
        m = cv2.getRotationMatrix2D(center, angle, SIZE / side)
        m[:, 2] += (SIZE / 2 - center[0], SIZE / 2 - center[1])
        crop = cv2.warpAffine(bgr, m, (SIZE, SIZE), flags=cv2.INTER_LINEAR,
                              borderMode=cv2.BORDER_CONSTANT)
        rgb = cv2.cvtColor(crop, cv2.COLOR_BGR2RGB).astype(np.float32)[None] * (1 / 255.)
        self.interpreter.set_tensor(self.input_index, rgb)
        self.interpreter.invoke()
        presence = 1 / (1 + np.exp(-float(self.interpreter.get_tensor(self.presence_index).reshape(-1)[0])))
        if presence < min_presence:
            return None
        return self.interpreter.get_tensor(self.landmarks_index).reshape(478, 3)[:, :2].copy()
