# Vision_CAMs

> **Language / Idioma:** [Español](README.md) · **English**

Lightweight, modular, and family-friendly **Windows NVR** for **Xiaomi** security cameras. Designed to run silently 24/7 on a PC or laptop with **NAS recording** (no microSD cards or cloud subscriptions) and a clean bilingual (**ES / EN**) web interface anyone in the family can use.

---

## Built On

`Vision_CAMs` integrates and extends proven open-source foundations:

- **[AlexxIT/go2rtc](https://github.com/AlexxIT/go2rtc):** ultra-low-latency streaming engine (WebRTC / MSE / RTSP) with native support for Xiaomi's proprietary `xiaomi/miss` (`cs2+tcp`) protocol on stock firmware.
- **[moguennouni/homebridge-xiaomi-go2rtc (`go2rtc-xiaomi-control`)](https://github.com/moguennouni/homebridge-xiaomi-go2rtc):** `go2rtc` patch enabling native `MISS 0x112` physical PTZ motor commands, MIoT property control, and camera AI event queries (`/api/xiaomi/events`).
- **[FFmpeg](https://ffmpeg.org/):** zero-transcode `-c:v copy` H.265 recording (minimal CPU usage) and DirectShow capture for laptop emergency mode.
- **Python 3 (standard library only):** lightweight NVR service (`grabador.py`) with zero external `pip` dependencies.

---

## Architecture & Design Philosophy

The system is split into **two decoupled layers** for security, reliability, and minimal resource usage:

1. **Streaming & Web UI Layer (`go2rtc` on `:1984` + `www/index.html`):**
   - Connects locally via P2P (`cs2+tcp`) to Xiaomi cameras after the initial cloud key exchange.
   - Serves the **Vision CAMs** bilingual web interface for dedicated monitors, desktops, or phones on your Wi-Fi (or remotely via **Tailscale**).
2. **NVR & Automation Layer (`grabador.py` on `:1985`):**
   - Runs silently in the background at `BelowNormal` priority.
   - Writes organized MP4 clips directly to your NAS (SMB network drive) and exposes a local REST API + HTTP `206` Range video streaming for playback and full UI configuration.
   - Optional `localhost`-only protection for config changes and clip deletion so family members can watch everything safely without accidentally changing settings.

---

## Key Features & Enhancements

### Family-Friendly Bilingual Web UI (`www/index.html`)
- **Live ES / EN language toggle** + **interactive 5-step onboarding guide** (auto-shown once, hideable, always reopenable from the header or Settings).
- **Adaptive multi-camera grid** (`Auto`, `2×2`, instant double-click expand without dropping the stream, and fullscreen cinema mode with auto-hiding header).
- **Up to 200% Audio Boost:** Web Audio API (`GainNode` + `DynamicsCompressorNode`) with per-camera saved volume.
- **Two-Way Audio (Talk):** independent `sendonly` WebRTC microphone channel with echo cancellation.
- **Physical PTZ + Multi-Model MIoT:** floating directional D-pad (`▲ ▼ ◀ ▶`), Night Vision, and Human/Motion Tracking toggles with automatic model detection (handles MIoT mapping differences such as **C302** vs **C200**).
- **Digital Zoom (`1×–3×`) + drag pan**, **instant PNG snapshots**, **Dark / Light theme**, **server-synced friendly camera names**, and **floating modals** for `go2rtc` admin tools.

### Smart NAS NVR Recorder (`grabador.py`)
- **Smart AI Mode (Native Camera AI + Pre-Event Buffer):**
  - Uses events detected directly by the Xiaomi camera's onboard AI chip (`PeopleMotion`, `ObjectMotion`, `Pet`, `BabyCry`, `Sound`) → **0% AI CPU on your PC**.
  - Keeps a tiny local circular buffer in `%TEMP%` (5s MPEG-TS chunks, `-c:v copy`, ~0.4 MB/camera, zero NAS writes while idle) to capture **5–20 seconds before the event** and remux seamlessly to MP4.
  - Automatically extends recording on consecutive events.
- **24/7 Continuous Mode** switchable on the fly (5–60 min blocks).
- **100% Configurable in `📼 Recordings → ⚙️ Recording settings`:**
  - Guaranteed **1 subfolder per camera**, selectable hierarchy with live path preview (`Year/Month/Day`, `Year/Week/Day`, `Year/Month`, `Day`, `Flat`).
  - Clean filenames: `CameraName-YYYY-MM-DD_HHMMSS[_Event].mp4`.
  - Dual FIFO auto-cleanup: **max storage (GB)** + **max retention** in days, weeks, or months (up to 12 months).
  - In-memory SMB disk stats cache + automatic 4-hour idle `ffmpeg` recycle to keep RAM flat.

### Resilience & 24/7 Laptop Operation
- **Unexpected-cut rescue (`_Corte.mp4`):** if a camera suddenly drops power/signal, rescues the last seconds of the ring buffer; if the NAS is also offline, queues locally (`Pendientes_NAS`) and auto-syncs once the NAS returns.
- **🛡️ Emergency Mode (Laptop Webcam + Mic):** triggers **only on total blackout** (all enabled cameras AND NAS offline simultaneously for a configurable delay), silently recording 720p + audio to a local/OneDrive folder with its own GB cap, and stops automatically once connectivity returns.
- **Silent Windows Boot Autostart:** `iniciar_background.ps1` / `lanzar_oculto.vbs` + Scheduled Task installer (`instalar_tarea_sistema.bat`) with pre-logon boot trigger, battery-safe flags, and 15-minute watchdog.

---

## Quick Setup (Windows)

1. **Requirements:**
   - [Python 3.10+](https://www.python.org/) and [FFmpeg](https://ffmpeg.org/) in `PATH`.
   - Download `go2rtc-xiaomi-control_windows_amd64.exe` from [`homebridge-xiaomi-go2rtc` Releases](https://github.com/moguennouni/homebridge-xiaomi-go2rtc/releases) and rename it to `go2rtc.exe` inside the project folder.
2. **Initial Config:**
   - Copy `go2rtc.example.yaml` → `go2rtc.yaml` and `config_grabacion.example.json` → `config_grabacion.json`.
   - Start `go2rtc.exe`, open `http://localhost:1984/add.html` → **Xiaomi** to sign in and discover your cameras.
3. **Run:**
   - Double-click `iniciar.bat` (or run `instalar_tarea_sistema.bat` as Administrator for automatic silent startup).
   - Open `http://localhost:1984/` and configure NAS, folders, AI events, and Emergency Mode under **Recordings → ⚙️ Recording settings**.

---

## Roadmap

- [ ] Installable **Mobile App (PWA)** with secure remote access via Tailscale.
- [ ] Guided multi-location camera setup via Tailscale Subnet Routing.
