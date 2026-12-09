# CELL 16: XUẤT BENCHMARK_PI.PY
# Mục đích: Ghi code preprocessing, ONNX Runtime, checksum và đo thời gian chạy model trên Pi.
# Kết quả: File benchmark_pi.py; chưa đo FPS Pi tại Colab.

"""Headless Raspberry Pi inference benchmark and optional camera demo.

Install: pip install numpy pillow onnxruntime
For INT8: pip install ai-edge-litert  (or a compatible tflite-runtime build)
For camera: pip install opencv-python
"""
from __future__ import annotations

import argparse
import hashlib
import json
import platform
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps


def preprocess(image, metadata):
    image = ImageOps.exif_transpose(image).convert('RGB')
    base, size = int(metadata['base_size']), int(metadata['imgsz'])
    image = ImageOps.pad(image, (base, base), method=Image.Resampling.BILINEAR,
                        color=(114, 114, 114), centering=(0.5, 0.5))
    image = image.resize((size, size), resample=Image.Resampling.BILINEAR)
    return np.asarray(image, dtype=np.float32)[None, ...] / 255.0


def affine_quantize(x, detail):
    dtype = detail['dtype']
    if np.issubdtype(dtype, np.integer):
        scale, zero = detail['quantization']
        if scale <= 0:
            raise ValueError('Missing per-tensor input quantization parameters.')
        bounds = np.iinfo(dtype)
        return np.clip(np.rint(x / scale + zero), bounds.min, bounds.max).astype(dtype)
    return x.astype(dtype)


def affine_dequantize(x, detail):
    if np.issubdtype(x.dtype, np.integer):
        scale, zero = detail['quantization']
        if scale <= 0:
            raise ValueError('Missing output quantization parameters.')
        return (x.astype(np.float32) - zero) * scale
    return x.astype(np.float32)


class Runner:
    def __init__(self, model_path, threads):
        self.path = Path(model_path)
        if self.path.suffix.lower() == '.onnx':
            import onnxruntime as ort
            options = ort.SessionOptions()
            options.intra_op_num_threads = threads
            options.inter_op_num_threads = 1
            # Nhiều session chạy nối tiếp trên Pi 4 nhân: luồng spin-wait của session trước tranh CPU
            # với session sau, nên tắt spinning.
            options.add_session_config_entry('session.intra_op.allow_spinning', '0')
            self.session = ort.InferenceSession(str(self.path), sess_options=options,
                                                providers=['CPUExecutionProvider'])
            self.input_name = self.session.get_inputs()[0].name
            self.kind = 'onnxruntime_cpu'
        elif self.path.suffix.lower() == '.tflite':
            try:
                from ai_edge_litert.interpreter import Interpreter
            except ImportError:
                from tflite_runtime.interpreter import Interpreter
            self.interpreter = Interpreter(model_path=str(self.path), num_threads=threads)
            self.interpreter.allocate_tensors()
            self.input_detail = self.interpreter.get_input_details()[0]
            self.output_detail = self.interpreter.get_output_details()[0]
            self.kind = 'tflite_cpu'
        else:
            raise ValueError('Use a .onnx or .tflite export.')

    def __call__(self, nhwc):
        if self.kind == 'onnxruntime_cpu':
            out = self.session.run(None, {
                self.input_name: np.ascontiguousarray(nhwc.transpose(0, 3, 1, 2))})[0]
        else:
            value = nhwc
            shape = tuple(self.input_detail['shape'])
            if shape[1] == 3 and shape[-1] != 3:
                value = nhwc.transpose(0, 3, 1, 2)
            value = affine_quantize(np.ascontiguousarray(value), self.input_detail)
            self.interpreter.set_tensor(self.input_detail['index'], value)
            self.interpreter.invoke()
            out = affine_dequantize(self.interpreter.get_tensor(
                self.output_detail['index']), self.output_detail)
        return out.reshape(-1)


def verify_model(model, metadata):
    for item in metadata.get('artifacts', {}).values():
        if item['filename'] == Path(model).name:
            digest = hashlib.sha256(Path(model).read_bytes()).hexdigest()
            if digest != item['sha256']:
                raise ValueError('Model checksum differs from metadata; use the matching bundle.')
            return
    raise ValueError('Model filename is not registered in metadata.json.')


def summarize(latencies):
    return dict(p50_ms=float(np.quantile(latencies, .5) * 1000),
                p95_ms=float(np.quantile(latencies, .95) * 1000),
                mean_ms=float(np.mean(latencies) * 1000))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--model', required=True)
    parser.add_argument('--metadata', required=True)
    parser.add_argument('--image', help='A real driver image for repeated-image benchmark')
    parser.add_argument('--camera', type=int, help='OpenCV camera index; omit to benchmark an image')
    parser.add_argument('--seconds', type=float, default=60)
    parser.add_argument('--iterations', type=int, default=200)
    parser.add_argument('--warmup', type=int, default=20)
    parser.add_argument('--threads', type=int, default=4)
    parser.add_argument('--show', action='store_true', help='Show camera preview on a desktop')
    parser.add_argument('--output', default='pi_benchmark.json')
    args = parser.parse_args()
    if args.threads < 1 or args.iterations < 1 or args.warmup < 0 or args.seconds <= 0:
        parser.error('threads, iterations and seconds must be positive; warmup cannot be negative.')
    if args.camera is None and not args.image:
        parser.error('Supply --image or --camera.')
    metadata = json.loads(Path(args.metadata).read_text(encoding='utf-8'))
    verify_model(args.model, metadata)
    runner = Runner(args.model, args.threads)
    common = dict(hardware=platform.platform(), machine=platform.machine(),
                  runtime=runner.kind, threads=args.threads, model=str(Path(args.model).resolve()),
                  model_size_mb=Path(args.model).stat().st_size / 1024**2,
                  input_size=metadata['imgsz'], warmup=args.warmup)
    if args.camera is None:
        with Image.open(args.image) as im:
            original = im.copy()
        value = preprocess(original, metadata)
        for _ in range(args.warmup):
            runner(value)
        inference, pipeline = [], []
        for _ in range(args.iterations):
            start = time.perf_counter()
            x = preprocess(original, metadata)
            after_preprocess = time.perf_counter()
            probabilities = runner(x)
            end = time.perf_counter()
            inference.append(end - after_preprocess)
            pipeline.append(end - start)
        label = metadata['classes'][int(probabilities.argmax())]
        report = dict(**common, mode='repeated_image_no_camera_or_disk_io',
            iterations=args.iterations, inference=summarize(inference),
            preprocess_plus_inference=summarize(pipeline),
            serial_pipeline_fps_estimate=1 / float(np.mean(pipeline)), prediction=label,
            confidence=float(probabilities.max()))
    else:
        import cv2
        cap = cv2.VideoCapture(args.camera)
        if not cap.isOpened():
            raise RuntimeError('Camera could not be opened. Picamera2 may need a separate adapter.')
        try:
            # Exclude warmup, camera opening, and initial exposure adjustment from timings.
            for _ in range(args.warmup):
                ok, frame = cap.read()
                if not ok:
                    raise RuntimeError('Camera read failed during warmup.')
                runner(preprocess(Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)), metadata))
            started = time.perf_counter()
            inference, pipeline, n = [], [], 0
            while time.perf_counter() - started < args.seconds:
                start = time.perf_counter()
                ok, frame = cap.read()
                if not ok:
                    raise RuntimeError('Camera read failed.')
                x = preprocess(Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)), metadata)
                infer_start = time.perf_counter()
                probabilities = runner(x)
                inference.append(time.perf_counter() - infer_start)
                if args.show:
                    label = metadata['classes'][int(probabilities.argmax())]
                    cv2.putText(frame, f'{label} {probabilities.max():.2f}', (15, 35),
                                cv2.FONT_HERSHEY_SIMPLEX, .8, (0, 255, 0), 2)
                    cv2.imshow('DMS frame classifier', frame)
                    if cv2.waitKey(1) & 0xff == ord('q'):
                        break
                pipeline.append(time.perf_counter() - start)
                n += 1
            elapsed = time.perf_counter() - started
            if not pipeline:
                raise RuntimeError('No camera frames were measured.')
            report = dict(**common, mode='camera_pipeline', preview=args.show,
                measured_frames=n, elapsed_seconds=elapsed, measured_fps=n / elapsed,
                inference=summarize(inference), capture_preprocess_inference=summarize(pipeline))
        finally:
            cap.release()
            if args.show:
                cv2.destroyAllWindows()
    Path(args.output).write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
