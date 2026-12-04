#!/bin/bash
# Music View - uruchamianie na Linuksie (kliknij dwukrotnie albo: ./"Music View (Linux).sh")
cd "$(dirname "$0")" || exit 1

ok_python() { "$1" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' >/dev/null 2>&1; }

PY=""
for p in python3 python; do
    if command -v "$p" >/dev/null 2>&1 && ok_python "$p"; then PY="$p"; break; fi
done
say() { echo "$1"; command -v notify-send >/dev/null 2>&1 && notify-send "Music View" "$1"; }

if [ -z "$PY" ]; then
    say "Music View potrzebuje Pythona 3. Zainstaluj go (np. sudo apt install python3 python3-venv) i uruchom ponownie."
    read -n 1 -s -r; exit 1
fi

if [ ! -x .venv/bin/python ]; then
    echo "Pierwsze uruchomienie: przygotowuję Music View, to potrwa około minuty..."
    if ! "$PY" -m venv .venv; then
        rm -rf .venv
        say "Brakuje modułu venv. Zainstaluj go: sudo apt install python3-venv (Ubuntu/Debian) i uruchom ponownie."
        read -n 1 -s -r; exit 1
    fi
fi
if ! cmp -s requirements.txt .venv/installed.txt; then
    echo "Instaluję potrzebne biblioteki..."
    .venv/bin/python -m pip install --disable-pip-version-check -q -r requirements.txt \
        || { say "Instalacja się nie udała. Sprawdź internet i spróbuj ponownie."; read -n 1 -s -r; exit 1; }
    cp requirements.txt .venv/installed.txt
fi
if ! .venv/bin/python -c "import sounddevice" >/dev/null 2>&1; then
    say "Brakuje biblioteki PortAudio. Zainstaluj: sudo apt install libportaudio2 (Fedora: sudo dnf install portaudio)."
    read -n 1 -s -r; exit 1
fi

# skrót w menu aplikacji (raz)
DESK="$HOME/.local/share/applications/music-view.desktop"
if [ ! -f "$DESK" ]; then
    mkdir -p "$(dirname "$DESK")"
    cat > "$DESK" <<EOF
[Desktop Entry]
Type=Application
Name=Music View
Comment=Wizualizacja muzyki z wyprzedzeniem
Exec="$PWD/Music View (Linux).sh"
Path=$PWD
Icon=multimedia-player
Terminal=false
Categories=AudioVideo;Audio;
EOF
fi

exec .venv/bin/python musicview.py "$@"
