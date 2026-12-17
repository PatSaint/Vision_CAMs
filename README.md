# Vision_CAMs

> **Idioma / Language:** **Español** · [English](README.en.md)

Sistema **NVR liviano, modular y amigable** para cámaras de seguridad **Xiaomi** en Windows, pensado para usar una PC o laptop como servidor silencioso 24/7 con grabación en **NAS** (sin microSD ni suscripciones en la nube) y una interfaz web bilingüe (ES/EN) lo suficientemente simple para que la use toda la familia.

---

## En qué está basado

`Vision_CAMs` integra y extiende herramientas open-source probadas:

- **[AlexxIT/go2rtc](https://github.com/AlexxIT/go2rtc):** motor de streaming de ultra baja latencia (WebRTC / MSE / RTSP) con soporte nativo para el protocolo propietario `xiaomi/miss` (`cs2+tcp`) sin flashear firmware en las cámaras.
- **[moguennouni/homebridge-xiaomi-go2rtc (`go2rtc-xiaomi-control`)](https://github.com/moguennouni/homebridge-xiaomi-go2rtc):** parche sobre `go2rtc` que habilita el envío de comandos nativos `MISS 0x112` (movimiento físico PTZ), propiedades MIoT y lectura de eventos de IA de la cámara (`/api/xiaomi/events`).
- **[FFmpeg](https://ffmpeg.org/):** grabación directa en `-c:v copy` (sin recodificar video H.265, mínimo consumo de CPU) y captura DirectShow para el modo de emergencia.
- **Python 3 (solo biblioteca estándar):** servidor NVR (`grabador.py`) sin dependencias externas `pip`.

---

## Cómo fue pensado (Arquitectura)

El sistema se divide en **dos capas desacopladas** para mantener seguridad, simplicidad y bajísimo consumo de recursos:

1. **Capa de streaming e interfaz (`go2rtc` en `:1984` + `www/index.html`):**
   - Maneja la conexión local P2P (`cs2+tcp`) con las cámaras Xiaomi (tras el intercambio inicial de llaves con la nube de Xiaomi).
   - Sirve la web **Cámaras de Casa** para ver en un monitor dedicado, PC o celular en la red local (o remoto vía **Tailscale**).
2. **Capa NVR y automatización (`grabador.py` en `:1985`):**
   - Corre en segundo plano con prioridad `BelowNormal`, consumiendo mínimos recursos de CPU/RAM.
   - Escribe grabaciones ordenadas en el NAS (unidad de red SMB) y expone una API REST + streaming HTTP `206` para reproducir y configurar todo desde el navegador.
   - Protege los cambios de configuración y borrado solo desde `localhost` (opcional) para que la familia pueda ver todo sin desconfigurar nada por accidente.

---

## Qué se mejoró y qué se integró

### Interfaz familiar en español (`www/index.html`)
- **Grilla multicámara adaptable** (`Automático`, `2×2`, modo enfoque con doble clic sin cortar el stream, y pantalla completa con barra auto-ocultable para monitor dedicado).
- **Audio mejorado hasta 200%:** control de volumen con Web Audio API (`GainNode` + `DynamicsCompressorNode` anti-saturación) y memoria de volumen por cámara.
- **Audio bidireccional (Hablar):** canal WebRTC `sendonly` independiente con cancelación de eco para hablar por el parlante de la cámara sin interrumpir el video.
- **Control físico PTZ + MIoT multi-modelo:** pad direccional flotante (`▲ ▼ ◀ ▶`), visión nocturna y seguimiento humano/movimiento con detección automática de modelo (soporta las diferencias de mapeo MIoT entre modelos como **C302** y **C200**).
- **Zoom digital (`1×` a `3×`) + arrastre** y **captura instantánea en PNG**.
- **Tema oscuro / claro**, **nombres personalizados sincronizados** entre todos los dispositivos, y **ventanas flotantes** para el panel técnico de `go2rtc` sin cerrar las cámaras.

### Grabador NVR inteligente en NAS (`grabador.py`)
- **Modo Inteligente (IA nativa de la cámara + Pre-grabación):**
  - Usa los eventos detectados por el propio chip de IA de la cámara Xiaomi (`Personas`, `Movimiento`, `Mascotas`, `Llanto`, `Sonido`) → **0% CPU de IA en la PC**.
  - Mantiene un **buffer circular local** en `%TEMP%` con segmentos de 5 seg (`-c:v copy`, ~0.4 MB por cámara, cero escrituras al NAS en reposo) para incluir **5–20 seg previos al evento** y unir todo en un MP4 con remux instantáneo.
  - Extiende automáticamente el clip si siguen llegando eventos consecutivos.
- **Modo Continuo 24/7** intercambiable al vuelo desde la web (bloques configurables de 5 a 60 min).
- **Organización 100% configurable** en su propia sección **📼 Grabaciones → ⚙️ Configurar grabación**:
  - Siempre **1 subcarpeta por cámara** (opcionalmente con su nombre amigable).
  - Jerarquía seleccionable con vista previa en vivo (`Año/Mes/Día`, `Año/Semana/Día`, `Año/Mes`, `Día`, o `Plano`).
  - Formato de archivo claro: `NombreCamara-YYYY-MM-DD_HHMMSS[_Evento].mp4`.
  - Doble límite FIFO automático: **espacio máximo en GB** + **antigüedad máxima** en días, semanas o meses (hasta 12 meses).
  - Caché de estadísticas SMB en memoria y reciclado automático de `ffmpeg` cada 4 horas en reposo para mantener memoria estable.

### Resiliencia y operación en laptop 24/7
- **Rescate ante corte (`_Corte.mp4`):** si una cámara pierde señal de golpe, guarda automáticamente los últimos segundos del buffer circular; si el NAS también cayó, los encola localmente (`Pendientes_NAS`) y los sincroniza apenas vuelve.
- **🛡️ Modo Emergencia (Webcam + Micrófono de laptop):** ante un **corte total** (caen todas las cámaras habilitadas **y** el NAS al mismo tiempo durante X segundos), graba video 720p + audio en silencio en una carpeta local/OneDrive configurable con tope propio en GB, y se apaga sola al volver la red.
- **Arranque silencioso en Windows:** scripts `iniciar_background.ps1` / `lanzar_oculto.vbs` (prioridad `BelowNormal`, reintentos de montaje de unidad de red) + instalador de Tarea Programada (`instalar_tarea_sistema.bat`) con arranque previo al PIN, soporte en batería y watchdog cada 15 minutos.

---

## Instalación rápida (Windows)

1. **Requisitos:**
   - [Python 3.10+](https://www.python.org/) y [FFmpeg](https://ffmpeg.org/) en el `PATH`.
   - Descargar `go2rtc-xiaomi-control_windows_amd64.exe` desde los [Releases de `homebridge-xiaomi-go2rtc`](https://github.com/moguennouni/homebridge-xiaomi-go2rtc/releases) y renombrarlo a `go2rtc.exe` en la carpeta del proyecto.
2. **Configuración inicial:**
   - Copiar `go2rtc.example.yaml` → `go2rtc.yaml` y `config_grabacion.example.json` → `config_grabacion.json`.
   - Iniciar `go2rtc.exe`, abrir `http://localhost:1984/add.html` → sección **Xiaomi** para iniciar sesión y obtener tus URLs de cámara.
3. **Ejecución:**
   - Doble clic en `iniciar.bat` (o ejecutar `instalar_tarea_sistema.bat` como Administrador para arranque automático en segundo plano).
   - Abrir `http://localhost:1984/` y ajustar NAS, carpetas, eventos y emergencia desde **Grabaciones → ⚙️ Configurar grabación**.

---

## Roadmap

- [ ] **Asistente de configuración guiado paso a paso** dentro de la web para instalación desde cero sin editar archivos.
- [ ] **Versión App Móvil (PWA instalable)** con soporte remoto seguro vía Tailscale.
- [ ] Integración guiada de cámaras en otras ubicaciones mediante Tailscale Subnet Routing.
