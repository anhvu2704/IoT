"""Vietnamese voice alerts through the Raspberry Pi 3.5 mm jack.

Each alert sentence is synthesised once with gTTS (needs internet only the first time) and cached
as WAV in sounds/, then played with `aplay` on the headphone jack, so alerts work offline.
If a clip cannot be made, a beep is played instead so the driver is still warned.
"""
from __future__ import annotations

import hashlib
import logging
import os
import queue
import subprocess
import threading
import time
from pathlib import Path

import numpy as np

log = logging.getLogger('driverhub-agent')

ENABLED = os.environ.get('VOICE_ALERTS', 'true').lower() == 'true'
# bcm2835 "Headphones" = 3.5 mm jack. plughw converts the WAV format for the card.
DEVICE = os.environ.get('AUDIO_DEVICE', 'plughw:CARD=Headphones,DEV=0')
VOLUME = os.environ.get('AUDIO_VOLUME', '100%')
# Repeat the warning every N seconds while the condition lasts.
REPEAT_S = float(os.environ.get('VOICE_REPEAT', 6))
SOUNDS = Path(__file__).with_name('sounds')

MESSAGES = {
    'drowsiness': 'Cảnh báo! Bạn đang ngủ gật. Hãy dừng xe nghỉ ngơi.',
    'yawn': 'Bạn có dấu hiệu mệt mỏi. Hãy chú ý lái xe.',
    'distraction': 'Cảnh báo! Hãy tập trung nhìn đường.',
    'phone': 'Cảnh báo! Không sử dụng điện thoại khi lái xe.',
}
# Most dangerous first: if several alerts fire together, say the worst one.
PRIORITY = ['drowsiness', 'phone', 'distraction', 'yawn']


def _clip_path(text):
    return SOUNDS / f"{hashlib.sha1(text.encode()).hexdigest()[:12]}.wav"


def _synthesise(text, wav):
    from gtts import gTTS  # imported lazily: only needed when a clip is missing
    mp3 = wav.with_suffix('.mp3')
    gTTS(text, lang='vi').save(str(mp3))
    subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-i', str(mp3), '-ar', '44100', '-ac', '1', str(wav)],
                   check=True, timeout=30)
    mp3.unlink(missing_ok=True)


def _beep(wav):
    t = np.linspace(0, .25, int(44100 * .25), endpoint=False)
    tone = (np.sin(2 * np.pi * 1000 * t) * 0.6 * 32767).astype('<i2')
    pcm = np.concatenate([tone, np.zeros(4410, '<i2')] * 3).tobytes()
    import wave
    with wave.open(str(wav), 'wb') as f:
        f.setnchannels(1), f.setsampwidth(2), f.setframerate(44100), f.writeframes(pcm)


def _with_beep(beep, wav):
    """One WAV = beep then the spoken warning (aplay fails to reopen the jack between two files)."""
    out = wav.with_name(wav.stem + '_beep.wav')
    if out.exists() and out.stat().st_mtime >= max(beep.stat().st_mtime, wav.stat().st_mtime):
        return out
    import wave
    frames = []
    for src in (beep, wav):
        with wave.open(str(src), 'rb') as f:
            params = f.getparams()
            frames.append(f.readframes(f.getnframes()))
    with wave.open(str(out), 'wb') as f:
        f.setparams(params)
        f.writeframes(frames[0] + frames[1])
    return out


class VoiceAlerts(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.q, self.last = queue.Queue(maxsize=4), {}
        self.clips = {}
        if not ENABLED:
            return
        SOUNDS.mkdir(exist_ok=True)
        beep = SOUNDS / 'beep.wav'
        if not beep.exists():
            _beep(beep)
        for flag, text in MESSAGES.items():
            wav = _clip_path(text)
            if not wav.exists():
                try:
                    _synthesise(text, wav)
                    log.info('Đã tạo giọng nói cảnh báo %s', flag)
                except Exception as error:
                    log.warning('Không tạo được giọng nói %s (%s), dùng tiếng bíp', flag, error)
                    wav = beep
            self.clips[flag] = _with_beep(beep, wav) if wav != beep else beep
        if VOLUME:
            card = DEVICE.split('CARD=')[-1].split(',')[0] if 'CARD=' in DEVICE else None
            if card:
                subprocess.run(['amixer', '-q', '-c', card, 'sset', 'PCM', VOLUME], check=False)
        log.info('Cảnh báo giọng nói bật: thiết bị %s, nhắc lại mỗi %.0f s', DEVICE, REPEAT_S)

    def update(self, active, now):
        """Called every analysed frame with the currently active alerts {flag: level}."""
        if not ENABLED or not active:
            return
        flag = next((f for f in PRIORITY if f in active), next(iter(active)))
        if now - self.last.get(flag, -1e9) < REPEAT_S or self.q.full():
            return
        self.last[flag] = now
        self.q.put_nowait(flag)

    def run(self):
        if not ENABLED:
            return
        while True:
            flag = self.q.get()
            clip = self.clips.get(flag, SOUNDS / 'beep.wav')
            try:
                subprocess.run(['aplay', '-q', '-D', DEVICE, str(clip)], check=True, timeout=20,
                               stderr=subprocess.PIPE)
            except Exception as error:
                stderr = getattr(error, 'stderr', b'') or b''
                log.warning('Không phát được âm thanh: %s %s', error, stderr.decode(errors='ignore').strip())
                time.sleep(2)
