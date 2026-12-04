#!/bin/bash
# Music View - uruchamianie na macOS (kliknij dwukrotnie w Finderze)
cd "$(dirname "$0")" || exit 1

ok_python() { "$1" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' >/dev/null 2>&1; }

PY=""
for p in python3 python; do
    if command -v "$p" >/dev/null 2>&1 && ok_python "$p"; then PY="$p"; break; fi
done
if [ -z "$PY" ]; then
    echo
    echo "  Music View potrzebuje Pythona 3 (darmowy)."
    echo "  Otwieram python.org: pobierz instalator dla macOS, zainstaluj i kliknij ten plik ponownie."
    echo
    open "https://www.python.org/downloads/macos/"
    read -n 1 -s -r -p "Naciśnij dowolny klawisz, aby zamknąć..."
    exit 1
fi

if [ ! -x .venv/bin/python ]; then
    echo "Pierwsze uruchomienie: przygotowuję Music View, to potrwa około minuty..."
    "$PY" -m venv .venv || { echo "Nie udało się utworzyć środowiska Pythona."; read -n 1 -s -r; exit 1; }
fi
if ! cmp -s requirements.txt .venv/installed.txt; then
    echo "Instaluję potrzebne biblioteki..."
    .venv/bin/python -m pip install --disable-pip-version-check -q -r requirements.txt \
        || { echo "Instalacja się nie udała. Sprawdź internet i spróbuj ponownie."; read -n 1 -s -r; exit 1; }
    cp requirements.txt .venv/installed.txt
fi

echo "Music View działa. To okno możesz zminimalizować (zamknięcie go zamknie też aplikację)."
.venv/bin/python musicview.py "$@"
