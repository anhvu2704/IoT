# CELL 17: XUẤT DEMO_PI_MULTITASK.PY
# Mục đích: Ghi demo camera ba nhánh, lọc xác suất theo thời gian và xử lý mất mặt.
# Kết quả: File demo_pi_multitask.py; chưa chạy camera.

"""Three task ONNX demo; independent outputs and bounded inference frequencies."""
from __future__ import annotations
import argparse
from collections import deque
import json
from pathlib import Path
import time
import cv2
import numpy as np
from PIL import Image
from benchmark_pi import Runner, preprocess, verify_model, summarize
from roi import FaceCropper


class TemporalDecision:
    def __init__(self, window_s=5., confirmation_s=2., confidence=.65):
        self.window_s, self.confirmation_s, self.confidence = window_s, confirmation_s, confidence
        self.history = deque()
        self.pending, self.pending_since = None, None

    def update(self, timestamp, probability, classes):
        if probability is None:
            # Missing face cannot retain a stale normal or drowsy decision.
            self.history.clear()
            self.pending, self.pending_since = None, None
            return dict(label='unknown', confirmed=False, confidence=None)
        self.history.append((timestamp, np.asarray(probability)))
        while self.history and timestamp - self.history[0][0] > self.window_s:
            self.history.popleft()
        average = np.mean([p for _, p in self.history], axis=0)
        value = classes[int(average.argmax())]
        if float(average.max()) < self.confidence:
            self.pending, self.pending_since = None, None
            return dict(label='unknown', confirmed=False, confidence=float(average.max()))
        if self.pending != value:
            self.pending, self.pending_since = value, timestamp
        return dict(label=value, confirmed=timestamp - self.pending_since >= self.confirmation_s,
                    confidence=float(average.max()))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', required=True)
    parser.add_argument('--camera', type=int, default=0)
    parser.add_argument('--video', help='Optional prerecorded file instead of a live camera')
    parser.add_argument('--seconds', type=float, default=60)
    parser.add_argument('--threads', type=int, default=4)
    parser.add_argument('--show', action='store_true')
    parser.add_argument('--output', default='multitask_pi_benchmark.json')
    args = parser.parse_args()
    if args.seconds <= 0 or args.threads < 1:
        parser.error('seconds and threads must be positive.')
    config_path = Path(args.config).resolve()
    root = config_path.parent
    config = json.loads(config_path.read_text(encoding='utf-8'))
    runners, metadata, last_run, latencies, states, decisions = {}, {}, {}, {}, {}, {}
    for task, item in config['tasks'].items():
        model = root / item['model']
        metadata[task] = json.loads((root / item['metadata']).read_text(encoding='utf-8'))
        verify_model(model, metadata[task])
        runners[task] = Runner(model, args.threads)
        last_run[task], latencies[task] = -float('inf'), []
        states[task] = dict(label='unknown', confirmed=False, confidence=None)
        decisions[task] = TemporalDecision(window_s=item.get('window_s', 1.),
            confirmation_s=item.get('confirmation_s', .5), confidence=item.get('confidence', .65))
    cropper = FaceCropper()
    cap = cv2.VideoCapture(args.video if args.video else args.camera)
    if not cap.isOpened():
        raise RuntimeError('Cannot open video source; CSI/Picamera2 may need an adapter.')
    loops, loop_latencies, detection_latencies = 0, [], []
    try:
        ok, frame = cap.read()
        if not ok:
            raise RuntimeError('First frame could not be read.')
        # Fixed-shape dummy warmup is not counted in the measured camera FPS.
        for task, runner in runners.items():
            size = metadata[task]['imgsz']
            for _ in range(5):
                runner(np.zeros((1, size, size, 3), dtype=np.float32))
        started, last_log = time.perf_counter(), -float('inf')
        while time.perf_counter() - started < args.seconds:
            loop_start = time.perf_counter()
            ok, frame = cap.read()
            if not ok:
                break
            now = loop_start - started
            # A prerecorded video's temporal decisions use source timestamps, not decode speed.
            timeline = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000 if args.video else now
            due = [task for task, item in config['tasks'].items()
                   if timeline - last_run[task] >= 1 / item['hz']]
            face = None
            if any(metadata[t]['roi'] == 'face' for t in due):
                detect_start = time.perf_counter()
                face = cropper(frame)
                detection_latencies.append(time.perf_counter() - detect_start)
            for task in due:
                start = time.perf_counter()
                roi = frame if metadata[task]['roi'] == 'whole_frame' else face
                probability = None
                if roi is not None:
                    image = Image.fromarray(cv2.cvtColor(roi, cv2.COLOR_BGR2RGB))
                    probability = runners[task](preprocess(image, metadata[task]))
                states[task] = decisions[task].update(timeline, probability, metadata[task]['classes'])
                last_run[task] = timeline
                latencies[task].append(time.perf_counter() - start)
            if now - last_log >= 1:
                print(json.dumps(dict(time_s=round(timeline, 2), states=states)))
                last_log = now
            if args.show:
                for i, (task, state) in enumerate(states.items()):
                    text = f"{task}: {state['label']} confirmed={state['confirmed']}"
                    cv2.putText(frame, text, (12, 30 + i * 30), cv2.FONT_HERSHEY_SIMPLEX,
                                .65, (0, 255, 0), 2)
                cv2.imshow('DMS three tasks', frame)
                if cv2.waitKey(1) & 0xff == ord('q'):
                    break
            loops += 1
            loop_latencies.append(time.perf_counter() - loop_start)
        elapsed = time.perf_counter() - started
    finally:
        cap.release()
        if args.show:
            cv2.destroyAllWindows()
    if not loops:
        raise RuntimeError('No frames were measured.')
    report = dict(mode='prerecorded_decode' if args.video else 'live_camera',
        threads=args.threads, elapsed_s=elapsed, captured_frames=loops,
        camera_loop_fps=loops / elapsed, camera_loop=summarize(loop_latencies),
        face_detection=summarize(detection_latencies) if detection_latencies else None,
        tasks={task: dict(updates=len(values), updates_per_wall_second=len(values) / elapsed,
                         preprocess_plus_inference=summarize(values) if values else None)
               for task, values in latencies.items()},
        note='Camera-loop FPS is not per-model inference FPS. Scheduling/thresholds '
             'are demo settings, not calibrated event-detection performance.')
    Path(args.output).write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
