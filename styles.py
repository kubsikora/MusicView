"""
Style wizualizacji.

Każdy styl dostaje co klatkę obiekt `c` z gotową analizą (patrz Visual.frame_ctx w musicview.py):
  c.bands      – pasma 0..1 (NBANDS) dla tego, co słychać TERAZ
  c.bass, c.rms, c.centroid
  c.hits       – siły uderzeń (dowolnych), które właśnie zabrzmiały (lista)
  c.kicks      – j.w., ale tylko stopa / bas
  c.upcoming   – [(za_ile_sekund, siła), ...] uderzenia z przyszłości (z bufora opóźnienia)
  c.upcoming_kicks – j.w. dla stopy
  c.freqs      – środkowe częstotliwości pasm (Hz)
  c.title      – tytuł utworu (Spotify, z tym samym opóźnieniem co dźwięk) albo nazwa pliku
  c.t_drop     – za ile sekund drop (albo None), c.build 0..1 – narastanie przed dropem
  c.drop_hit   – True w klatce, w której drop zabrzmiał
  c.ahead_s    – ile sekund przyszłości jest znane
  c.show_text  – czy wolno rysować napisy
  c.t, c.dt    – czas i krok klatki (s), c.big / c.font – czcionki

Nowy styl: podklasa Style z NAME i draw(), dopisana do listy STYLES na dole.
"""
import colorsys
import math
import random

import numpy as np

# czcionki po kolei: Windows, macOS, Linux
FONT = "segoeui,helveticaneue,helvetica,ubuntu,cantarell,dejavusans,arial"


def hsv(h, s, v):
    r, g, b = colorsys.hsv_to_rgb(h % 1.0, max(0, min(1, s)), max(0, min(1, v)))
    return int(r * 255), int(g * 255), int(b * 255)


class Style:
    NAME = "?"

    def __init__(self, pg):
        self.pg = pg

    def draw(self, scr, rect, c):
        raise NotImplementedError


class RingStyle(Style):
    """Kołowe spektrum, pierścienie nadlatujące z przyszłości, cząsteczki na beatach, ładowanie przed dropem."""
    NAME = "Pierścień"

    def __init__(self, pg):
        super().__init__(pg)
        self.disp = None
        self.bass_disp = 0.0
        self.hue = random.random()
        self.flash = 0.0
        self.parts = []          # [x, y, vx, vy, life, color]
        self.bg = None

    def burst(self, cx, cy, r, strength, hue, n=None):
        strength = float(strength)
        n = n or int(18 + min(strength, 6) * 10)
        for _ in range(n):
            a = random.random() * math.tau
            sp = random.uniform(2, 6) * (0.6 + min(strength, 6) * 0.25)
            self.parts.append([cx + math.cos(a) * r, cy + math.sin(a) * r, math.cos(a) * sp, math.sin(a) * sp,
                               1.0, hsv(hue + random.uniform(-0.08, 0.08), 0.8, 1)])
        del self.parts[:-900]

    def draw(self, scr, rect, c):
        pg = self.pg
        x0, y0, W, H = rect
        nb = len(c.bands)
        self.disp = c.bands.copy() if self.disp is None else np.maximum(c.bands, self.disp * 0.86)
        self.bass_disp = max(c.bass, self.bass_disp * 0.9)
        self.hue += 0.0015 + 0.004 * c.centroid
        build = c.build

        # tło: ciemne, rozjaśnia się przy uderzeniach i przed dropem; lekkie smugi
        if self.bg is None or self.bg.get_size() != (W, H):
            self.bg = pg.Surface((W, H))
        self.bg.fill(hsv(self.hue, 0.7, 0.03 + 0.22 * self.flash + 0.08 * build))
        self.bg.set_alpha(150)
        scr.blit(self.bg, (x0, y0))
        self.flash *= 0.82

        shake = build ** 2 * 10
        cx = x0 + W / 2 + random.uniform(-shake, shake)
        cy = y0 + H / 2 + random.uniform(-shake, shake)
        R = min(W, H) * 0.5
        r0 = R * (0.28 + 0.16 * self.bass_disp)

        for s in c.hits:
            self.burst(cx, cy, r0, s, self.hue)
            self.flash = max(self.flash, min(0.2 + s * 0.06, 0.6))
        if c.drop_hit:
            self.burst(cx, cy, r0, 8, self.hue + 0.5, n=260)
            self.flash = 1.0
            self.hue += 0.35

        # pierścienie nadlatujące z przyszłości: trafiają w okrąg dokładnie na beat
        approach = min(0.8, c.ahead_s)
        if approach > 0.05:
            for t, s in c.upcoming:
                if t > approach:
                    break
                k = t / approach                       # 1 → daleko, 0 → trafienie
                col = hsv(self.hue + 0.1 * k, 0.7, 1 - 0.7 * k)
                pg.draw.circle(scr, col, (cx, cy), r0 + k * R * 1.3, max(1, int((1 - k) * (2 + min(s, 6)))))

        # ładowanie przed dropem
        if build > 0:
            for i in range(3):
                rr = r0 + R * (0.15 + 0.12 * i) * (1 + 0.05 * math.sin(c.t * (8 + 14 * build) + i))
                pg.draw.circle(scr, hsv(self.hue + 0.5, 0.6, 0.3 + 0.7 * build), (cx, cy), rr, 1 + int(build * 4))
            if c.show_text and c.t_drop is not None:
                txt = c.big.render(f"DROP za {c.t_drop:.1f} s", True, hsv(self.hue + 0.5, 0.5, 0.6 + 0.4 * build))
                scr.blit(txt, (x0 + W / 2 - txt.get_width() / 2, y0 + H * 0.06))

        # kołowe spektrum
        n = nb * 2
        for i in range(n):
            b = i if i < nb else n - 1 - i
            a = i / n * math.tau - math.pi / 2
            ln = float(self.disp[b] ** 2.2) * R * 0.6
            ca, sa = math.cos(a), math.sin(a)
            col = hsv(self.hue + b / nb * 0.35, 0.75, 0.35 + 0.65 * float(self.disp[b]))
            pg.draw.line(scr, col, (cx + ca * r0, cy + sa * r0), (cx + ca * (r0 + ln), cy + sa * (r0 + ln)), 3)
        pg.draw.circle(scr, hsv(self.hue, 0.5, 0.4 + 0.6 * self.bass_disp), (cx, cy), r0 * 0.92, 2)

        # cząsteczki
        alive = []
        for p in self.parts:
            p[0] += p[2]
            p[1] += p[3]
            p[2] *= 0.96
            p[3] *= 0.96
            p[4] -= 0.018
            if p[4] > 0 and y0 <= p[1] < y0 + H:
                pg.draw.circle(scr, tuple(int(v * p[4]) for v in p[5]), (p[0], p[1]), 1 + 3 * p[4])
                alive.append(p)
        self.parts = alive



class LineStyle(Style):
    """Pozioma linia, która wygina się od dźwięku i rozwarstwia na kilka warstw przy głośniejszych momentach."""
    NAME = "Linia"
    LAYERS = 9

    def __init__(self, pg):
        super().__init__(pg)
        self.disp = None
        self.pulse = 0.0
        self.phase = 0.0
        self.hue = random.random()
        self.bg = None

    def draw(self, scr, rect, c):
        pg = self.pg
        x0, y0, W, H = rect
        nb = len(c.bands)
        self.disp = c.bands.copy() if self.disp is None else np.maximum(c.bands, self.disp * 0.88)
        for s in c.kicks:
            self.pulse = max(self.pulse, min(1.0, 0.45 + 0.08 * s))
        for s in c.hits:
            self.pulse = max(self.pulse, min(0.5, 0.15 + 0.05 * s))
        if c.drop_hit:
            self.pulse = 1.6
            self.hue += 0.3
        self.pulse *= 0.9
        # zbliżająca się stopa (z przyszłości) lekko napina linię tuż przed uderzeniem
        pre = math.exp(-c.upcoming_kicks[0][0] / 0.12) if c.upcoming_kicks else 0.0
        loud = min(1.0, c.rms * 4)
        self.phase += c.dt * (1.2 + 5 * loud)
        self.hue += 0.0008 + 0.002 * c.centroid

        if self.bg is None or self.bg.get_size() != (W, H):
            self.bg = pg.Surface((W, H))
            self.bg.fill((3, 3, 7))
        self.bg.set_alpha(110)          # krótkie smugi
        scr.blit(self.bg, (x0, y0))

        N = 260
        xs = np.linspace(0, 1, N)
        u = np.abs(xs * 2 - 1)                                   # 0 środek (bas) … 1 brzegi (góra)
        env = np.interp(u, np.linspace(0, 1, nb), self.disp) ** 1.6
        env = np.convolve(np.pad(env, 12, mode="edge"), np.hanning(25) / np.hanning(25).sum(), "valid")
        env_s = np.convolve(np.pad(env, 30, mode="edge"), np.ones(61) / 61, "valid")   # do rozwarstwienia
        taper = np.sin(np.pi * xs) ** 0.6                        # końce linii przyklejone do brzegów
        amp = H * 0.2
        spread = H * min(0.045, 0.003 + 0.025 * loud + 0.035 * self.pulse + 0.012 * pre + 0.015 * c.build)
        X = x0 + xs * W
        mid = (self.LAYERS - 1) / 2
        for i in sorted(range(self.LAYERS), key=lambda i: -abs(i - mid)):   # środkowa warstwa na wierzchu
            k = i - mid
            f = 2.5 + abs(k) * 0.6
            wave = np.sin(math.tau * f * xs + self.phase * (1 + 0.12 * k) + k * 0.9)
            y = y0 + H / 2 + (wave * env * amp * (1 - 0.06 * abs(k)) + k * spread * (0.3 + env_s * 1.5)) * taper
            y = np.clip(y, y0 + 2, y0 + H - 2)
            fall = abs(k) / mid
            col = hsv(self.hue + 0.05 * k, 0.15 + 0.6 * fall, 1 - 0.55 * fall)
            pts = np.column_stack([X, y]).tolist()
            if k == 0:
                pg.draw.lines(scr, col, False, pts, 3)
            else:
                pg.draw.aalines(scr, col, False, pts)


class BarsStyle(Style):
    """Słupki z diodami jak w amplitunerze hi-fi: zielone → żółte → czerwone, z opadającymi szczytami."""
    NAME = "Amplituner"
    NBARS = 32
    SEGS = 24

    def __init__(self, pg):
        super().__init__(pg)
        self.level = np.zeros(self.NBARS)
        self.peak = np.zeros(self.NBARS)
        self.hold = np.zeros(self.NBARS)
        n = self.SEGS
        cols = []
        for s in range(n):
            f = s / (n - 1)
            cols.append((60, 230, 90) if f < 0.6 else (250, 200, 40) if f < 0.85 else (255, 60, 50))
        self.on = cols
        self.off = [tuple(int(v * 0.13) for v in col) for col in cols]
        self.f_lbl = pg.font.SysFont(FONT, 13)

    def draw(self, scr, rect, c):
        pg = self.pg
        x0, y0, W, H = rect
        scr.fill((7, 7, 11), rect)
        nb = len(c.bands)
        v = c.bands.reshape(self.NBARS, nb // self.NBARS).mean(1)
        v = np.clip((v - 0.12) / 0.72, 0, 1)
        dt = min(c.dt, 0.05)
        self.level = np.where(v > self.level, v, np.maximum(self.level - 1.4 * dt, v))
        up = self.level >= self.peak
        self.peak = np.where(up, self.level, self.peak)
        self.hold = np.where(up, 0.6, self.hold - dt)
        self.peak = np.where(self.hold <= 0, np.maximum(self.peak - 0.45 * dt, self.level), self.peak)

        n = self.SEGS
        area_w, area_h = W * 0.86, H * 0.78
        left, bottom = x0 + (W - area_w) / 2, y0 + H * 0.88
        bw = area_w / self.NBARS
        sh = area_h / n
        for b in range(self.NBARS):
            bx = left + b * bw
            lit = int(round(self.level[b] * n))
            pk = min(n - 1, int(self.peak[b] * n))
            for s in range(n):
                col = self.on[s] if s < lit else self.off[s]
                if s == pk and self.peak[b] > 0.02:
                    col = tuple(min(255, int(x * 1.1) + 40) for x in self.on[s])
                pg.draw.rect(scr, col, (bx + bw * 0.12, bottom - (s + 1) * sh + 1.5, bw * 0.76, sh - 3),
                             border_radius=2)
        if c.show_text:
            centers = c.freqs.reshape(self.NBARS, nb // self.NBARS).mean(1)
            for hz in (60, 250, 1000, 4000, 12000):
                b = int(np.argmin(np.abs(centers - hz)))
                t = self.f_lbl.render(f"{hz // 1000}k" if hz >= 1000 else str(hz), True, (110, 110, 125))
                scr.blit(t, (left + (b + 0.5) * bw - t.get_width() / 2, bottom + 6))


class StrobeStyle(Style):
    """Czarny ekran, który błyska na biało dokładnie na beat (domyślnie na stopę)."""
    NAME = "Stroboskop"

    def __init__(self, pg):
        super().__init__(pg)
        self.level = 0.0
        self.hold = 0.0
        self.last_kick = -1e9

    def draw(self, scr, rect, c):
        if c.kicks:
            self.last_kick = c.t
        # błyskamy na stopę; gdy w muzyce nie ma basu, na dowolne uderzenia
        triggers = c.kicks if c.t - self.last_kick < 2.5 else c.hits
        if triggers:
            self.level, self.hold = 1.0, 0.04
        if c.drop_hit:
            self.level, self.hold = 1.0, 0.3
        g = int(255 * self.level)
        scr.fill((g, g, g), rect)
        dt = min(c.dt, 0.05)
        if self.hold > 0:
            self.hold -= dt
        else:
            self.level *= math.exp(-dt / 0.05)


def hsv_np(h, s, v):
    """Wektorowe HSV → RGB (0..1); h, s, v to tablice tego samego kształtu."""
    h = (h % 1.0) * 6
    i = np.floor(h).astype(int) % 6
    f = h - np.floor(h)
    p, q, t = v * (1 - s), v * (1 - s * f), v * (1 - s * (1 - f))
    r = np.choose(i, [v, q, p, p, t, v])
    g = np.choose(i, [t, v, v, q, p, p])
    b = np.choose(i, [p, p, t, v, v, q])
    return np.stack([r, g, b], -1)


def next_kick_in(c):
    return c.upcoming_kicks[0][0] if c.upcoming_kicks else 9.0


class GalaxyStyle(Style):
    """Kilka tysięcy gwiazd w spiralnej galaktyce. Bas ją rozpycha, wysokie tony rozjaśniają zewnętrzne ramiona,
    stopa daje puls, a tuż przed uderzeniem galaktyka lekko się „wciąga” (wgląd w przyszłość)."""
    NAME = "Galaktyka"
    N = 9000

    def __init__(self, pg):
        super().__init__(pg)
        rng = np.random.default_rng()
        N = self.N
        self.r = rng.random(N) ** 0.7
        arm = rng.integers(0, 3, N)
        self.theta = arm * math.tau / 3 + self.r * 5.5 + rng.normal(0, 0.1 + 0.12 * (1 - self.r), N)
        self.z = rng.normal(0, 0.035, N) * (1 - self.r * 0.6)
        self.omega = 1 / np.sqrt(0.12 + self.r)            # wewnątrz kręci się szybciej
        self.band_idx = None
        hue = self.r * 0.3 + rng.normal(0, 0.04, N)
        sat = np.clip(0.15 + self.r * 0.8, 0, 1)
        self.base = hsv_np(hue, sat, np.ones(N))
        self.twinkle = rng.random(N)
        self.rot = 0.0
        self.disp = None
        self.bass_disp = 0.0
        self.pulse = 0.0
        self.boom = 0.0
        self.hue = random.random()
        self.img = None
        self.tone = (255 * (1 - np.exp(-np.arange(1024) / 90))).astype(np.uint8)   # miękkie nasycenie

    def draw(self, scr, rect, c):
        pg = self.pg
        x0, y0, W, H = rect
        dt = min(c.dt, 0.05)
        nb = len(c.bands)
        self.disp = c.bands.copy() if self.disp is None else np.maximum(c.bands, self.disp * 0.88)
        self.bass_disp = max(c.bass, self.bass_disp * 0.9)
        if c.kicks:
            self.pulse = 1.0
        if c.drop_hit:
            self.boom = 1.0
            self.hue += 0.4
        self.pulse *= math.exp(-dt / 0.18)
        self.boom *= math.exp(-dt / 0.9)
        pre = math.exp(-next_kick_in(c) / 0.15)
        loud = min(1.0, c.rms * 4)
        self.rot += dt * (0.12 + 0.7 * loud + 0.8 * self.boom)
        self.hue += dt * 0.01

        Wb, Hb = max(2, W // 2), max(2, H // 2)
        if self.img is None or self.img.shape[:2] != (Wb, Hb):
            self.img = np.zeros((Wb, Hb, 3), np.float32)
        self.img *= 0.72 ** (dt * 60)                       # smugi

        r = self.r
        if self.band_idx is None or len(self.band_idx) != self.N:
            self.band_idx = np.clip((r * (nb - 1)).astype(int), 0, nb - 1)   # środek = bas, brzeg = góra
        rr = r * (1 + 0.22 * self.bass_disp + 0.3 * self.pulse * np.sqrt(r) - 0.07 * pre + 1.5 * self.boom * r)
        th = self.theta + self.rot * self.omega
        R = min(Wb, Hb) * 0.62
        tilt = 0.5 + 0.08 * math.sin(c.t * 0.13)
        spin = 0.25 * math.sin(c.t * 0.05)
        x, y = np.cos(th) * rr, np.sin(th) * rr * tilt + self.z
        xs = Wb / 2 + (x * math.cos(spin) - y * math.sin(spin)) * R * 1.25
        ys = Hb / 2 + (x * math.sin(spin) + y * math.cos(spin)) * R

        band = self.disp[self.band_idx]
        bright = (0.18 + 1.6 * band ** 1.6 + 0.9 * self.pulse * (1 - r) + 1.5 * self.boom) \
            * (0.75 + 0.25 * np.sin(c.t * 3 + self.twinkle * 40))
        tint = np.array(hsv(self.hue, 0.6, 1), np.float32) / 255
        col = (self.base * 0.65 + tint * 0.35) * (bright * 110)[:, None]

        ix, iy = xs.astype(int), ys.astype(int)
        ok = (ix >= 0) & (ix < Wb) & (iy >= 0) & (iy < Hb)
        flat = (ix[ok] * Hb + iy[ok]) * 3
        idx = np.concatenate([flat, flat + 1, flat + 2])
        w = np.concatenate([col[ok, 0], col[ok, 1], col[ok, 2]])
        np.add.at(self.img.reshape(-1), idx, w.astype(np.float32))

        surf = pg.surfarray.make_surface(self.tone[np.minimum(self.img, 1023).astype(np.uint16)])
        big = pg.transform.scale(surf, (W, H))
        scr.fill((2, 2, 6), rect)
        scr.blit(big, (x0, y0))
        glow = pg.transform.smoothscale(pg.transform.smoothscale(surf, (max(1, W // 24), max(1, H // 24))), (W, H))
        scr.blit(glow, (x0, y0), special_flags=pg.BLEND_RGB_ADD)


class LavaStyle(Style):
    """Miękkie, zlewające się plamy jak w lampie lava. Muzyka przyspiesza ruch i nadmuchuje plamy,
    przed dropem plamy zbierają się w środku, a na dropie rozpryskują."""
    NAME = "Ciecz"
    NBLOBS = 8
    GW = 150   # rozdzielczość siatki (potem wygładzone skalowanie)

    def __init__(self, pg):
        super().__init__(pg)
        rng = np.random.default_rng()
        n = self.NBLOBS
        self.f = rng.uniform(0.25, 0.7, (n, 2)) * rng.choice([-1, 1], (n, 2))
        self.p = rng.uniform(0, math.tau, (n, 2))
        self.base_r = rng.uniform(0.09, 0.16, n)
        self.hue_off = np.linspace(-0.18, 0.18, n)
        self.tm = 0.0
        self.pulse = 0.0
        self.bass_disp = 0.0
        self.splash = 0.0
        self.hue = random.random()
        self.grid = None

    def draw(self, scr, rect, c):
        pg = self.pg
        x0, y0, W, H = rect
        dt = min(c.dt, 0.05)
        gw = self.GW
        gh = max(2, int(gw * H / max(W, 1)))
        aspect = W / max(H, 1)
        if self.grid is None or self.grid[0].shape != (gw, gh):
            X, Y = np.meshgrid(np.linspace(0, aspect, gw), np.linspace(0, 1, gh), indexing="ij")
            self.grid = (X.astype(np.float32), Y.astype(np.float32))
        X, Y = self.grid

        loud = min(1.0, c.rms * 4)
        self.bass_disp = max(c.bass, self.bass_disp * 0.93)
        if c.kicks:
            self.pulse = 1.0
        if c.drop_hit:
            self.splash = 1.0
            self.hue += 0.35
        self.pulse *= math.exp(-dt / 0.2)
        self.splash *= math.exp(-dt / 1.2)
        self.tm += dt * (0.15 + 1.1 * loud + 0.8 * self.pulse + 2.0 * self.splash)
        self.hue += dt * (0.004 + 0.02 * c.centroid)

        n = self.NBLOBS
        cx = aspect / 2 + 0.42 * aspect * np.sin(self.tm * self.f[:, 0] + self.p[:, 0]) * 0.8
        cy = 0.5 + 0.38 * np.sin(self.tm * self.f[:, 1] + self.p[:, 1])
        gather = c.build * 0.75                                   # przed dropem plamy ściągają do środka
        cx = cx + (aspect / 2 - cx) * gather
        cy = cy + (0.5 - cy) * gather
        cx = aspect / 2 + (cx - aspect / 2) * (1 + 0.8 * self.splash)
        cy = 0.5 + (cy - 0.5) * (1 + 0.8 * self.splash)
        rad = self.base_r * (1 + 0.45 * self.bass_disp + 0.25 * self.pulse - 0.3 * self.splash)

        d2 = (X[None] - cx[:, None, None]) ** 2 + (Y[None] - cy[:, None, None]) ** 2
        contrib = (rad[:, None, None] ** 2) / (d2 + 1e-4)
        F = contrib.sum(0)
        cols = hsv_np(self.hue + self.hue_off, np.full(n, 0.75), np.full(n, 1.0)).astype(np.float32)
        C = np.einsum("nxy,nc->xyc", contrib, cols) / F[..., None]

        def smooth(a, b, x):
            t = np.clip((x - a) / (b - a), 0, 1)
            return t * t * (3 - 2 * t)
        inside = smooth(0.9, 1.1, F)[..., None]
        glow = np.clip(F * 0.45, 0, 1)[..., None]
        rim = np.exp(-((F - 1.3) / 0.25) ** 2)[..., None]
        bg = np.array(hsv(self.hue + 0.5, 0.7, 0.07 + 0.05 * self.pulse), np.float32) / 255
        bg_grad = bg * (0.6 + 0.6 * (1 - Y[..., None]))
        img = bg_grad * (1 - inside) + C * glow * 0.35 * (1 - inside) + C * inside * (0.55 + 0.45 * np.clip(F / 3, 0, 1)[..., None])
        img = img + rim * 0.08 * inside
        surf = pg.surfarray.make_surface((np.clip(img, 0, 1) * 255).astype(np.uint8))
        scr.blit(pg.transform.smoothscale(surf, (W, H)), (x0, y0))


class TypeStyle(Style):
    """Kinetyczna typografia: tytuł utworu słowo po słowie, każde uderzenie stopy pokazuje następne słowo
    z „uderzeniem” skali, przed beatem litery się lekko kurczą (wgląd w przyszłość), na dropie rozpadają się."""
    NAME = "Napis"

    def __init__(self, pg):
        super().__init__(pg)
        self.font = pg.font.SysFont("impact,arialblack,segoeuiblack,helveticaneue,dejavusans", 220)
        self.title = None
        self.words = ["MUSIC", "VIEW"]
        self.wi = 0
        self.cache = {}
        self.punch = 0.0
        self.flash = 0.0
        self.bass_disp = 0.0
        self.last_kick = -1e9
        self.last_adv = -1e9
        self.explode_t = -1e9
        self.vel = None
        self.hue = random.random()

    def set_title(self, title):
        self.title = title
        words = [w for w in title.upper().split() if w.strip("-–—|·•:")]
        self.words = words or ["MUSIC", "VIEW"]
        self.wi = 0

    def letters(self, word):
        if word not in self.cache:
            if len(self.cache) > 64:
                self.cache.clear()
            self.cache[word] = [self.font.render(ch, True, (255, 255, 255), (0, 0, 0)).convert() for ch in word]
        return self.cache[word]

    def draw(self, scr, rect, c):
        pg = self.pg
        x0, y0, W, H = rect
        dt = min(c.dt, 0.05)
        if c.title != self.title:
            self.set_title(c.title)
        if c.kicks:
            self.last_kick = c.t
        triggers = c.kicks if c.t - self.last_kick < 2.5 else c.hits
        min_gap = 0.18 if c.kicks else 0.4
        if triggers and c.t - self.last_adv > min_gap:
            self.wi = (self.wi + 1) % len(self.words)
            self.punch = 1.0
            self.flash = 0.5
            self.last_adv = c.t
            self.hue += 0.06
        word = self.words[self.wi]
        surfs = self.letters(word)
        if c.drop_hit:
            self.explode_t = c.t
            rng = np.random.default_rng()
            self.vel = rng.normal(0, 1, (64, 3))
            self.flash = 1.0
            self.hue += 0.3
        self.punch *= math.exp(-dt / 0.13)
        self.flash *= math.exp(-dt / 0.1)
        self.bass_disp = max(c.bass, self.bass_disp * 0.9)
        pre = math.exp(-next_kick_in(c) / 0.09)                 # „nabranie powietrza” przed uderzeniem
        highs = float(c.bands[-16:].mean())

        bg = hsv(self.hue + 0.5, 0.6, 0.04 + 0.25 * self.flash)
        scr.fill(bg, rect)

        total_w = sum(s.get_width() for s in surfs) or 1
        lh = surfs[0].get_height() if surfs else 1
        fit = min(W * 0.86 / total_w, H * 0.62 / lh)
        s = fit * (1 + 0.2 * self.punch - 0.07 * pre)
        sx = s * (1 + 0.06 * self.bass_disp - 0.05 * self.punch)
        sy = s * (1 - 0.04 * self.bass_disp + 0.12 * self.punch)

        te = c.t - self.explode_t
        k = math.sin(math.pi * min(1.0, te / 1.4)) ** 0.7 if te < 1.4 else 0.0
        aberr = 2 + 16 * self.punch + 30 * k
        cols = [(hsv(self.hue, 0.9, 0.8), -aberr), (hsv(self.hue + 0.5, 0.9, 0.8), aberr), ((200, 200, 200), 0)]

        x = x0 + W / 2 - total_w * sx / 2
        cy = y0 + H / 2
        for i, ls in enumerate(surfs):
            w, h = ls.get_width() * sx, ls.get_height() * sy
            ox = random.uniform(-1, 1) * highs * 6
            oy = random.uniform(-1, 1) * highs * 6
            angle = 0.0
            if k > 0 and self.vel is not None:
                v = self.vel[i % len(self.vel)]
                ox += v[0] * k * W * 0.25
                oy += v[1] * k * H * 0.3
                angle = v[2] * k * 70
            g = pg.transform.smoothscale(ls, (max(1, int(w)), max(1, int(h))))
            if angle:
                g = pg.transform.rotate(g, angle)
            px = x + w / 2 + ox - g.get_width() / 2
            py = cy + oy - g.get_height() / 2
            for col, dx in cols:          # litery są białe na czarnym, więc dodawanie = świecący tekst
                tinted = g.copy()
                tinted.fill(col, special_flags=pg.BLEND_RGB_MULT)
                scr.blit(tinted, (px + dx, py), special_flags=pg.BLEND_RGB_ADD)
            x += w


STYLES = [RingStyle, LineStyle, BarsStyle, StrobeStyle, GalaxyStyle, LavaStyle, TypeStyle]
