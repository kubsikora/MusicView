"""
Tytuł aktualnie granego utworu ze Spotify („Wykonawca - Utwór”, albo None na pauzie / gdy Spotify nie działa).

  Windows – z tytułu okna Spotify.exe (WinAPI)
  macOS   – AppleScript (przy pierwszym razie macOS zapyta o zgodę na sterowanie Spotify)
  Linux   – playerctl (MPRIS), jeśli jest zainstalowany

Zmiany tytułu są opóźniane o tyle samo, co dźwięk, żeby napis zmienił się razem z muzyką.
"""
import subprocess
import sys
import threading
import time

if sys.platform == "win32":
    import ctypes
    import ctypes.wintypes as wt

    _user32 = ctypes.windll.user32
    _kernel32 = ctypes.windll.kernel32
    _EnumProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    _names = {}

    def _exe_name(pid):
        if pid in _names:
            return _names[pid]
        name = ""
        h = _kernel32.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
        if h:
            buf = ctypes.create_unicode_buffer(512)
            size = wt.DWORD(512)
            if _kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                name = buf.value.rsplit("\\", 1)[-1].lower()
            _kernel32.CloseHandle(h)
        _names[pid] = name
        return name

    def spotify_title():
        found = []

        def cb(hwnd, _):
            n = _user32.GetWindowTextLengthW(hwnd)
            if n:
                pid = wt.DWORD()
                _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if _exe_name(pid.value) == "spotify.exe":
                    buf = ctypes.create_unicode_buffer(n + 1)
                    _user32.GetWindowTextW(hwnd, buf, n + 1)
                    if " - " in buf.value:
                        found.append(buf.value)
            return True

        _user32.EnumWindows(_EnumProc(cb), 0)
        return found[0] if found else None

elif sys.platform == "darwin":
    _SCRIPT = """
    if application "Spotify" is running then
        tell application "Spotify"
            if player state is playing then return (artist of current track) & " - " & (name of current track)
        end tell
    end if
    return ""
    """

    def spotify_title():
        r = subprocess.run(["osascript", "-e", _SCRIPT], capture_output=True, text=True, timeout=3)
        return r.stdout.strip() or None

else:
    def spotify_title():
        try:
            st = subprocess.run(["playerctl", "-p", "spotify", "status"], capture_output=True, text=True, timeout=3)
            if st.stdout.strip() != "Playing":
                return None
            r = subprocess.run(["playerctl", "-p", "spotify", "metadata", "--format", "{{artist}} - {{title}}"],
                               capture_output=True, text=True, timeout=3)
            return r.stdout.strip() or None
        except FileNotFoundError:
            return None


class NowPlaying:
    def __init__(self, fallback="MUSIC VIEW", poll=0.5):
        self.fallback = fallback
        self.history = [(0.0, None)]    # (czas zmiany, tytuł)
        self.poll = poll
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while True:
            try:
                t = spotify_title()
            except Exception:
                t = None
            if t and t != self.history[-1][1]:
                # pierwszy odczyt: utwór grał już wcześniej, więc pokazujemy go od razu
                self.history.append((0.0 if len(self.history) == 1 else time.perf_counter(), t))
                del self.history[:-20]
            time.sleep(self.poll)

    def get(self, delay):
        """Tytuł widziany z opóźnieniem `delay` s (tak jak słyszymy dźwięk)."""
        cutoff = time.perf_counter() - delay
        title = None
        for t, name in self.history:
            if t <= cutoff and name:
                title = name
        return title or self.fallback
