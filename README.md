# Music View

A music visualizer that **sees the future**. Music View delays your audio by about 2 seconds and uses that time
to analyze what is about to play. The visuals hit every beat to the millisecond, and before a drop they start
building up before you even hear it.

Works with Spotify and any other player. Comes with 7 styles: Ring, Line, Bars, Strobe, Galaxy, Liquid and
Title (shows the current track name).

> **Note:** the app interface and the [Wiki](../../wiki) are in **Polish**.

![Music View styles](docs/styles.png)

![Drop countdown and the "future" strip](docs/hero.png)

*The strip at the bottom shows audio that has already been analyzed but not played yet. Here the app counts down
to a drop 1.4 s ahead.*

```
player ─► virtual cable ─► Music View ─┬─► (2 s later) ─► speakers
                                       └─► analysis ─► visuals
```

## Installation

You need **Python 3.9+** ([python.org](https://www.python.org/downloads/)) and a free **virtual audio cable**.
Download the repo (**Code → Download ZIP**), unzip it and double-click the file for your system.
On first launch it installs the libraries by itself (about a minute), then an in-app wizard walks you through
the rest of the setup.

| System | Double-click | Virtual cable |
|---|---|---|
| **Windows** | `Music View (Windows).bat` | [VB-CABLE](https://vb-audio.com/Cable/) |
| **macOS** | `Music View (macOS).command` | [BlackHole 2ch](https://existential.audio/blackhole/) |
| **Linux** | `Music View (Linux).sh` | created automatically (PulseAudio/PipeWire) |

- **Windows:** in the Python installer tick "Add python.exe to PATH". Route Spotify to `CABLE Input` in the Volume Mixer.
- **macOS:** the first time, **right-click the file → Open**, because macOS blocks files downloaded from the internet. Set the system output to `BlackHole 2ch`.
- **Linux:** required packages: `sudo apt install python3-venv libportaudio2 pulseaudio-utils pavucontrol`. Route Spotify to `MusicView` in pavucontrol.
- If macOS or Linux refuses to run the file, make it executable once: `chmod +x Music*` in the app folder.

> The macOS and Linux versions have not been tested on real hardware yet. Please report problems in Issues.

## Controls

Move the mouse to the **left edge of the window** to open the menu with styles and settings. In the menu you can
also choose which speakers the delayed music plays on, e.g. a TV over HDMI (section "Dźwięk").

| Key | Action |
|---|---|
| `1`–`7` | choose style |
| `H` | toggle text |
| `T` | toggle the future strip |
| `F` | fullscreen |
| `↑` / `↓` | change delay |
| `Esc` | quit |

How it works, launch modes, styles and troubleshooting are described in the **[Wiki](../../wiki)** (in Polish).

---

Made by [sikorajakub.pl](https://sikorajakub.pl)
