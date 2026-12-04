import sys, wave, numpy as np
sys.path.insert(0, '.')
from musicview import Ring, Analyzer, HOP
w = wave.open('test/test.wav'); sr = w.getframerate()
a = np.frombuffer(w.readframes(w.getnframes()), '<i2').reshape(-1, 2).astype(np.float32) / 32768
ring = Ring(40, sr); ana = Analyzer(sr, ring)
for i in range(0, len(a), 512):
    ring.write(a[i:i+512]); ana.update()
hs = np.arange(ana.done)
on = hs[ana.get(ana.onset, hs) > 0]
print('onsets (s):', np.round((on + 1) * HOP / sr - 1024 / sr, 2).tolist())
for t_now in (3.0, 4.5, 5.5):
    h = int(t_now * ana.hps)
    print(f'now={t_now}s ahead=2s -> drop:', ana.find_drop(h, int(2 * ana.hps)) and round(ana.find_drop(h, int(2*ana.hps))[0] / ana.hps, 2))
k = hs[ana.get(ana.kick, hs) > 0]
print('kicks (s):', np.round((k + 1) * HOP / sr - 1024 / sr, 2).tolist())
