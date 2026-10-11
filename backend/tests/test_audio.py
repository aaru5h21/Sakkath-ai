"""Audio analysis: real RMS/FFT bands and beat detection (no randomness)."""

import numpy as np
import pytest

from jarvis.voice.audio import AudioAnalyser, RingBuffer

SR = 16000


def _tone(freq, seconds=0.1, amp=0.5):
    t = np.arange(int(SR * seconds)) / SR
    return (amp * np.sin(2 * np.pi * freq * t)).astype(np.float32)


def test_silence_is_zero():
    a = AudioAnalyser(SR)
    out = a.analyse(np.zeros(SR // 10, dtype=np.float32))
    assert out["rms"] == pytest.approx(0.0, abs=1e-6)
    assert max(out["bands"]) == pytest.approx(0.0, abs=1e-6)
    assert out["beat_detected"] is False


def test_tone_energy_lands_in_a_band():
    a = AudioAnalyser(SR)
    for _ in range(4):
        out = a.analyse(_tone(440))
    bands = out["bands"]
    assert out["rms"] > 0.1
    assert any(b > 0.3 for b in bands)
    assert out["bands"][0] < out["bands"][1] + 0.5    # energy not only in DC band


def test_high_tone_differs_from_low_tone():
    low = AudioAnalyser(SR)
    high = AudioAnalyser(SR)
    for _ in range(4):
        lo = low.analyse(_tone(120))
        hi = high.analyse(_tone(6000))
    # the two spectra must be distinguishable (real analysis, not random)
    assert lo["bands"] != hi["bands"]


def test_bands_are_normalized():
    a = AudioAnalyser(SR)
    out = a.analyse(_tone(1000, amp=3.0))
    assert all(0.0 <= b <= 1.0 for b in out["bands"])
    assert out["beat"] >= 0.0


def test_beat_detected_on_burst():
    a = AudioAnalyser(SR)
    for _ in range(8):
        a.analyse(_tone(300, amp=0.02))
    detected = False
    for _ in range(3):
        out = a.analyse(_tone(300, amp=1.0))
        detected = detected or out["beat_detected"]
    assert detected


def test_deterministic():
    a = AudioAnalyser(SR)
    b = AudioAnalyser(SR)
    sample = _tone(500)
    assert a.analyse(sample) == b.analyse(sample)


def test_ring_buffer_bounds_and_order():
    rb = RingBuffer(max_seconds=0.01, sample_rate=1000)   # 10 samples max
    rb.push(np.arange(6, dtype=np.float32))
    rb.push(np.arange(6, 12, dtype=np.float32))
    # the oldest whole chunk is dropped once the bound is exceeded
    assert len(rb) == 6
    out = rb.pop_all()
    assert list(out) == [6, 7, 8, 9, 10, 11]
    assert len(rb) == 0
