# Music View

Wizualizacja muzyki, która **widzi przyszłość**. Music View opóźnia dźwięk o ok. 2 sekundy i w tym czasie
analizuje to, co dopiero zabrzmi. Dzięki temu obraz trafia w beat co do milisekundy, a przed dropem
wizualizacja „nabiera powietrza” jeszcze zanim go usłyszysz.

Działa ze Spotify i każdym innym odtwarzaczem. Ma 7 stylów: Pierścień, Linia, Amplituner, Stroboskop,
Galaktyka, Ciecz i Napis z tytułem utworu.

```
odtwarzacz ─► wirtualny kabel ─► Music View ─┬─► (po 2 s) ─► głośniki
                                             └─► analiza ─► obraz
```

## Instalacja

Potrzebny jest **Python 3.9+** ([python.org](https://www.python.org/downloads/)) i darmowy **wirtualny kabel audio**.
Pobierz repozytorium (**Code → Download ZIP**), rozpakuj i kliknij dwukrotnie plik dla swojego systemu.
Za pierwszym razem plik sam zainstaluje biblioteki (ok. minuty), a potem kreator w aplikacji przeprowadzi Cię
przez resztę konfiguracji.

| System | Kliknij | Wirtualny kabel |
|---|---|---|
| **Windows** | `Music View (Windows).bat` | [VB-CABLE](https://vb-audio.com/Cable/) |
| **macOS** | `Music View (macOS).command` | [BlackHole 2ch](https://existential.audio/blackhole/) |
| **Linux** | `Music View (Linux).sh` | tworzony automatycznie (PulseAudio/PipeWire) |

- **Windows:** w instalatorze Pythona zaznacz „Add python.exe to PATH”. Spotify przełączasz na `CABLE Input` w Mikserze głośności.
- **macOS:** za pierwszym razem kliknij plik **prawym przyciskiem → Otwórz**, bo macOS blokuje pliki z internetu. Jako wyjście dźwięku systemu wybierz `BlackHole 2ch`.
- **Linux:** potrzebne pakiety: `sudo apt install python3-venv libportaudio2 pulseaudio-utils pavucontrol`. Spotify przełączasz na `MusicView` w pavucontrol.
- Jeśli macOS albo Linux nie chce uruchomić pliku, nadaj mu raz prawa: `chmod +x Music*` w folderze aplikacji.

> Wersje dla macOS i Linuksa nie były jeszcze testowane na prawdziwym sprzęcie. Problemy zgłaszaj w Issues.

## Obsługa

Najedź myszką na **lewą krawędź okna**, żeby otworzyć menu ze stylami i ustawieniami.

Klawisze:

| Klawisz | Działanie |
|---|---|
| `1`–`7` | wybór stylu |
| `H` | napisy |
| `T` | pasek przyszłości |
| `F` | pełny ekran |
| `↑` / `↓` | opóźnienie |
| `Esc` | wyjście |

Więcej o tym, jak to działa, trybach uruchamiania, stylach i rozwiązywaniu problemów jest w **[Wiki](../../wiki)**.

---

Made by [sikorajakub.pl](https://sikorajakub.pl)
