"""Generuje test.wav: 6 s cichego wstępu (hi-haty), potem 'drop' z kickami i basem, 120 BPM."""
import numpy as np, wave, sys
sr = 48000; dur = 14
t = np.arange(dur * sr) / sr
x = 0.03 * np.sin(2 * np.pi * 220 * t) * (t < 6)  # cichy pad
rng = np.random.default_rng(0)
for b in np.arange(0, dur, 0.25):                  # hi-hat co 1/8
    i = int(b * sr); n = int(0.03 * sr)
    x[i:i+n] += 0.08 * rng.standard_normal(n) * np.exp(-np.arange(n) / (0.008 * sr))
for b in np.arange(6, dur, 0.5):                   # kick co ćwierćnutę po dropie
    i = int(b * sr); n = int(0.25 * sr); tt = np.arange(n) / sr
    x[i:i+n] += 0.8 * np.sin(2 * np.pi * (50 + 100 * np.exp(-tt * 30)) * tt) * np.exp(-tt * 12)
x += 0.25 * np.sin(2 * np.pi * 55 * t) * (t >= 6)  # bas
x = np.clip(x, -1, 1)
pcm = (np.stack([x, x], 1) * 32000).astype('<i2')
with wave.open(sys.argv[1], 'wb') as w:
    w.setnchannels(2); w.setsampwidth(2); w.setframerate(sr); w.writeframes(pcm.tobytes())
