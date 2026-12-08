#!/usr/bin/env python3
"""
Music View — proof of concept.

Opóźnia dźwięk wychodzący z komputera o kilka sekund, a w czasie tego opóźnienia
analizuje audio, które dopiero zabrzmi. Wizualizacja "wie" więc z wyprzedzeniem,
kiedy przyjdzie uderzenie albo drop, i może się na nie przygotować
(pierścienie lecące do środka trafiają dokładnie w beat, ekran "ładuje się" przed dropem).

Tryby:
  cable    – dźwięk systemowy -> wirtualny kabel (VB-CABLE) -> [bufor + analiza] -> głośniki
  file     – odtwarza plik audio przez ten sam tor (test bez wirtualnego kabla)
  loopback – tylko podsłuch głośników, BEZ opóźnienia (brak wglądu w przyszłość)

Menu: najedź myszką na lewą krawędź okna.
Klawisze: 1–7 styl, H napisy, T pasek przyszłości, F pełny ekran, ↑/↓ opóźnienie, ESC wyjście.
"""
import argparse
import copy
import json
import os
import sys
import time
import webbrowser
from types import SimpleNamespace

import numpy as np

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
from styles import FONT, STYLES  # noqa: E402
from nowplaying import NowPlaying  # noqa: E402
from audio_backend import (  # noqa: E402
    PLATFORM, USE_SD, SetupError, list_devices, list_outputs, make_backend, open_target, output_key, plan,
                           windows_mic_blocked)

HOP = 1024          # krok analizy (~21 ms przy 48 kHz)
WIN = 2048          # okno FFT
NBANDS = 64         # pasma częstotliwości (log)
RING_SECONDS = 40   # pojemność bufora


# ───────────────────────────── pliki ─────────────────────────────

def load_file(path, sr):
    import pygame
    pygame.mixer.init(frequency=sr, size=-16, channels=2)
    snd = pygame.mixer.Sound(path)
    a = pygame.sndarray.array(snd).astype(np.float32) / 32768.0
    pygame.mixer.quit()
    if a.ndim == 1:
        a = np.stack([a, a], 1)
    return np.ascontiguousarray(a[:, :2])


# ───────────────────────────── bufor ─────────────────────────────

class Ring:
    """Bufor kołowy stereo; pozycje są absolutne (liczba ramek od startu)."""

    def __init__(self, seconds, sr):
        self.n = int(seconds * sr)
        self.buf = np.zeros((self.n, 2), np.float32)
        self.write_pos = 0

    def write(self, x):
        n, i = len(x), self.write_pos % self.n
        if i + n <= self.n:
            self.buf[i:i + n] = x
        else:
            k = self.n - i
            self.buf[i:] = x[:k]
            self.buf[:n - k] = x[k:]
        self.write_pos += n

    def read(self, pos, n):
        i = pos % self.n
        if i + n <= self.n:
            return self.buf[i:i + n].copy()
        k = self.n - i
        return np.concatenate([self.buf[i:], self.buf[:n - k]])


# ───────────────────────────── silnik audio ─────────────────────────────

class OutputError(OSError):
    """Nie udało się otworzyć wyjścia (głośników)."""


class Engine:
    def __init__(self, args):
        self.be = make_backend()
        try:
            self._setup(args)
        except BaseException:
            self.be.close()
            raise

    def _setup(self, args):
        self.mode = args.mode
        if self.mode == "auto":
            self.mode = "file" if args.file else "cable"
        p = plan(self.be, self.mode, args.cable, args.out, getattr(args, "out_fallback", False))
        self.in_dev, self.out_dev, self.sr = p["in_dev"], p["out_dev"], p["sr"]
        self.default_is_cable, self.out_missing = p["default_is_cable"], p["out_missing"]
        self.in_fallback = p.get("in_fallback")
        self.gain = args.gain
        self.file_data, self.file_pos = None, 0
        self.delay = 0.0 if self.mode == "loopback" else args.delay
        if self.mode == "file":
            if not args.file:
                sys.exit("Tryb file wymaga --file ŚCIEŻKA")
            self.file_data = load_file(args.file, self.sr)

        self.ring = Ring(RING_SECONDS, self.sr)
        self.read_pos = 0
        self.started = False
        self.cb_pos, self.cb_time = 0, time.perf_counter()
        self.out_latency = 0
        self.underruns = self.resyncs = 0
        self.in_ch = 2
        self.streams = []
        self.t_started = self.out_cb_time = None

    @property
    def delay_frames(self):
        return int(self.delay * self.sr)

    def describe(self):
        src = {"cable": self.in_dev and self.in_dev["name"], "loopback": self.in_dev and self.in_dev["name"],
               "file": "plik"}[self.mode]
        dst = self.out_dev["name"] if self.out_dev else "(brak – dźwięk gra normalnie)"
        return f"tryb: {self.mode} | źródło: {src} | wyjście: {dst} | {self.sr} Hz"

    def start(self):
        if self.in_dev is not None:
            try:
                self._open_input()
            except OSError:
                if not self.in_fallback:
                    raise
                self.in_dev = self.in_fallback          # ten sam dźwięk, łapany z drugiej strony kabla
                self._open_input()
        if self.out_dev is not None:
            try:
                s = self.be.open_output(self.out_dev, self.sr, self._out_cb)
            except OSError as e:
                raise OutputError(str(e)) from e
            self.out_latency = int(s.latency * self.sr)
            self.streams.append(s)
        self.t_started = time.perf_counter()

    def output_stalled(self, limit=1.5):
        """True, gdy głośniki przestały pobierać dźwięk (np. odłączone słuchawki, wyłączony telewizor)."""
        if self.out_dev is None or self.t_started is None:
            return False
        return time.perf_counter() - (self.out_cb_time or self.t_started) > limit

    def _open_input(self):
        ch = max(1, self.in_dev["maxInputChannels"])
        self.in_ch = min(2, ch) if USE_SD else ch      # WASAPI chce pełną liczbę kanałów urządzenia
        self.streams.append(self.be.open_input(self.in_dev, self.in_ch, self.sr, self._in_cb))

    def stop(self):
        for s in self.streams:
            try:
                s.stop()
            except Exception:
                pass
        self.be.close()

    # --- callbacki (wątek audio) ---
    def _in_cb(self, x):
        x = x[:, :2] if x.shape[1] >= 2 else np.repeat(x, 2, axis=1)
        self.ring.write(x)
        if self.out_dev is None:  # loopback: "teraz" = to, co właśnie złapaliśmy
            self.cb_pos, self.cb_time = self.ring.write_pos, time.perf_counter()

    def _feed_file(self, target):
        while self.ring.write_pos < target:
            n = min(target - self.ring.write_pos, len(self.file_data) - self.file_pos)
            self.ring.write(self.file_data[self.file_pos:self.file_pos + n])
            self.file_pos = (self.file_pos + n) % len(self.file_data)  # zapętlenie

    def _out_cb(self, frame_count):
        self.out_cb_time = time.perf_counter()
        d = self.delay_frames
        silence = np.zeros((frame_count, 2), np.float32)
        if self.file_data is not None:
            self._feed_file(self.read_pos + d + frame_count)
        avail = self.ring.write_pos - self.read_pos
        if not self.started:
            if avail < d + frame_count:
                return silence
            self.started = True
            self.read_pos = self.ring.write_pos - d
            avail = d
        err = avail - d
        # dryf zegarów kabla i głośników: lekko przyspieszamy/zwalniamy, przy dużym błędzie skok
        if err < -0.25 * self.sr:
            # wejście przestało dawać dane (np. loopback w ciszy, pauza): czekamy na nowy dźwięk
            # i pełny bufor opóźnienia, zamiast cofać się i powtarzać stare fragmenty
            self.started = False
            self.read_pos = self.ring.write_pos
            self.resyncs += 1
            return silence
        if err > 0.25 * self.sr:
            self.read_pos = self.ring.write_pos - d
            self.resyncs += 1
            k = 0
        elif err > 0.03 * self.sr:
            k = 2
        elif err < -0.03 * self.sr:
            k = -2
        else:
            k = 0
        n = frame_count + k
        if self.ring.write_pos - self.read_pos < n:
            self.underruns += 1
            return silence
        self.cb_pos, self.cb_time = self.read_pos, time.perf_counter()
        x = self.ring.read(self.read_pos, n)
        self.read_pos += n
        if k:
            t_src, t_dst = np.arange(n), np.linspace(0, n - 1, frame_count)
            x = np.stack([np.interp(t_dst, t_src, x[:, c]) for c in range(2)], 1)
        return (x * self.gain).astype(np.float32)

    def signal_level(self, seconds=0.25):
        """Głośność (RMS) ostatnich `seconds` sekund, które wpadły do bufora."""
        n, wp = int(seconds * self.sr), self.ring.write_pos
        if wp < n:
            return 0.0
        x = self.ring.read(wp - n, n)
        return float(np.sqrt((x ** 2).mean()))

    def playhead(self):
        """Pozycja (w ramkach) próbki, która właśnie wychodzi z głośników."""
        if self.out_dev is not None and not self.started:
            return 0.0
        el = min(time.perf_counter() - self.cb_time, 0.1)
        return max(0.0, self.cb_pos + el * self.sr - self.out_latency)


# ───────────────────────────── analiza ─────────────────────────────

class Analyzer:
    """Liczy cechy dla każdego kroku HOP: pasma, głośność, bas, spectral flux, onsety.
    Onsety wykrywamy NIEprzyczynowo (patrzymy też w przyszłość) — to jest zysk z opóźnienia."""
    ONSET_W, ONSET_L = 16, 4

    def __init__(self, sr, ring):
        self.sr, self.ring = sr, ring
        self.hps = sr / HOP
        self.cap = ring.n // HOP
        self.win = np.hanning(WIN).astype(np.float32)
        freqs = np.fft.rfftfreq(WIN, 1 / sr)
        edges = np.geomspace(35, min(16000, sr / 2 * 0.95), NBANDS + 1)
        M = np.zeros((NBANDS, len(freqs)), np.float32)
        for b in range(NBANDS):
            idx = np.where((freqs >= edges[b]) & (freqs < edges[b + 1]))[0]
            if len(idx) == 0:
                idx = [int(np.argmin(np.abs(freqs - (edges[b] + edges[b + 1]) / 2)))]
            M[b, idx] = 1 / len(idx)
        self.M = M
        self.bass_mask = edges[1:] <= 160
        self.freqs = np.sqrt(edges[:-1] * edges[1:])   # środki pasm (Hz)
        self.bands = np.zeros((self.cap, NBANDS), np.float32)
        self.rms = np.zeros(self.cap, np.float32)
        self.bass = np.zeros(self.cap, np.float32)
        self.flux = np.zeros(self.cap, np.float32)
        self.onset = np.zeros(self.cap, np.float32)
        self.kflux = np.zeros(self.cap, np.float32)   # flux tylko w basie (< 160 Hz)
        self.kick = np.zeros(self.cap, np.float32)    # uderzenia stopy / basu
        self.done = WIN // HOP - 1      # następny hop do policzenia
        self.onset_done = self.done

    def hop_of(self, frame):
        return int(round((frame + WIN / 2) / HOP - 1))

    def valid(self, hs):
        return (hs >= 0) & (hs < self.done) & (hs > self.done - self.cap + 2)

    def get(self, arr, hs):
        hs = np.asarray(hs)
        return np.where(self.valid(hs).reshape(hs.shape + (1,) * (arr.ndim - 1)), arr[hs % self.cap], 0)

    def update(self):
        last = self.ring.write_pos // HOP - 1
        if last - self.done > self.cap // 2:
            self.done = last - 64
            self.onset_done = self.done
        hs = range(self.done, last + 1)
        if len(hs) == 0:
            return
        fr = np.stack([self.ring.read((h + 1) * HOP - WIN, WIN).mean(1) for h in hs])
        X = np.abs(np.fft.rfft(fr * self.win, axis=1)) / (WIN / 4)
        db = 20 * np.log10(X @ self.M.T + 1e-7)
        v = np.clip((db + 72) / 66, 0, 1).astype(np.float32)
        rms = np.sqrt((fr ** 2).mean(1))
        for i, h in enumerate(hs):
            j = h % self.cap
            diff = np.maximum(v[i] - self.bands[(h - 1) % self.cap], 0)
            self.flux[j] = diff.sum()
            self.kflux[j] = diff[self.bass_mask].sum()
            self.kick[j] = 0
            self.bands[j] = v[i]
            self.rms[j] = rms[i]
            self.bass[j] = v[i][self.bass_mask].mean()
            self.onset[j] = 0
        self.done = last + 1
        self._pick_onsets()

    def _pick_onsets(self):
        W, L = self.ONSET_W, self.ONSET_L
        last = self.done - W - 1
        for h in range(max(self.onset_done, W), last + 1):
            idx = np.arange(h - W, h + W + 1) % self.cap
            for flux, out, k, floor, norm in ((self.flux, self.onset, 1.5, 0.8, 0.5),
                                              (self.kflux, self.kick, 2.0, 0.8, 0.3)):
                seg = flux[idx]
                f, mean = seg[W], seg.mean()
                if f >= seg[W - L:W + L + 1].max() and f > mean * k + floor:
                    # stopa musi też być GŁOŚNA w basie, nie tylko "skoczyć" z ciszy
                    if out is self.kick and (self.bass[np.arange(h, h + 3) % self.cap].max() < 0.45
                                             or self.kick[np.arange(h - 9, h) % self.cap].any()):
                        continue   # + min. ~0,2 s odstępu między stopami
                    out[h % self.cap] = f / (mean + norm)
        self.onset_done = max(self.onset_done, last + 1)

    def find_drop(self, h_now, ahead_h):
        """Szuka w przyszłości momentu, gdy głośność skacze mocno w górę (drop / wejście)."""
        if ahead_h < 10:
            return None
        hps = self.hps
        past_h = int(2.5 * hps)
        sm_len = max(3, int(0.3 * hps))
        hs = np.arange(h_now - past_h, h_now + ahead_h)
        r = self.get(self.rms, hs)
        sm = np.convolve(r, np.ones(sm_len) / sm_len, "same")
        ref = max(sm[:past_h].mean(), sm[past_h], 0.01)
        fut = sm[past_h + sm_len // 2:]
        idx = np.where((fut > ref * 2.0) & (fut > 0.06))[0]
        if not len(idx):
            return None
        h_drop = h_now + sm_len // 2 + idx[0]
        # doprecyzuj: największy skok surowej głośności w okolicy
        lo = max(h_drop - sm_len, h_now + 1)
        seg = self.get(self.rms, np.arange(lo, h_drop + sm_len))
        h_drop = lo + int(np.argmax(np.diff(seg, prepend=seg[0])))
        return h_drop, fut[idx[0]] / ref


# ───────────────────────────── wizualizacja ─────────────────────────────

def make_lut():
    stops = np.array([[0, 0, 0], [30, 5, 70], [150, 20, 130], [240, 70, 60], [255, 180, 40], [255, 255, 210]], float)
    x = np.linspace(0, 1, len(stops))
    t = np.linspace(0, 1, 256)
    return np.stack([np.interp(t, x, stops[:, c]) for c in range(3)], 1).astype(np.uint8)


SETTINGS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "settings.json")
DEFAULT_SETTINGS = {"style": STYLES[0].NAME, "show_text": True, "show_timeline": True, "delay": 2.0}


def load_settings():
    s = dict(DEFAULT_SETTINGS)
    try:
        with open(SETTINGS_PATH, encoding="utf-8") as f:
            s.update(json.load(f))
    except (OSError, ValueError):
        pass
    return s


def save_settings(s):
    try:
        with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
            json.dump(s, f, ensure_ascii=False, indent=2)
    except OSError:
        pass


class Menu:
    """Menu po lewej: wysuwa się, gdy myszka dotknie lewej krawędzi, chowa, gdy z niego zjedzie."""
    WIDTH = 270
    EDGE = 8           # strefa przy krawędzi, która otwiera menu
    LEAVE = 24         # ile px za menu można zjechać, zanim się schowa

    def __init__(self, vis):
        self.vis = vis
        pg = vis.pg
        self.f_title = pg.font.SysFont(FONT, 24, bold=True)
        self.f_head = pg.font.SysFont(FONT, 13, bold=True)
        self.f_item = pg.font.SysFont(FONT, 17)
        self.f_key = pg.font.SysFont(FONT, 13)
        self.want = False
        self.anim = 0.0     # 0 schowane … 1 wysunięte
        self.items = []     # (rect, akcja, argument)
        self.link_hover = False

    @property
    def visible(self):
        return self.anim > 0.02

    def update(self, mouse, focused):
        x = mouse[0]
        if self.vis.args.open_menu:
            self.want = True
        elif not focused:
            self.want = False
        elif not self.want and x <= self.EDGE:
            self.want = True
        elif self.want and x > self.WIDTH + self.LEAVE:
            self.want = False
        self.anim += ((1.0 if self.want else 0.0) - self.anim) * 0.25

    def click(self, pos):
        if self.anim < 0.6:
            return False
        for r, action, arg in self.items:
            if r.collidepoint(pos):
                self.vis.do(action, arg)
                return True
        return pos[0] < self.WIDTH

    def draw(self, scr, mouse, hint):
        pg, vis = self.vis.pg, self.vis
        H = scr.get_height()
        if not self.visible:
            if hint:   # mała zakładka sugerująca, że menu jest po lewej
                tab = pg.Surface((10, 64), pg.SRCALPHA)
                pg.draw.rect(tab, (255, 255, 255, 60), tab.get_rect(), border_top_right_radius=6,
                             border_bottom_right_radius=6)
                scr.blit(tab, (0, H / 2 - 32))
            return
        ox = int(-self.WIDTH * (1 - self.anim))
        panel = pg.Surface((self.WIDTH, H), pg.SRCALPHA)
        panel.fill((8, 8, 8, 240))
        pg.draw.line(panel, (255, 255, 255, 30), (self.WIDTH - 1, 0), (self.WIDTH - 1, H))
        scr.blit(panel, (ox, 0))

        self.items = []
        y = 22
        scr.blit(self.f_title.render("Music View", True, (255, 255, 255)), (ox + 22, y))
        y += 52

        def head(text):
            nonlocal y
            scr.blit(self.f_head.render(text, True, (140, 140, 140)), (ox + 22, y))
            y += 24

        def row(text, action, arg, mark=None, key=None, active=False):
            """mark: None | 'radio' | 'check'; active: zaznaczone."""
            nonlocal y
            r = pg.Rect(ox + 12, y, self.WIDTH - 24, 34)
            hover = r.collidepoint(mouse)
            if hover or (active and mark == "radio"):
                pg.draw.rect(scr, (48, 48, 48) if hover else (28, 28, 28), r, border_radius=8)
            tx = r.x + 12
            if mark == "radio":
                pg.draw.circle(scr, (255, 255, 255), (tx + 7, r.centery), 7, 2)
                if active:
                    pg.draw.circle(scr, (255, 255, 255), (tx + 7, r.centery), 3)
                tx += 24
            elif mark == "speaker":                  # mała ikona głośnika
                cx, cy = tx + 4, r.centery
                pg.draw.rect(scr, (255, 255, 255), (cx - 4, cy - 3, 4, 6))
                pg.draw.polygon(scr, (255, 255, 255), [(cx, cy - 3), (cx + 5, cy - 7), (cx + 5, cy + 7), (cx, cy + 3)])
                pg.draw.arc(scr, (255, 255, 255), (cx + 3, cy - 6, 8, 12), -1.0, 1.0, 2)
                tx += 24
            elif mark == "check":
                box = pg.Rect(tx, r.centery - 8, 16, 16)
                pg.draw.rect(scr, (255, 255, 255), box, 2, border_radius=3)
                if active:
                    pg.draw.lines(scr, (255, 255, 255), False,
                                  [(box.x + 3, box.centery), (box.x + 7, box.bottom - 4), (box.right - 3, box.y + 3)], 2)
                tx += 26
            lbl = self.f_item.render(text, True, (255, 255, 255))
            scr.blit(lbl, (tx, r.centery - lbl.get_height() / 2))
            if key:
                k = self.f_key.render(key, True, (110, 110, 110))
                scr.blit(k, (r.right - k.get_width() - 10, r.centery - k.get_height() / 2))
            self.items.append((r, action, arg))
            y += 38

        head("STYL")
        for i, cls in enumerate(STYLES):
            row(cls.NAME, "style", cls.NAME, mark="radio", key=str(i + 1), active=vis.style.NAME == cls.NAME)
        y += 12

        head("WYŚWIETLANIE")
        row("Napisy na ekranie", "toggle", "show_text", mark="check", key="H", active=vis.settings["show_text"])
        row("Pasek przyszłości", "toggle", "show_timeline", mark="check", key="T",
            active=vis.settings["show_timeline"])
        row("Pełny ekran", "fullscreen", None, mark="check", key="F", active=vis.fullscreen)
        y += 12

        head("DŹWIĘK")
        if vis.eng.out_dev is not None:
            change = self.f_key.render("zmień", True, (0, 0, 0))
            row(fit(self.f_item, vis.output_label(), self.WIDTH - 72 - change.get_width()), "pick_output", None,
                mark="speaker", key="zmień")
            r = pg.Rect(ox + 12, y, self.WIDTH - 24, 34)
            for bx, sign, action_arg in ((r.x, "−", -0.25), (r.right - 40, "+", 0.25)):
                b = pg.Rect(bx, r.y, 40, 34)
                pg.draw.rect(scr, (48, 48, 48) if b.collidepoint(mouse) else (28, 28, 28), b, border_radius=8)
                t = self.f_title.render(sign, True, (255, 255, 255))
                scr.blit(t, (b.centerx - t.get_width() / 2, b.centery - t.get_height() / 2))
                self.items.append((b, "delay", action_arg))
            t = self.f_item.render(f"opóźnienie {vis.eng.delay:.2f} s", True, (255, 255, 255))
            scr.blit(t, (r.centerx - t.get_width() / 2, r.centery - t.get_height() / 2))
            y += 42
        if not vis.args.file:
            row("Konfiguracja dźwięku", "setup", None)

        # stopka z linkiem
        made = self.f_key.render("Made by ", True, (140, 140, 140))
        link = self.f_key.render("sikorajakub.pl", True, (255, 255, 255))
        fy = H - 32
        scr.blit(made, (ox + 22, fy))
        lr = pg.Rect(ox + 22 + made.get_width(), fy, link.get_width(), link.get_height())
        scr.blit(link, lr)
        self.link_hover = lr.collidepoint(mouse)
        if self.link_hover:
            pg.draw.line(scr, (255, 255, 255), (lr.left, lr.bottom - 1), (lr.right, lr.bottom - 1))
        self.items.append((lr.inflate(6, 6), "link", "https://sikorajakub.pl"))


def fit(font, text, width):
    """Skraca tekst z wielokropkiem, żeby zmieścił się w `width` px."""
    if font.size(text)[0] <= width:
        return text
    while text and font.size(text + "…")[0] > width:
        text = text[:-1]
    return text.rstrip() + "…"


def wrap(font, text, width):
    """Dzieli tekst na linie mieszczące się w `width` px."""
    lines, cur = [], ""
    for word in text.split():
        t = f"{cur} {word}".strip()
        if font.size(t)[0] <= width or not cur:
            cur = t
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines


class Wizard:
    """Kreator konfiguracji: prowadzi krok po kroku przez instalację VB-CABLE i ustawienie Spotify."""

    def __init__(self, vis):
        self.vis = vis
        pg = vis.pg
        self.f_title = pg.font.SysFont(FONT, 30, bold=True)
        self.f_body = pg.font.SysFont(FONT, 18)
        self.f_small = pg.font.SysFont(FONT, 15)
        self.f_num = pg.font.SysFont(FONT, 16, bold=True)
        self.f_btn = pg.font.SysFont(FONT, 17, bold=True)
        self.page = None
        self.note = False
        self.items = []
        self.hover = False

    @property
    def active(self):
        return self.page is not None

    def open(self, page, note=False):
        self.page, self.note = page, note

    def close(self):
        self.page = None

    def click(self, pos):
        for r, action, arg in self.items:
            if r.collidepoint(pos):
                self.vis.do(action, arg)
                return

    def content(self):
        vis = self.vis
        eng, err = vis.eng, vis.setup_error
        skip = ("Pomiń, tylko podgląd", "skip", None, False)
        retry = ("Sprawdź ponownie", "retry", None, False)
        speakers = ("Zmień głośniki", "pick_output", None, False)
        hello = "Cześć! Zanim zaczniemy…"
        why = "Music View opóźnia muzykę o kilka sekund, żeby zobaczyć ją, zanim ją usłyszysz. "

        if self.page == "install":
            if PLATFORM == "windows":
                return dict(
                    title=hello,
                    intro=[why + "Do tego potrzebny jest darmowy wirtualny kabel audio VB-CABLE, a na tym komputerze "
                                 "go jeszcze nie ma. Instalacja zajmie około 3 minut."],
                    steps=["Kliknij „Pobierz VB-CABLE”. Otworzy się strona producenta. Kliknij tam przycisk "
                           "„Download” i pobierz paczkę ZIP.",
                           "Otwórz folder Pobrane, kliknij plik ZIP prawym przyciskiem myszy i wybierz "
                           "„Wyodrębnij wszystkie”.",
                           "W wypakowanym folderze kliknij prawym przyciskiem plik VBCABLE_Setup_x64 → "
                           "„Uruchom jako administrator”, a potem „Install Driver”.",
                           "Uruchom ponownie komputer i włącz Music View jeszcze raz. Resztę zrobimy razem."],
                    note="Nadal nie widzę kabla. Jeśli instalacja właśnie się skończyła, uruchom ponownie komputer."
                    if self.note else None,
                    tip="Bez kabla możesz oglądać wizualizację w trybie podglądu, ale wtedy nie ma opóźnienia "
                        "i obraz nie widzi przyszłości.",
                    buttons=[("Pobierz VB-CABLE", "open", "https://vb-audio.com/Cable/", True), retry, skip])
            if PLATFORM == "macos":
                return dict(
                    title=hello,
                    intro=[why + "Do tego potrzebny jest darmowy wirtualny kabel audio BlackHole, a na tym Macu "
                                 "go jeszcze nie ma. Instalacja zajmie kilka minut."],
                    steps=["Kliknij „Pobierz BlackHole”. Na stronie wybierz wersję „BlackHole 2ch”. Strona poprosi "
                           "o adres e-mail i wyśle na niego link do pobrania.",
                           "Otwórz pobrany plik .pkg i przejdź przez instalator (Dalej → Instaluj).",
                           "Wróć tutaj i kliknij „Sprawdź ponownie”. Jeśli kabla nadal nie widać, uruchom "
                           "ponownie Maca i włącz Music View jeszcze raz."],
                    note="Nadal nie widzę BlackHole. Spróbuj uruchomić ponownie Maca." if self.note else None,
                    tip="Bez kabla wizualizacja reaguje na mikrofon (tryb podglądu, bez opóźnienia).",
                    buttons=[("Pobierz BlackHole", "open", "https://existential.audio/blackhole/", True), retry, skip])
            return dict(
                title="Cześć! Brakuje jednej rzeczy",
                intro=["Na Linuksie Music View sam tworzy wirtualne wyjście dźwięku „MusicView”. Potrzebuje do tego "
                       "PulseAudio albo PipeWire razem z narzędziem pactl i biblioteką PortAudio, a tego nie widzę."],
                steps=["Otwórz terminal i zainstaluj pakiety. Ubuntu, Debian, Mint: "
                       "sudo apt install pulseaudio-utils libportaudio2 pavucontrol",
                       "Fedora: sudo dnf install pulseaudio-utils portaudio pavucontrol. "
                       "Arch: sudo pacman -S libpulse portaudio pavucontrol",
                       "Wróć tutaj i kliknij „Sprawdź ponownie”."],
                note="Nadal nie widzę pactl albo PulseAudio/PipeWire." if self.note else None,
                tip="Bez tego wizualizacja reaguje na mikrofon (tryb podglądu, bez opóźnienia).",
                buttons=[("Sprawdź ponownie", "retry", None, True), skip])

        if self.page == "mic":
            return dict(
                title="Windows blokuje dźwięk z kabla",
                intro=["Windows traktuje wirtualny kabel jak mikrofon, a w ustawieniach prywatności dostęp do "
                       "mikrofonu jest wyłączony. Dlatego Music View nie może odebrać muzyki z kabla."],
                steps=["Kliknij „Otwórz ustawienia prywatności”.",
                       "Włącz „Dostęp do mikrofonu” na samej górze strony.",
                       "Niżej włącz też „Zezwalaj aplikacjom klasycznym na dostęp do mikrofonu”.",
                       "Wróć tutaj i kliknij „Sprawdź ponownie”."],
                note="Windows nadal blokuje kabel. Sprawdź oba przełączniki jeszcze raz." if self.note else None,
                tip="Music View niczego nie nagrywa ani nie wysyła. Dźwięk z kabla trafia tylko do bufora opóźnienia "
                    "i na głośniki.",
                buttons=[("Otwórz ustawienia prywatności", "open", "ms-settings:privacy-microphone", True),
                         retry, skip])

        if self.page == "open":
            i = err.info if err and err.kind == "open" else {"device": "kabel"}
            privacy = {"windows": "ms-settings:privacy-microphone",
                       "macos": "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone"}
            buttons = [retry, skip]
            if PLATFORM in privacy:
                buttons.insert(0, ("Ustawienia prywatności", "open", privacy[PLATFORM], False))
            return dict(
                title="Nie udało się otworzyć kabla",
                intro=[f"System nie pozwolił Music View odebrać dźwięku z: {i.get('device') or 'kabel'}. "
                       f"({err}) " if err else "System nie pozwolił Music View odebrać dźwięku z kabla."],
                steps=["Zamknij inne programy, które mogą używać kabla na wyłączność (np. programy do nagrywania).",
                       "Sprawdź w ustawieniach prywatności, czy aplikacje mają dostęp do mikrofonu. System traktuje "
                       "kabel jak mikrofon.",
                       "Kliknij „Sprawdź ponownie”. Jeśli to nie pomoże, uruchom ponownie komputer."],
                note="Nadal się nie udało." if self.note else None,
                buttons=buttons)

        if self.page == "rate":
            i = err.info if err and err.kind == "rate" else {"cable_sr": "?", "out_sr": "?", "out_name": "głośniki"}
            intro = [f"Kabel działa z częstotliwością {i['cable_sr']} Hz, a {i['out_name']} z {i['out_sr']} Hz. "
                     "Muszą być takie same, inaczej dźwięk by się rozjechał."]
            note = "Częstotliwości nadal się różnią. Sprawdź oba urządzenia jeszcze raz." if self.note else None
            if PLATFORM == "macos":
                return dict(
                    title="Jeszcze jedno ustawienie", intro=intro, note=note,
                    steps=["Kliknij „Otwórz Audio MIDI”.",
                           "Po lewej wybierz swoje głośniki i w polu „Format” ustaw 48 000 Hz.",
                           "Wybierz „BlackHole 2ch” i ustaw też 48 000 Hz.",
                           "Wróć tutaj i kliknij „Sprawdź ponownie”."],
                    buttons=[("Otwórz Audio MIDI", "open", "app:Audio MIDI Setup", True), retry, speakers, skip])
            return dict(
                title="Jeszcze jedno ustawienie", intro=intro, note=note,
                steps=["Kliknij „Otwórz panel dźwięku”.",
                       "Zakładka „Odtwarzanie”: kliknij dwukrotnie swoje głośniki → zakładka „Zaawansowane” → "
                       "wybierz format z 48000 Hz → OK.",
                       "Zakładka „Nagrywanie”: kliknij dwukrotnie „CABLE Output” → „Zaawansowane” → "
                       "wybierz też 48000 Hz → OK.",
                       "Wróć tutaj i kliknij „Sprawdź ponownie”."],
                buttons=[("Otwórz panel dźwięku", "open", "mmsys.cpl", True), retry, speakers, skip])

        # route: kabel jest, trzeba puścić przez niego muzykę
        out_name = eng.out_dev["name"] if eng and eng.out_dev else "głośniki"
        heard = vis.heard
        done = ("Gotowe, działa!" if heard else "Zamknij", "done", None, heard)
        common = dict(meter=True)
        if PLATFORM == "macos":
            return dict(
                common, title="Kabel jest! Teraz puść dźwięk przez BlackHole",
                intro=[f"Music View odbiera dźwięk z BlackHole, opóźnia go i gra dalej na: {out_name}."],
                steps=["Włącz dowolny utwór w Spotify.",
                       "Kliknij „Otwórz ustawienia dźwięku”.",
                       "W sekcji „Wyjście” wybierz „BlackHole 2ch”.",
                       "Muzyka zagra z małym opóźnieniem, a obraz będzie ją wyprzedzał."],
                tip="Na Macu nie da się przekierować jednej aplikacji, więc opóźnione będą wszystkie dźwięki. "
                    "Klawisze głośności nie działają z BlackHole, reguluj głośność w Spotify. Po zamknięciu "
                    "Music View wybierz z powrotem głośniki w ustawieniach dźwięku.",
                buttons=[("Otwórz ustawienia dźwięku", "open", "x-apple.systempreferences:com.apple.preference.sound",
                          not heard), speakers, done])
        if PLATFORM == "linux":
            return dict(
                common, title="Wirtualne wyjście gotowe! Teraz puść przez nie muzykę",
                intro=[f"Music View utworzył wyjście dźwięku „MusicView”. Odbiera z niego dźwięk, opóźnia go "
                       f"i gra dalej na: {out_name}."],
                steps=["Włącz dowolny utwór w Spotify.",
                       "Kliknij „Otwórz mikser dźwięku”.",
                       "W zakładce „Odtwarzanie” przy Spotify wybierz „MusicView”.",
                       "Muzyka zagra z małym opóźnieniem, a obraz będzie ją wyprzedzał."],
                warn="Uwaga: „MusicView” jest teraz domyślnym wyjściem, więc opóźnione będą wszystkie dźwięki."
                if eng and eng.default_is_cable else None,
                tip="Najłatwiej zrobić to w programie pavucontrol („Kontrola głośności PulseAudio”). Po zamknięciu "
                    "Music View przełącz Spotify z powrotem na głośniki.",
                buttons=[("Otwórz mikser dźwięku", "open",
                          ["cmd:pavucontrol", "cmd:gnome-control-center sound", "cmd:systemsettings kcm_pulseaudio"],
                          not heard), speakers, done])
        warn = None
        buttons = [("Otwórz mikser głośności", "open", "ms-settings:apps-volume", not heard), speakers, done]
        if eng and eng.default_is_cable:
            warn = ("Uwaga: „CABLE Input” jest teraz domyślnym wyjściem Windows, więc opóźnione będą WSZYSTKIE "
                    "dźwięki, nie tylko Spotify. Jeśli chcesz opóźniać tylko Spotify, w ustawieniach dźwięku "
                    "wybierz swoje głośniki jako wyjście.")
            buttons.append(("Ustawienia dźwięku", "open", "ms-settings:sound", False))
        return dict(
            common, title="Kabel jest! Teraz puść muzykę przez kabel",
            intro=[f"Music View odbiera dźwięk z kabla, opóźnia go i gra dalej na: {out_name}. "
                   "Wystarczy, że Spotify będzie grać do kabla."],
            steps=["Włącz dowolny utwór w Spotify.",
                   "Kliknij „Otwórz mikser głośności”.",
                   "Znajdź na liście Spotify i w polu „Urządzenie wyjściowe” wybierz "
                   "„CABLE Input (VB-Audio Virtual Cable)”.",
                   "Muzyka zagra z małym opóźnieniem, a obraz będzie ją wyprzedzał."],
            warn=warn,
            tip="Gdy wyłączysz Music View, Spotify ucichnie. Przełącz je wtedy w mikserze z powrotem na głośniki.",
            buttons=buttons)

    def layout(self, scr, x, y, cw, mouse, draw):
        """Rysuje (albo tylko mierzy, gdy draw=False) zawartość karty; zwraca wysokość."""
        pg = self.vis.pg
        c = self.content()
        y0 = y
        white, grey = (255, 255, 255), (165, 165, 165)

        def text(font, s, color, dx=0, width=cw):
            nonlocal y
            for line in wrap(font, s, width - dx):
                if draw:
                    scr.blit(font.render(line, True, color), (x + dx, y))
                y += font.get_linesize()

        text(self.f_title, c["title"], white)
        y += 12
        for p in c["intro"]:
            text(self.f_body, p, grey)
            y += 6
        y += 12
        for i, st in enumerate(c["steps"], 1):
            if draw:
                pg.draw.circle(scr, white, (x + 14, y + 13), 14)
                n = self.f_num.render(str(i), True, (0, 0, 0))
                scr.blit(n, (x + 14 - n.get_width() / 2, y + 13 - n.get_height() / 2))
            text(self.f_body, st, white, dx=42)
            y += 10
        if c.get("meter"):
            y += 6
            lvl = min(1.0, self.vis.eng.signal_level() * 12) if self.vis.eng else 0
            heard = self.vis.heard
            if draw:
                lab = self.f_body.render("Sygnał w kablu:", True, grey)
                scr.blit(lab, (x, y))
                bx = x + lab.get_width() + 14
                bar = pg.Rect(bx, y + 6, 200, 14)
                pg.draw.rect(scr, (40, 40, 40), bar, border_radius=7)
                if lvl > 0.01:
                    pg.draw.rect(scr, (80, 220, 120), (bar.x, bar.y, max(14, bar.w * lvl), bar.h), border_radius=7)
                st = self.f_body.render("jest dźwięk, działa!" if heard else "czekam na dźwięk…", True,
                                        (80, 220, 120) if heard else grey)
                scr.blit(st, (bar.right + 14, y))
            y += self.f_body.get_linesize() + 8
        for key, color in (("note", (255, 170, 80)), ("warn", (255, 200, 90))):
            if c.get(key):
                y += 4
                text(self.f_small, c[key], color)
                y += 6
        if c.get("tip"):
            y += 4
            text(self.f_small, c["tip"], (130, 130, 130))
        y += 22
        bx = x
        for label, action, arg, primary in c["buttons"]:
            t = self.f_btn.render(label, True, (0, 0, 0) if primary else white)
            r = pg.Rect(bx, y, t.get_width() + 40, 44)
            if r.right > x + cw:          # zawijanie przycisków do nowej linii
                bx, y = x, y + 54
                r.topleft = (bx, y)
            if draw:
                hov = r.collidepoint(mouse)
                if primary:
                    pg.draw.rect(scr, (220, 220, 220) if hov else white, r, border_radius=10)
                else:
                    pg.draw.rect(scr, (45, 45, 45) if hov else (22, 22, 22), r, border_radius=10)
                    pg.draw.rect(scr, (110, 110, 110), r, 1, border_radius=10)
                scr.blit(t, (r.centerx - t.get_width() / 2, r.centery - t.get_height() / 2))
                self.items.append((r, action, arg))
                self.hover = self.hover or hov
            bx = r.right + 12
        y += 44
        return y - y0

    def draw(self, scr, mouse):
        self.items, self.hover = [], False
        if not self.active:
            return
        pg = self.vis.pg
        W, H = scr.get_size()
        shade = pg.Surface((W, H), pg.SRCALPHA)
        shade.fill((0, 0, 0, 175))
        scr.blit(shade, (0, 0))
        pad = 40
        cw = min(760, W - 2 * pad - 40)
        h = self.layout(scr, 0, 0, cw, mouse, draw=False)
        card = pg.Rect(0, 0, cw + 2 * pad, h + 2 * pad)
        card.center = (W / 2, H / 2)
        pg.draw.rect(scr, (10, 10, 10), card, border_radius=18)
        pg.draw.rect(scr, (60, 60, 60), card, 1, border_radius=18)
        self.layout(scr, card.x + pad, card.y + pad, cw, mouse, draw=True)


class OutputPicker:
    """Okienko wyboru głośników, na których gra opóźniona muzyka (np. telewizor po HDMI)."""
    ROW = 46

    def __init__(self, vis):
        self.vis = vis
        pg = vis.pg
        self.f_title = pg.font.SysFont(FONT, 26, bold=True)
        self.f_body = pg.font.SysFont(FONT, 17)
        self.f_small = pg.font.SysFont(FONT, 14)
        self.f_btn = pg.font.SysFont(FONT, 17, bold=True)
        self.opts = None
        self.items = []
        self.card = None
        self.hover = False

    @property
    def active(self):
        return self.opts is not None

    def open(self):
        self.opts = [(None, "Automatycznie (wyjście domyślne systemu)")] + list_outputs(self.vis.eng.be)

    def close(self):
        self.opts = None

    def click(self, pos):
        for r, action, arg in self.items:
            if r.collidepoint(pos):
                self.vis.do(action, arg)
                return
        if self.card and not self.card.collidepoint(pos):
            self.close()

    def draw(self, scr, mouse):
        self.items, self.hover, self.card = [], False, None
        if not self.active:
            return
        pg, vis = self.vis.pg, self.vis
        W, H = scr.get_size()
        shade = pg.Surface((W, H), pg.SRCALPHA)
        shade.fill((0, 0, 0, 175))
        scr.blit(shade, (0, 0))
        pad, cw = 34, min(600, W - 100)
        intro = wrap(self.f_body, "Music View odbiera muzykę z kabla, opóźnia ją i gra dalej na urządzeniu, które tu "
                                  "wybierzesz. Podłączony telewizor albo głośnik Bluetooth też jest na liście.", cw)
        rows_h = max(1, min(len(self.opts), (H - 300) // self.ROW)) * self.ROW
        h = 40 + len(intro) * self.f_body.get_linesize() + 18 + rows_h + 24 + 44
        card = pg.Rect(0, 0, cw + 2 * pad, h + 2 * pad)
        card.center = (W / 2, H / 2)
        self.card = card
        pg.draw.rect(scr, (10, 10, 10), card, border_radius=18)
        pg.draw.rect(scr, (60, 60, 60), card, 1, border_radius=18)
        x, y = card.x + pad, card.y + pad
        scr.blit(self.f_title.render("Na czym grać muzykę?", True, (255, 255, 255)), (x, y))
        y += 40
        for line in intro:
            scr.blit(self.f_body.render(line, True, (165, 165, 165)), (x, y))
            y += self.f_body.get_linesize()
        y += 18
        chosen = vis.settings.get("out")
        playing = output_key(vis.eng.out_dev) if vis.eng.out_dev else None
        for key, label in self.opts[:rows_h // self.ROW]:
            r = pg.Rect(x - 10, y, cw + 20, self.ROW - 6)
            hov = r.collidepoint(mouse)
            active = key == chosen
            if hov or active:
                pg.draw.rect(scr, (48, 48, 48) if hov else (28, 28, 28), r, border_radius=8)
            pg.draw.circle(scr, (255, 255, 255), (r.x + 19, r.centery), 7, 2)
            if active:
                pg.draw.circle(scr, (255, 255, 255), (r.x + 19, r.centery), 3)
            tag = ""
            if key is None and chosen is None and vis.eng.out_dev:
                tag = "teraz: " + vis.output_label()
            elif key is not None and key == playing:
                tag = "gra teraz"
            tw = self.f_small.size(tag)[0] + 16 if tag else 0
            t = self.f_body.render(fit(self.f_body, label, r.w - 54 - tw), True, (255, 255, 255))
            scr.blit(t, (r.x + 38, r.centery - t.get_height() / 2))
            if tag:
                tt = self.f_small.render(tag, True, (80, 220, 120))
                scr.blit(tt, (r.right - tt.get_width() - 12, r.centery - tt.get_height() / 2))
            self.items.append((r, "output", key))
            self.hover = self.hover or hov
            y += self.ROW
        y += 24
        bx = x
        for label, action in (("Zamknij", "picker_close"), ("Odśwież listę", "picker_refresh")):
            t = self.f_btn.render(label, True, (255, 255, 255))
            r = pg.Rect(bx, y, t.get_width() + 40, 44)
            hov = r.collidepoint(mouse)
            pg.draw.rect(scr, (45, 45, 45) if hov else (22, 22, 22), r, border_radius=10)
            pg.draw.rect(scr, (110, 110, 110), r, 1, border_radius=10)
            scr.blit(t, (r.centerx - t.get_width() / 2, r.centery - t.get_height() / 2))
            self.items.append((r, action, None))
            self.hover = self.hover or hov
            bx = r.right + 12


class Visual:
    def __init__(self, args, settings):
        import pygame
        self.pg = pygame
        self.eng = self.ana = None
        self.args = args
        self.settings = settings
        pygame.display.init()
        pygame.font.init()
        pygame.display.set_caption("Music View")
        self.screen = pygame.display.set_mode((1280, 720), pygame.RESIZABLE)
        self.font = pygame.font.SysFont(FONT, 16)
        self.big = pygame.font.SysFont(FONT, 40, bold=True)
        self.clock = pygame.time.Clock()
        self.lut = make_lut()
        self.fullscreen = False
        self.menu = Menu(self)
        self.wizard = Wizard(self)
        self.picker = OutputPicker(self)
        self.last_restart = 0.0
        self.setup_error = None
        self.engine_t0 = time.perf_counter()
        self.heard = False          # czy w kablu był już jakiś dźwięk
        self.toast_rect = None
        self.styles = {}
        self.style = self.get_style(settings["style"])
        self.last_seen = {"hit": -1, "kick": -1}
        self.last_drop = -10 ** 9
        self.armed_drop = None
        self.last_mouse_move = time.perf_counter()
        self.t_prev = time.perf_counter()
        if args.file:
            self.nowplaying, self.fixed_title = None, os.path.splitext(os.path.basename(args.file))[0]
        else:
            self.nowplaying, self.fixed_title = NowPlaying(), None

    # --- silnik audio i kreator ---
    def start_engine(self, mode):
        if self.eng is not None:
            self.eng.stop()            # musi być przed nowym PyAudio, żeby Windows odświeżył listę urządzeń
            self.eng = None
        a = copy.copy(self.args)
        a.mode, a.delay = mode, float(self.settings["delay"])
        a.out = self.args.out or self.settings.get("out")
        a.out_fallback = not self.args.out           # zapamiętane głośniki odłączone → graj na domyślnych
        self.setup_error = None
        try:
            eng = Engine(a)
        except SetupError as e:
            self.setup_error = e
            a.mode = "loopback"        # na czas konfiguracji: podgląd bez opóźnienia
            eng = Engine(a)
        try:
            try:
                eng.start()
            except OutputError:        # wybrane głośniki nie dają się otworzyć → domyślne
                eng.stop()
                a.out = None
                eng = Engine(a)
                eng.start()
                eng.out_missing = bool(self.settings.get("out"))
        except OSError as e:           # system nie pozwolił otworzyć urządzenia
            eng.stop()
            if mode == "loopback":
                raise
            kind = "mic" if windows_mic_blocked() else "open"
            self.setup_error = SetupError(kind, str(e), device=(eng.in_dev or {}).get("name", ""))
            a.mode = "loopback"
            eng = Engine(a)
            eng.start()
        self.eng = eng
        self.ana = Analyzer(eng.sr, eng.ring)
        self.last_seen = {"hit": -1, "kick": -1}
        self.last_drop, self.armed_drop = -10 ** 9, None
        self.engine_t0, self.heard = time.perf_counter(), False
        print(eng.describe(), flush=True)

    def boot(self):
        if self.args.open_picker:                              # tylko do testów
            self.start_engine("file" if self.args.file else "cable")
            return self.picker.open()
        if self.args.file:
            return self.start_engine("file")
        if self.args.mode == "loopback":
            return self.start_engine("loopback")
        self.start_engine("cable")
        if self.args.wizard:                                   # tylko do testów
            if self.args.wizard == "rate":
                self.setup_error = SetupError("rate", "", cable_sr=44100, out_sr=48000, out_name="Głośniki (test)")
            self.wizard.open(self.args.wizard)
        elif self.setup_error:
            self.wizard.open(self.setup_error.kind)
        elif not self.settings.get("setup_done"):
            self.wizard.open("route")

    def open_setup(self):
        """Kreator z menu / z podpowiedzi: najpierw spróbuj kabla, potem pokaż właściwą stronę."""
        if self.args.file:
            return
        if self.eng.mode != "cable":
            self.start_engine("cable")
        self.wizard.open(self.setup_error.kind if self.setup_error else "route")

    def restart_engine(self):
        """Ponowny start z aktualnymi ustawieniami (np. po zmianie głośników)."""
        if self.args.file:
            mode = "file"
        else:
            mode = "loopback" if self.args.mode == "loopback" else "cable"
        self.start_engine(mode)
        if self.setup_error:
            self.wizard.open(self.setup_error.kind)

    def output_label(self):
        dev = self.eng.out_dev
        if not dev:
            return ""
        key = output_key(dev)
        if dev.get("pulse_sink"):
            return next((label for k, label in list_outputs(self.eng.be) if k == key), key)
        return key

    def open_external(self, target):
        if self.fullscreen:            # okna Windows nie przebiją się nad pełny ekran
            self.do("fullscreen")
        if isinstance(target, str) and target.startswith("http"):
            webbrowser.open(target)
        else:
            open_target(target)

    def get_style(self, name):
        cls = next((s for s in STYLES if s.NAME == name), STYLES[0])
        if cls.NAME not in self.styles:
            self.styles[cls.NAME] = cls(self.pg)
        return self.styles[cls.NAME]

    def do(self, action, arg=None):
        """Wspólne akcje dla menu i klawiatury."""
        s = self.settings
        if action == "style":
            self.style = self.get_style(arg)
            s["style"] = self.style.NAME
        elif action == "toggle":
            s[arg] = not s[arg]
        elif action == "fullscreen":
            self.fullscreen = not self.fullscreen
            pg = self.pg
            self.screen = pg.display.set_mode((0, 0) if self.fullscreen else (1280, 720),
                                              pg.FULLSCREEN if self.fullscreen else pg.RESIZABLE)
        elif action in ("link", "open"):
            self.open_external(arg)
            return
        elif action == "setup":
            self.menu.want = False
            self.open_setup()
            return
        elif action == "retry":
            kind = self.wizard.page
            self.start_engine("cable")
            if self.setup_error:
                self.wizard.open(self.setup_error.kind, note=self.setup_error.kind == kind)
            else:
                self.wizard.open("route")
            return
        elif action == "pick_output":
            self.menu.want = False
            self.picker.open()
            return
        elif action == "picker_close":
            self.picker.close()
            return
        elif action == "picker_refresh":           # nowo podłączone urządzenia widać dopiero po restarcie audio
            self.restart_engine()
            self.picker.open()
            return
        elif action == "output":
            self.picker.close()
            s["out"] = arg
            save_settings(s)
            self.restart_engine()
            return
        elif action == "skip":
            self.wizard.close()
            return
        elif action == "done":
            s["setup_done"] = True
            self.wizard.close()
        elif action == "delay" and self.eng.out_dev is not None:
            self.eng.delay = float(np.clip(self.eng.delay + arg, 0.25, 10.0))
            s["delay"] = self.eng.delay
        save_settings(s)

    def run(self):
        pg = self.pg
        t_start = time.perf_counter()
        keys = {pg.K_h: ("toggle", "show_text"), pg.K_t: ("toggle", "show_timeline"),
                pg.K_f: ("fullscreen", None), pg.K_UP: ("delay", 0.25), pg.K_DOWN: ("delay", -0.25)}
        running = True
        while running:
            for e in pg.event.get():
                if e.type == pg.QUIT:
                    running = False
                elif e.type == pg.KEYDOWN:
                    if e.key == pg.K_ESCAPE:
                        if self.picker.active:
                            self.picker.close()
                        else:
                            running = False
                    elif e.key in keys:
                        self.do(*keys[e.key])
                    elif pg.K_1 <= e.key <= pg.K_9 and e.key - pg.K_1 < len(STYLES):
                        self.do("style", STYLES[e.key - pg.K_1].NAME)
                elif e.type == pg.MOUSEMOTION:
                    self.last_mouse_move = time.perf_counter()
                elif e.type == pg.MOUSEBUTTONDOWN and e.button == 1:
                    if self.picker.active:
                        self.picker.click(e.pos)
                    elif self.wizard.active:
                        self.wizard.click(e.pos)
                    elif self.toast_rect and self.toast_rect.collidepoint(e.pos):
                        self.do(self.toast_action)
                    else:
                        self.menu.click(e.pos)
            self.menu.update(pg.mouse.get_pos(),
                             pg.mouse.get_focused() and not self.wizard.active and not self.picker.active)
            self.ana.update()
            now = time.perf_counter()
            if self.eng.output_stalled() and now - self.last_restart > 3:
                self.last_restart = now          # głośniki zniknęły: uruchom audio od nowa na dostępnych
                self.restart_engine()
            self.draw()
            pg.display.flip()
            self.clock.tick(60)
            if self.args.seconds and time.perf_counter() - t_start > self.args.seconds:
                if self.args.screenshot:
                    pg.image.save(self.screen, self.args.screenshot)
                running = False

    def frame_ctx(self):
        """Wspólna analiza 'na teraz' dla wszystkich stylów (patrz opis w styles.py)."""
        eng, ana = self.eng, self.ana
        hps = ana.hps
        h_now = ana.hop_of(eng.playhead())
        ahead_h = max(0, ana.done - 1 - h_now)
        ahead_s = ahead_h / hps
        bands = ana.get(ana.bands, h_now)

        def just_hit(arr, key):
            out = []
            recent = np.arange(max(self.last_seen[key] + 1, h_now - 6), h_now + 1)
            for h, s in zip(recent, ana.get(arr, recent)):
                if s > 0:
                    out.append(float(s))
                    self.last_seen[key] = int(h)
            return out

        def ahead(arr):
            fut = np.arange(h_now + 1, h_now + ahead_h + 1)
            on = ana.get(arr, fut)
            return [((h - h_now) / hps, float(s)) for h, s in zip(fut[on > 0], on[on > 0])]

        hits, kicks = just_hit(ana.onset, "hit"), just_hit(ana.kick, "kick")
        upcoming, upcoming_kicks = ahead(ana.onset), ahead(ana.kick)

        drop_hit = False
        if self.armed_drop is not None and self.armed_drop <= h_now:
            drop_hit, self.armed_drop, self.last_drop = True, None, h_now
        if h_now - self.last_drop > 4 * hps:
            res = ana.find_drop(h_now, ahead_h)
            self.armed_drop = res[0] if res else None
        t_drop = build = None
        if self.armed_drop is not None:
            t_drop = (self.armed_drop - h_now) / hps
            build = float(np.clip(1 - t_drop / max(min(ahead_s, 4.0), 0.5), 0, 1))

        t = time.perf_counter()
        dt, self.t_prev = t - self.t_prev, t
        return SimpleNamespace(
            h_now=h_now, hps=hps, ahead_s=ahead_s, bands=bands,
            bass=float(ana.get(ana.bass, h_now)), rms=float(ana.get(ana.rms, h_now)),
            centroid=float((bands * np.arange(NBANDS)).sum() / (bands.sum() + 1e-6)) / NBANDS,
            hits=hits, upcoming=upcoming, kicks=kicks, upcoming_kicks=upcoming_kicks, drop_hit=drop_hit, t_drop=t_drop, build=build or 0.0,
            freqs=ana.freqs,
            title=self.fixed_title or self.nowplaying.get(self.eng.delay if self.eng.out_dev else 0.0),
            show_text=self.settings["show_text"], t=t, dt=dt, font=self.font, big=self.big)

    def draw(self):
        pg, scr = self.pg, self.screen
        W, H = scr.get_size()
        strip_h = int(H * 0.22) if self.settings["show_timeline"] else 0
        c = self.frame_ctx()
        self.style.draw(scr, (0, 0, W, H - strip_h), c)
        if strip_h:
            self.draw_timeline(0, H - strip_h, W, strip_h, c.h_now, c.ahead_s)
        if c.show_text:
            self.draw_hud(c.ahead_s)
        mouse = pg.mouse.get_pos()
        recent_move = time.perf_counter() - self.last_mouse_move < 2.5
        if not self.heard and self.eng.signal_level() > 0.003:
            self.heard = True
        self.draw_toast(mouse)
        self.menu.draw(scr, mouse, hint=recent_move and pg.mouse.get_focused() and not self.wizard.active)
        self.wizard.draw(scr, mouse)
        self.picker.draw(scr, mouse)
        pg.mouse.set_visible(recent_move or self.menu.want or self.wizard.active or self.picker.active)
        hand = (self.menu.visible and self.menu.link_hover) or self.wizard.hover or self.picker.hover \
            or bool(self.toast_rect and self.toast_rect.collidepoint(mouse))
        if hand != getattr(self, "_hand", False):
            pg.mouse.set_cursor(pg.SYSTEM_CURSOR_HAND if hand else pg.SYSTEM_CURSOR_ARROW)
            self._hand = hand

    def draw_toast(self, mouse):
        """Podpowiedź na dole ekranu, gdy coś jest nie tak z konfiguracją."""
        self.toast_rect = None
        if self.wizard.active or self.picker.active:
            return
        el = time.perf_counter() - self.engine_t0
        if self.eng.out_missing and el < 10:
            text = f"Nie widzę wybranych głośników ({self.settings.get('out')}). Gra na: {self.output_label()}. " \
                   "Kliknij, żeby zmienić."
            action = "pick_output"
        elif self.args.file:
            return
        elif self.eng.mode == "cable" and not self.heard and el > 6:
            target = {"windows": "ustawić Spotify na CABLE Input", "macos": "ustawić wyjście dźwięku na BlackHole",
                      "linux": "ustawić Spotify na wyjście MusicView"}[PLATFORM]
            text = f"Nie słyszę dźwięku w kablu. Kliknij tutaj, żeby {target}."
            action = "setup"
        elif self.eng.mode == "loopback" and self.setup_error and el < 15:
            text = "Tryb podglądu: bez opóźnienia i bez wglądu w przyszłość. Kliknij, żeby dokończyć konfigurację."
            action = "setup"
        else:
            return
        pg, scr = self.pg, self.screen
        W, H = scr.get_size()
        t = self.wizard.f_body.render(text, True, (255, 255, 255))
        r = pg.Rect(0, 0, t.get_width() + 36, t.get_height() + 20)
        r.midbottom = (W / 2, H - 24)
        pg.draw.rect(scr, (40, 40, 40) if r.collidepoint(mouse) else (14, 14, 14), r, border_radius=12)
        pg.draw.rect(scr, (90, 90, 90), r, 1, border_radius=12)
        scr.blit(t, (r.x + 18, r.y + 10))
        self.toast_rect, self.toast_action = r, action

    def draw_timeline(self, x0, y0, W, Hs, h_now, ahead_s):
        pg, ana = self.pg, self.ana
        hps = ana.hps
        past_s = 1.5
        fut_s = max(ahead_s, 1.0) if self.eng.out_dev is not None else 1.0
        h0, h1 = h_now - int(past_s * hps), h_now + int(fut_s * hps) + 1
        hs = np.arange(h0, h1)
        valid = ana.valid(hs)
        spec = np.where(valid[:, None], ana.bands[hs % ana.cap], 0)
        img = self.lut[(spec * 255).astype(np.uint8)][:, ::-1].copy()
        img[(hs >= ana.done)] = (14, 14, 22)
        surf = pg.transform.smoothscale(pg.surfarray.make_surface(img), (W, Hs))
        self.screen.blit(surf, (x0, y0))
        x_now = (h_now - h0) / (h1 - h0) * W
        dim = pg.Surface((int(x_now), Hs))
        dim.fill((0, 0, 0))
        dim.set_alpha(120)
        self.screen.blit(dim, (x0, y0))
        on = np.where(valid, ana.onset[hs % ana.cap], 0)
        for i in np.nonzero(on)[0]:
            x = i / (h1 - h0) * W
            pg.draw.line(self.screen, (255, 255, 255), (x, y0), (x, y0 + 6 + float(min(on[i], 6)) * 3), 2)
        pg.draw.line(self.screen, (255, 255, 255), (x_now, y0 - 4), (x_now, y0 + Hs), 2)
        if self.settings["show_text"]:
            self.label("TERAZ (słyszysz)", x_now - 6, y0 + 4, right=True)
            if self.eng.out_dev is not None:
                t = f"przyszłość → bufor {ahead_s:.2f} s (już przeanalizowana, jeszcze niesłyszana)"
            else:
                t = "tryb bez opóźnienia — brak wglądu w przyszłość"
            self.label(t, x_now + 8, y0 + 4)

    def label(self, text, x, y, right=False):
        lbl = self.font.render(text, True, (240, 240, 240))
        if right:
            x -= lbl.get_width()
        bg = self.pg.Surface((lbl.get_width() + 8, lbl.get_height()))
        bg.fill((0, 0, 0))
        bg.set_alpha(170)
        self.screen.blit(bg, (x - 4, y))
        self.screen.blit(lbl, (x, y))

    def draw_hud(self, ahead_s):
        eng = self.eng
        lines = [eng.describe(),
                 f"opóźnienie: {eng.delay:.2f} s | wgląd: {ahead_s:.2f} s | "
                 f"fps: {self.clock.get_fps():.0f} | underruny: {eng.underruns} | resync: {eng.resyncs}"]
        for i, t in enumerate(lines):
            self.screen.blit(self.font.render(t, True, (160, 160, 175)), (16, 8 + i * 20))


# ───────────────────────────── main ─────────────────────────────

def main():
    p = argparse.ArgumentParser(description="Music View – opóźnienie dźwięku + wizualizacja z wyprzedzeniem (PoC)")
    p.add_argument("--mode", choices=["auto", "cable", "file", "loopback"], default="auto")
    p.add_argument("--file", help="plik audio (mp3/ogg/wav) dla trybu file")
    p.add_argument("--delay", type=float, help="opóźnienie w sekundach (domyślnie z ustawień, 2.0)")
    p.add_argument("--cable", help="nazwa wejścia wirtualnego kabla (domyślnie VB-CABLE / BlackHole)")
    p.add_argument("--out", help="fragment nazwy wyjścia (głośniki/słuchawki)")
    p.add_argument("--gain", type=float, default=1.0, help="głośność odtwarzania")
    p.add_argument("--list", action="store_true", help="pokaż urządzenia WASAPI i wyjdź")
    p.add_argument("--seconds", type=float, help=argparse.SUPPRESS)
    p.add_argument("--screenshot", help=argparse.SUPPRESS)
    p.add_argument("--open-menu", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--open-picker", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--wizard", choices=["install", "rate", "route", "mic", "open"], help=argparse.SUPPRESS)
    args = p.parse_args()
    if args.list:
        return list_devices()

    settings = load_settings()
    if args.delay is not None:
        settings["delay"] = args.delay
    vis = Visual(args, settings)
    try:
        vis.boot()
        vis.run()
    finally:
        if vis.eng is not None:
            vis.eng.stop()
        vis.pg.quit()


def report_crash(msg, details=""):
    """Uruchomione z pliku startowego nie ma konsoli, więc błąd zapisujemy do pliku i pokazujemy okienko."""
    log = os.path.join(os.path.dirname(os.path.abspath(__file__)), "musicview-error.log")
    try:
        with open(log, "w", encoding="utf-8") as f:
            f.write(msg + "\n\n" + details)
    except OSError:
        pass
    if sys.stderr is not None:
        print(msg, details, sep="\n", file=sys.stderr)
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, f"{msg}\n\nSzczegóły zapisane w:\n{log}", "Music View", 0x10)


if __name__ == "__main__":
    try:
        main()
    except SystemExit as e:
        if isinstance(e.code, str):
            report_crash(e.code)
            sys.exit(1)
        raise
    except KeyboardInterrupt:
        pass
    except Exception:
        import traceback
        report_crash("Music View napotkał błąd i musi się zamknąć.", traceback.format_exc())
        sys.exit(1)
