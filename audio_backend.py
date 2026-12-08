"""
Warstwa audio zależna od systemu.

  Windows – PyAudioWPatch (WASAPI). Kabel: VB-CABLE. Podgląd bez kabla: loopback głośników.
  macOS   – sounddevice (CoreAudio). Kabel: BlackHole 2ch. Podgląd bez kabla: mikrofon.
  Linux   – sounddevice przez PulseAudio/PipeWire. Kabel: wirtualne wyjście „MusicView”
            (null-sink), które aplikacja sama tworzy przez `pactl`. Podgląd: monitor głośników.

Silnik (musicview.Engine) korzysta tylko z: plan(), Backend.open_input/open_output/close, devices().
Callbacki działają na tablicach numpy: wejście dostaje (n, kanały), wyjście zwraca (n, 2) float32.
"""
import os
import shutil
import subprocess
import sys

import numpy as np

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")
PLATFORM = "windows" if IS_WIN else "macos" if IS_MAC else "linux"
# MUSICVIEW_BACKEND=sd wymusza sounddevice (do testów ścieżki macOS/Linux na Windowsie)
USE_SD = not IS_WIN or os.environ.get("MUSICVIEW_BACKEND") == "sd"

CHUNK = 512
LINUX_SINK = "musicview"
CABLE_DEFAULT = "CABLE Output" if IS_WIN else "BlackHole" if IS_MAC else LINUX_SINK
CABLE_HINT = "cable" if IS_WIN else "blackhole" if IS_MAC else LINUX_SINK   # rozpoznaje kabel w nazwie wyjścia


class SetupError(Exception):
    """Brakuje czegoś do trybu cable — pokazujemy kreator zamiast kończyć program."""

    def __init__(self, kind, msg, **info):
        super().__init__(msg)
        self.kind, self.info = kind, info


class _Stream:
    def __init__(self, stop, latency=0.0):
        self.stop, self.latency = stop, latency


# ───────────────────────────── Windows (WASAPI) ─────────────────────────────

class WinBackend:
    def __init__(self):
        import pyaudiowpatch as m
        self.m = m
        self.pa = m.PyAudio()
        self.api = self.pa.get_host_api_info_by_type(m.paWASAPI)

    def devices(self):
        devs = [self.pa.get_device_info_by_index(i) for i in range(self.pa.get_device_count())]
        return [d for d in devs if d["hostApi"] == self.api["index"]]

    def default_output(self):
        return self.pa.get_device_info_by_index(self.api["defaultOutputDevice"])

    def default_loopback(self):
        return self.pa.get_default_wasapi_loopback()

    def open_input(self, dev, ch, sr, cb):
        m = self.m

        def _cb(data, n, ti, st):
            cb(np.frombuffer(data, np.float32).reshape(-1, ch))
            return (None, m.paContinue)
        s = self.pa.open(format=m.paFloat32, channels=ch, rate=sr, input=True, input_device_index=dev["index"],
                         frames_per_buffer=CHUNK, stream_callback=_cb)
        return _Stream(lambda: (s.stop_stream(), s.close()))

    def open_output(self, dev, sr, cb):
        m = self.m

        def _cb(data, n, ti, st):
            return (cb(n).astype(np.float32).tobytes(), m.paContinue)
        s = self.pa.open(format=m.paFloat32, channels=2, rate=sr, output=True, output_device_index=dev["index"],
                         frames_per_buffer=CHUNK, stream_callback=_cb)
        return _Stream(lambda: (s.stop_stream(), s.close()), s.get_output_latency())

    def close(self):
        self.pa.terminate()


# ───────────────────────────── macOS / Linux (sounddevice) ─────────────────────────────

class SDBackend:
    def __init__(self):
        import sounddevice as sd
        self.sd = sd
        try:                       # odśwież listę urządzeń (np. po instalacji BlackHole)
            sd._terminate()
            sd._initialize()
        except Exception:
            pass

    def devices(self):
        out = []
        for i, d in enumerate(self.sd.query_devices()):
            out.append({"index": i, "name": d["name"], "maxInputChannels": d["max_input_channels"],
                        "maxOutputChannels": d["max_output_channels"], "defaultSampleRate": d["default_samplerate"],
                        "hostApi": d["hostapi"]})
        return out

    def default_output(self):
        idx = self.sd.default.device[1]
        if idx is None or idx < 0:
            idx = self.sd.query_devices(kind="output")["index"]
        return self.devices()[idx]

    def default_input(self):
        idx = self.sd.default.device[0]
        if idx is None or idx < 0:
            idx = self.sd.query_devices(kind="input")["index"]
        return self.devices()[idx]

    def open_input(self, dev, ch, sr, cb):
        if dev.get("pulse_source"):
            os.environ["PULSE_SOURCE"] = dev["pulse_source"]

        def _cb(indata, frames, t, status):
            cb(indata.copy())
        s = self.sd.InputStream(device=dev["index"], channels=ch, samplerate=sr, dtype="float32",
                                blocksize=CHUNK, callback=_cb)
        s.start()
        return _Stream(lambda: (s.stop(), s.close()), s.latency)

    def open_output(self, dev, sr, cb):
        if dev.get("pulse_sink"):
            os.environ["PULSE_SINK"] = dev["pulse_sink"]

        def _cb(outdata, frames, t, status):
            outdata[:] = cb(frames)
        s = self.sd.OutputStream(device=dev["index"], channels=2, samplerate=sr, dtype="float32",
                                 blocksize=CHUNK, callback=_cb)
        s.start()
        return _Stream(lambda: (s.stop(), s.close()), s.latency)

    def close(self):
        pass


def make_backend():
    return SDBackend() if USE_SD else WinBackend()


# ───────────────────────────── Linux: PulseAudio / PipeWire ─────────────────────────────

def _pactl(*a):
    env = dict(os.environ, LC_ALL="C")                       # angielskie nagłówki niezależnie od języka systemu
    return subprocess.run(["pactl", *a], capture_output=True, text=True, timeout=5, env=env)


def linux_sinks():
    r = _pactl("list", "short", "sinks")
    return [ln.split("\t")[1] for ln in r.stdout.splitlines() if "\t" in ln]


def linux_sink_labels():
    """[(nazwa_pactl, opis dla człowieka)] wszystkich wyjść PulseAudio/PipeWire."""
    out, name = [], None
    for ln in _pactl("list", "sinks").stdout.splitlines():
        ln = ln.strip()
        if ln.startswith("Name:"):
            name = ln.split(":", 1)[1].strip()
        elif ln.startswith("Description:") and name:
            out.append((name, ln.split(":", 1)[1].strip()))
            name = None
    return out


def linux_default_sink():
    r = _pactl("get-default-sink")
    if r.returncode == 0 and r.stdout.strip():
        return r.stdout.strip()
    for ln in _pactl("info").stdout.splitlines():          # starsze pactl
        if ln.startswith("Default Sink:"):
            return ln.split(":", 1)[1].strip()
    return ""


def linux_ensure_sink():
    """Tworzy wirtualne wyjście „MusicView”, jeśli go jeszcze nie ma (zostaje do restartu komputera)."""
    if LINUX_SINK not in linux_sinks():
        _pactl("load-module", "module-null-sink", f"sink_name={LINUX_SINK}",
               "sink_properties=device.description=MusicView")


def linux_pulse_device(devs):
    """Urządzenie PortAudio, które prowadzi do PulseAudio/PipeWire."""
    for name in ("pulse", "pipewire", "default"):
        for d in devs:
            if d["name"].lower() == name and d["maxInputChannels"] > 0 and d["maxOutputChannels"] > 0:
                return d
    return None


# ───────────────────────────── wybór urządzeń ─────────────────────────────

def find_device(devs, needle, want_input):
    """Najpierw dokładna nazwa, potem fragment nazwy."""
    needle = needle.lower()
    cands = [d for d in devs if not d.get("isLoopbackDevice")
             and (d["maxInputChannels"] > 0 if want_input else d["maxOutputChannels"] > 0)]
    return (next((d for d in cands if d["name"].lower() == needle), None)
            or next((d for d in cands if needle in d["name"].lower()), None))


def pick_speakers(be, devs, name=None, fallback=False):
    """Wyjście, na którym gra opóźniona muzyka. fallback=True: gdy wybranego urządzenia nie ma
    (np. odłączony telewizor), zamiast błędu bierze domyślne."""
    if name:
        d = find_device(devs, name, False)
        if d:
            return d
        if not fallback:
            raise SystemExit(f'Nie znaleziono wyjścia audio "{name}" (zobacz --list).')
    default = be.default_output()
    if CABLE_HINT not in default["name"].lower():
        return default
    for d in devs:
        if d["maxOutputChannels"] > 0 and CABLE_HINT not in d["name"].lower() and not d.get("isLoopbackDevice"):
            return d
    raise SystemExit("Brak fizycznego wyjścia audio (głośniki/słuchawki).")


def plan(be, mode, cable=None, out=None, out_fallback=False):
    """Dobiera urządzenia dla trybu. Zwraca dict(in_dev, out_dev, sr, default_is_cable, out_missing).
    out: nazwa wyjścia wybrana przez użytkownika. Rzuca SetupError, gdy do trybu cable czegoś brakuje."""
    devs = be.devices()
    cable = cable or CABLE_DEFAULT

    if IS_LINUX and USE_SD:
        pulse = linux_pulse_device(devs)
        if pulse is None or not shutil.which("pactl"):
            if mode == "cable":
                raise SetupError("install", "Brak PulseAudio/PipeWire (pactl).")
            pulse = None
        default_sink = linux_default_sink() if pulse else ""
        res = {"default_is_cable": default_sink == LINUX_SINK, "out_missing": False}
        if mode == "loopback":
            if pulse is None:
                d = be.default_input()
                return dict(res, in_dev=d, out_dev=None, sr=int(d["defaultSampleRate"]))
            d = dict(pulse, pulse_source="@DEFAULT_MONITOR@", name="monitor głośników")
            return dict(res, in_dev=d, out_dev=None, sr=48000)
        sink = default_sink
        if out and pulse:
            if out != LINUX_SINK and out in linux_sinks():
                sink = out
            elif out_fallback:
                res["out_missing"] = True
            else:
                raise SystemExit(f'Nie znaleziono wyjścia audio "{out}" (zobacz pactl list short sinks).')
        if sink == LINUX_SINK or not sink:
            sink = next((s for s in linux_sinks() if s != LINUX_SINK), "")
        out_dev = dict(pulse, pulse_sink=sink, name=sink or "głośniki") if pulse else be.default_output()
        res.update(out_dev=out_dev, sr=48000)
        if mode == "cable":
            linux_ensure_sink()
            res["in_dev"] = dict(pulse, pulse_source=LINUX_SINK + ".monitor", name="MusicView (wirtualne wyjście)")
        else:
            res["in_dev"] = None
        return res

    res = {"default_is_cable": CABLE_HINT in be.default_output()["name"].lower(), "out_missing": False}
    if mode == "loopback":
        d = be.default_loopback() if not USE_SD else be.default_input()   # macOS: mikrofon jako podgląd
        return dict(res, in_dev=d, out_dev=None, sr=int(d["defaultSampleRate"]))
    out_dev = pick_speakers(be, devs, out, out_fallback)
    res["out_missing"] = bool(out) and find_device(devs, out, False) is None
    sr = int(out_dev["defaultSampleRate"])
    res.update(out_dev=out_dev, sr=sr, in_dev=None)
    if mode == "cable":
        cab = find_device(devs, cable, True)
        if not cab:
            raise SetupError("install", f'Nie znaleziono wirtualnego kabla "{cable}".')
        if int(cab["defaultSampleRate"]) != sr:
            raise SetupError("rate", "Różne częstotliwości kabla i głośników.",
                             cable_sr=int(cab["defaultSampleRate"]), out_sr=sr, out_name=out_dev["name"])
        res["in_dev"] = cab
        if IS_WIN and not USE_SD:
            # Zapas: gdy Windows nie wpuszcza nagrywania z CABLE Output (np. wyłączony dostęp do mikrofonu),
            # ten sam dźwięk da się złapać jako loopback wyjścia CABLE Input.
            in_name = cab["name"].lower().replace("output", "input")
            res["in_fallback"] = next((d for d in devs if d.get("isLoopbackDevice")
                                       and d["name"].lower().startswith(in_name)
                                       and int(d["defaultSampleRate"]) == sr), None)
    return res


def list_outputs(be):
    """[(klucz, opis)] fizycznych wyjść do wyboru w menu (bez wirtualnego kabla).
    Klucz trafia do ustawień jako "out" i z powrotem do plan()."""
    if IS_LINUX and USE_SD and shutil.which("pactl"):
        return [(n, label) for n, label in linux_sink_labels() if n != LINUX_SINK]
    seen, out = set(), []
    for d in be.devices():
        name = d["name"]
        if d["maxOutputChannels"] <= 0 or d.get("isLoopbackDevice") or CABLE_HINT in name.lower() or name in seen:
            continue
        seen.add(name)
        out.append((name, name))
    return out


def output_key(dev):
    """Klucz urządzenia wyjściowego w formacie list_outputs()."""
    return dev.get("pulse_sink") or dev["name"]


def windows_mic_blocked():
    """True, gdy w ustawieniach prywatności Windows dostęp do mikrofonu jest wyłączony
    (dla całego urządzenia albo dla aplikacji klasycznych). Wirtualny kabel też jest wtedy zablokowany."""
    if not IS_WIN:
        return False
    import winreg
    key = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone"
    for root, sub in ((winreg.HKEY_LOCAL_MACHINE, key), (winreg.HKEY_CURRENT_USER, key),
                      (winreg.HKEY_CURRENT_USER, key + r"\NonPackaged")):
        try:
            with winreg.OpenKey(root, sub) as k:
                if winreg.QueryValueEx(k, "Value")[0] == "Deny":
                    return True
        except OSError:
            pass
    return False


def list_devices():
    be = make_backend()
    for d in be.devices():
        print(f"{d['index']:3d}  in:{d['maxInputChannels']} out:{d['maxOutputChannels']}  "
              f"{int(d['defaultSampleRate'])} Hz  {d['name']}")
    be.close()


# ───────────────────────────── otwieranie stron i ustawień systemu ─────────────────────────────

def open_target(target):
    """URL albo skrót do ustawień systemu. Listy oznaczają kolejne próby (pierwsza, która się uda)."""
    if isinstance(target, (list, tuple)):
        for t in target:
            if open_target(t):
                return True
        return False
    try:
        if target.startswith("cmd:"):
            cmd = target[4:].split()
            if not shutil.which(cmd[0]):
                return False
            subprocess.Popen(cmd)
        elif target.startswith("app:"):                       # macOS: open -a "Nazwa"
            subprocess.Popen(["open", "-a", target[4:]])
        elif IS_WIN:
            if target == "mmsys.cpl":
                subprocess.Popen(["control", "mmsys.cpl"])
            else:
                os.startfile(target)
        elif IS_MAC:
            subprocess.Popen(["open", target])
        else:
            subprocess.Popen(["xdg-open", target])
        return True
    except OSError:
        return False
