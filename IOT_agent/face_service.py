"""DriverHub enrollment model service on SFace (drop-in for iotdoan/ai_model/api.py, which needs dlib).

dlib/face_recognition has no wheel for Raspberry Pi (aarch64, Python 3.13). This service keeps the
same endpoints and JSON shapes (/health, /preview, /encode, /enroll-batch, /verify) so the NestJS
backend works unchanged, and produces the 128-d SFace vectors the agent uses to identify drivers.

Run: .venv/bin/python face_service.py   (listens on 127.0.0.1:8000; only NestJS should call it)
"""
from __future__ import annotations

import base64
import binascii
import io
import os

import cv2
import numpy as np
from flask import Flask, jsonify, request
from PIL import Image, ImageOps, UnidentifiedImageError

from face_engine import COSINE_THRESHOLD, DISTANCE_THRESHOLD, FaceEngine

app = Flask(__name__)
engine = FaceEngine()
Image.MAX_IMAGE_PIXELS = 16_000_000
MODEL_NAME = 'opencv-sface-128'


class ModelError(Exception):
    def __init__(self, status, detail):
        super().__init__(detail)
        self.status, self.detail = status, detail


@app.errorhandler(ModelError)
def model_error(error):
    # FastAPI-style body: the backend reads `detail`.
    return jsonify(detail=error.detail), error.status


def read_image(data_url):
    if not isinstance(data_url, str) or len(data_url) > 4_200_000:
        raise ModelError(413, 'Ảnh cần nhỏ hơn 3 MB.')
    try:
        header, encoded = data_url.split(',', 1)
        if header not in ('data:image/jpeg;base64', 'data:image/png;base64', 'data:image/webp;base64'):
            raise ValueError('Invalid image type')
        raw = base64.b64decode(encoded, validate=True)
        if len(raw) > 3_000_000:
            raise ModelError(413, 'Ảnh cần nhỏ hơn 3 MB.')
        with Image.open(io.BytesIO(raw)) as photo:
            photo = ImageOps.exif_transpose(photo).convert('RGB')
            photo.thumbnail((960, 960))
            return cv2.cvtColor(np.asarray(photo), cv2.COLOR_RGB2BGR)
    except (ValueError, binascii.Error, UnidentifiedImageError, OSError, Image.DecompressionBombError):
        raise ModelError(400, 'Ảnh không hợp lệ hoặc không thể đọc.')


def encode(data_url):
    bgr = read_image(data_url)
    faces = engine.detect(bgr)
    if len(faces) != 1:
        raise ModelError(400, 'Ảnh cần có đúng một khuôn mặt rõ nét, nhìn thẳng.')
    row = faces[0]
    feature, _ = engine.feature(bgr, row)
    x, y, w, h = (float(v) for v in row[:4])
    m = max(w, h) * .2
    H, W = bgr.shape[:2]
    crop = bgr[max(0, int(y - m)):min(H, int(y + h + m)), max(0, int(x - m)):min(W, int(x + w + m))]
    avatar = Image.fromarray(cv2.cvtColor(crop, cv2.COLOR_BGR2RGB))
    avatar.thumbnail((320, 320))
    buf = io.BytesIO()
    avatar.save(buf, format='JPEG', quality=85)
    return feature, 'data:image/jpeg;base64,' + base64.b64encode(buf.getvalue()).decode('ascii')


def body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ModelError(422, 'Yêu cầu cần JSON.')
    return data


@app.get('/health')
def health():
    return jsonify(status='ready', model=MODEL_NAME, threshold=DISTANCE_THRESHOLD, face_detector='yunet')


@app.post('/preview')
def preview():
    # Inspect only: frames and vectors are never persisted by this endpoint.
    data = body()
    pose = data.get('pose', 'front')
    if pose not in ('front', 'left', 'right'):
        raise ModelError(422, 'pose không hợp lệ.')
    bgr = read_image(data.get('image'))
    height, width = bgr.shape[:2]
    faces = engine.detect(bgr)
    result = dict(acceptable=False, face_count=len(faces), box=None, pose=pose, quality=None)

    def feedback(code, message):
        return jsonify({**result, 'code': code, 'message': message})

    if not faces:
        return feedback('no_face', 'Camera chưa bắt rõ khuôn mặt. Giữ yên một chút và tránh ánh sáng phản vào kính.')
    if len(faces) > 1:
        return feedback('multiple_faces', 'Chỉ để một người trong khung hình.')
    row = faces[0]
    left, top = max(0, int(row[0])), max(0, int(row[1]))
    right, bottom = min(width, int(row[0] + row[2])), min(height, int(row[1] + row[3]))
    face_width, face_height = right - left, bottom - top
    result['box'] = dict(x=left / width, y=top / height, width=face_width / width, height=face_height / height)
    if face_width < max(80, width * .22) or face_height < height * .28:
        return feedback('too_far', 'Đưa khuôn mặt lại gần camera hơn.')
    if face_width > width * .65 or face_height > height * .82:
        return feedback('too_close', 'Lùi ra một chút để thấy toàn bộ khuôn mặt.')
    if abs((left + right) / (2 * width) - .5) > .16 or abs((top + bottom) / (2 * height) - .56) > .18:
        return feedback('off_center', 'Di chuyển khuôn mặt vào giữa khung hình.')
    gray = cv2.cvtColor(bgr[top:bottom, left:right], cv2.COLOR_BGR2GRAY)
    brightness, sharpness = float(gray.mean()), float(cv2.Laplacian(gray, cv2.CV_64F).var())
    result['quality'] = dict(brightness=round(brightness, 1), sharpness=round(sharpness, 1))
    if brightness < 45:
        return feedback('too_dark', 'Thiếu sáng. Hãy quay về phía có ánh sáng.')
    if brightness > 225:
        return feedback('too_bright', 'Ánh sáng quá gắt. Hãy tránh chiếu sáng trực tiếp.')
    if sharpness < 35:
        return feedback('blurry', 'Giữ yên khuôn mặt và lau sạch camera nếu ảnh mờ.')
    eyes = sorted([row[4:6], row[6:8]], key=lambda eye: eye[0])
    eye_span = float(np.linalg.norm(eyes[1] - eyes[0]))
    if eye_span < 15:
        return feedback('landmarks_missing', 'Hãy đưa khuôn mặt lại gần và nhìn về camera.')
    yaw = float((row[8] - (eyes[0][0] + eyes[1][0]) / 2) / eye_span)
    roll = float(np.degrees(np.arctan2(eyes[1][1] - eyes[0][1], eyes[1][0] - eyes[0][0])))
    result['quality'].update(yaw=round(yaw, 3), roll=round(roll, 1))
    if abs(roll) > 15:
        return feedback('tilted', 'Giữ đầu thẳng, không nghiêng vai.')
    # "Left" and "right" are the person's own directions, matching the mirrored preview.
    correct = {'front': abs(yaw) <= .12, 'left': .16 <= yaw <= .5, 'right': -.5 <= yaw <= -.16}[pose]
    if not correct:
        return feedback('adjust_pose', {'front': 'Nhìn thẳng vào camera.',
                                        'left': 'Quay mặt nhẹ sang trái, vẫn để camera thấy cả hai mắt.',
                                        'right': 'Quay mặt nhẹ sang phải, vẫn để camera thấy cả hai mắt.'}[pose])
    result['acceptable'] = True
    return feedback('ready', 'Đúng tư thế. Giữ yên để tự động lấy mẫu.')


@app.post('/encode')
def enroll():
    feature, avatar = encode(body().get('image'))
    return jsonify(embedding=feature.tolist(), avatar=avatar)


@app.post('/enroll-batch')
def enroll_batch():
    data = body()
    images = data.get('images')
    if not isinstance(images, list) or not 1 <= len(images) <= 8:
        raise ModelError(422, 'Cần 1-8 ảnh.')
    # Thêm vào bộ mẫu đã có: `reference` là vector các mẫu cũ (cùng người). Mẫu mới phải khớp
    # khuôn mặt đã đăng ký, và vector đại diện được tính lại trên toàn bộ mẫu cũ + mới.
    reference = data.get('reference') or []
    if not isinstance(reference, list) or len(reference) > 200 or not all(
            isinstance(v, list) and len(v) == 128 and all(isinstance(x, (int, float)) for x in v) for v in reference):
        raise ModelError(422, 'Bộ mẫu cũ không hợp lệ.')
    reference_centroid = None
    if reference:
        reference_centroid = np.mean(np.asarray(reference, np.float32), axis=0)
        reference_centroid /= np.linalg.norm(reference_centroid) + 1e-9
    samples = []
    for index, image in enumerate(images):
        try:
            feature, avatar = encode(image)
        except ModelError as error:
            raise ModelError(error.status, f'Ảnh số {index + 1}: {error.detail}') from error
        if any(engine.cosine(feature, s['embedding']) < COSINE_THRESHOLD for s in samples):
            raise ModelError(400, 'Các mẫu không cùng một người hoặc khuôn mặt quá khác biệt. '
                                  'Hãy chọn lại ảnh rõ nét của cùng nhân viên.')
        if reference_centroid is not None and engine.cosine(feature, reference_centroid) < COSINE_THRESHOLD:
            raise ModelError(400, f'Ảnh số {index + 1} không khớp khuôn mặt đã đăng ký. '
                                  'Chỉ thêm ảnh của chính bạn, hoặc chọn "thay toàn bộ" để đăng ký lại.')
        samples.append(dict(embedding=feature.tolist(), avatar=avatar))
    centroid = np.mean([s['embedding'] for s in samples] + list(reference), axis=0)
    centroid /= np.linalg.norm(centroid) + 1e-9
    return jsonify(embedding=centroid.tolist(), avatar=samples[0]['avatar'], samples=samples,
                   sample_count=len(samples), model=MODEL_NAME)


@app.post('/verify')
def verify():
    data = body()
    registered = np.asarray(data.get('embedding') or [], np.float32)
    if registered.shape != (128,) or not np.isfinite(registered).all():
        raise ModelError(400, 'Vector khuôn mặt không hợp lệ.')
    similarity = engine.cosine(registered, encode(data.get('image'))[0])
    return jsonify(matched=similarity >= COSINE_THRESHOLD, distance=1 - similarity,
                   similarity=round(max(0., min(100., similarity * 100)), 2))


if __name__ == '__main__':
    app.run(host=os.environ.get('FACE_SERVICE_HOST', '127.0.0.1'),
            port=int(os.environ.get('FACE_SERVICE_PORT', 8000)), threaded=True)
