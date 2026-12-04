"""
Pakuje Music View do dist/MusicView.zip, gotowego do wysłania komuś na Windows, macOS albo Linuksa.

Pliki startowe dla macOS i Linuksa dostają w ZIP-ie prawo do uruchamiania (chmod +x),
więc po rozpakowaniu wystarczy je kliknąć. Uruchom:  python make_release.py
"""
import os
import time
import zipfile

ROOT = os.path.dirname(os.path.abspath(__file__))
FILES = ["musicview.py", "styles.py", "nowplaying.py", "audio_backend.py", "requirements.txt", "README.md",
         "Music View (Windows).bat", "Music View (macOS).command", "Music View (Linux).sh"]
EXECUTABLE = (".command", ".sh")
FOLDER = "MusicView"


def main():
    os.makedirs(os.path.join(ROOT, "dist"), exist_ok=True)
    out = os.path.join(ROOT, "dist", "MusicView.zip")
    stamp = time.localtime()[:6]
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name in FILES:
            info = zipfile.ZipInfo(f"{FOLDER}/{name}", date_time=stamp)
            mode = 0o755 if name.endswith(EXECUTABLE) else 0o644
            info.external_attr = (0o100000 | mode) << 16      # zwykły plik + uprawnienia uniksowe
            info.create_system = 3                            # 3 = Unix, żeby macOS/Linux odczytały uprawnienia
            info.compress_type = zipfile.ZIP_DEFLATED
            with open(os.path.join(ROOT, name), "rb") as f:
                z.writestr(info, f.read())
    print(f"Gotowe: {out} ({os.path.getsize(out) // 1024} KB)")


if __name__ == "__main__":
    main()
