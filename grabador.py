import http.server
import json
import math
import os
import re
import shutil
import socketserver
import subprocess
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config_grabacion.json"
LAUNCHER_VBS = BASE_DIR / "lanzar_oculto.vbs"
STARTUP_DIR = Path(os.environ.get("APPDATA", "")) / r"Microsoft\Windows\Start Menu\Programs\Startup"
STARTUP_VBS = STARTUP_DIR / "Seguridad_Camaras_AutoStart.vbs"
RING_ROOT = Path(tempfile.gettempdir()) / "seguridad_camaras_ring"

VALID_STRUCTURES = {"anio_mes_dia", "anio_semana_dia", "anio_mes", "dia", "plano"}
VALID_UNITS = {"dias", "semanas", "meses"}
VALID_MODES = {"inteligente", "continuo"}

EVENT_LABELS = {
    "PeopleMotion": "Personas",
    "ObjectMotion": "Movimiento",
    "Pet": "Mascota",
    "BabyCry": "Llanto",
    "Sound": "Sonido",
    "Face": "Rostro",
}

DEFAULT_CONFIG = {
    "activo": True,
    "modo_grabacion": "inteligente",
    "eventos_filtro": ["PeopleMotion", "ObjectMotion", "Pet", "BabyCry", "Sound"],
    "pre_evento_seg": 10,
    "duracion_evento_seg": 60,
    "emergencia_activa": True,
    "emergencia_destino": r"C:\proyectos\Seguridad_camaras\Respaldo_Emergencia",
    "emergencia_max_gb": 2,
    "emergencia_espera_seg": 30,
    "emergencia_audio": True,
    "emergencia_video_dev": "HP 5MP Camera",
    "emergencia_audio_dev": "",
    "inicio_automatico": True,
    "solo_local_config": True,
    "destino": r"Z:\Camaras_Seguridad",
    "estructura_carpetas": "anio_mes_dia",
    "usar_nombre_amigable_carpeta": True,
    "nombres_camaras": {},
    "max_gb": 100,
    "retencion_valor": 12,
    "retencion_unidad": "meses",
    "duracion_bloque_min": 15,
    "grabar_audio": True,
    "go2rtc_url": "http://localhost:1984",
    "puerto_grabaciones": 1985,
    "camaras_habilitadas": {},
}

config_lock = threading.Lock()
state_lock = threading.Lock()
stats_lock = threading.Lock()
worker_states = {}
emergency_state = {"status": "en_espera", "since": "", "current_file": "", "last_error": ""}
disk_stats_cache = {"used_gb": 0.0, "clips_count": 0, "nas_free_gb": None, "nas_total_gb": None, "updated_at": 0.0}
stop_event = threading.Event()
_cached_cfg = None
_cached_mtime = 0.0

WIN_BG_FLAGS = (subprocess.CREATE_NO_WINDOW | 0x00004000) if os.name == "nt" else 0
MAX_FFMPEG_AGE_SEC = 4 * 3600  # Reciclar ffmpeg cada 4h (en reposo) para mantener RAM en ~30 MB


def load_config():
    global _cached_cfg, _cached_mtime
    with config_lock:
        if CONFIG_PATH.exists():
            try:
                mt = CONFIG_PATH.stat().st_mtime
                if _cached_cfg is not None and mt == _cached_mtime:
                    return dict(_cached_cfg)
                data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
                merged = {**DEFAULT_CONFIG, **data}
                if "retencion_valor" not in data and "max_meses" in data:
                    merged["retencion_valor"] = data["max_meses"]
                    merged["retencion_unidad"] = "meses"
                _cached_cfg = merged
                _cached_mtime = mt
                return dict(merged)
            except Exception as e:
                print(f"[WARN] Error leyendo config_grabacion.json: {e}")
        return dict(DEFAULT_CONFIG)


def save_config(new_cfg):
    global _cached_cfg, _cached_mtime
    with config_lock:
        CONFIG_PATH.write_text(json.dumps(new_cfg, indent=2, ensure_ascii=False), encoding="utf-8")
        _cached_cfg = dict(new_cfg)
        _cached_mtime = CONFIG_PATH.stat().st_mtime


def sync_windows_autostart(enabled: bool):
    try:
        if not STARTUP_DIR.exists():
            return False
        if enabled:
            if LAUNCHER_VBS.exists():
                shutil.copy2(LAUNCHER_VBS, STARTUP_VBS)
            else:
                STARTUP_VBS.write_text(
                    'Set WshShell = CreateObject("WScript.Shell")\n'
                    f'WshShell.Run "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File ""{BASE_DIR}\\iniciar_background.ps1""", 0, False\n',
                    encoding="utf-8",
                )
        else:
            if STARTUP_VBS.exists():
                STARTUP_VBS.unlink()
        return STARTUP_VBS.exists()
    except Exception as e:
        print(f"[AUTOSTART WARN] {e}")
        return STARTUP_VBS.exists()


def get_go2rtc_streams(go2rtc_url):
    try:
        req = urllib.request.urlopen(f"{go2rtc_url}/api/streams", timeout=5)
        data = json.loads(req.read().decode("utf-8"))
        return list(data.keys())
    except Exception:
        return []


def fetch_xiaomi_events(go2rtc_url: str, cam_name: str, minutes: int = 3, limit: int = 5):
    try:
        url = f"{go2rtc_url}/api/xiaomi/events?src={urllib.parse.quote(cam_name)}&minutes={minutes}&limit={limit}"
        req = urllib.request.urlopen(url, timeout=6)
        data = json.loads(req.read().decode("utf-8"))
        units = (data.get("data") or {}).get("thirdPartPlayUnits") or []
        return units
    except Exception:
        return []


def safe_folder_name(name: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*]+', "_", name.strip())
    cleaned = re.sub(r"\s+", "_", cleaned)
    return cleaned or "Camara"


def get_camera_folder(cfg, cam_name: str) -> str:
    if cfg.get("usar_nombre_amigable_carpeta", True):
        custom = (cfg.get("nombres_camaras") or {}).get(cam_name, "").strip()
        if custom:
            return safe_folder_name(custom)
    return safe_folder_name(cam_name)


def build_output_path(cfg, cam_name: str, now: datetime, event_tag: str = "") -> Path:
    dest_root = Path(cfg["destino"])
    cam_folder = get_camera_folder(cfg, cam_name)
    struct = cfg.get("estructura_carpetas", "anio_mes_dia")
    date_iso = now.strftime("%Y-%m-%d")
    hhmmss = now.strftime("%H%M%S")
    suffix = f"_{safe_folder_name(event_tag)}" if event_tag else ""
    filename = f"{cam_folder}-{date_iso}_{hhmmss}{suffix}.mp4"

    if struct == "anio_mes_dia":
        out_dir = dest_root / cam_folder / now.strftime("%Y") / now.strftime("%m") / now.strftime("%d")
    elif struct == "anio_semana_dia":
        week = now.isocalendar().week
        out_dir = dest_root / cam_folder / now.strftime("%Y") / f"Semana-{week:02d}" / date_iso
    elif struct == "anio_mes":
        out_dir = dest_root / cam_folder / now.strftime("%Y") / now.strftime("%Y-%m")
    elif struct == "dia":
        out_dir = dest_root / cam_folder / date_iso
    else:
        out_dir = dest_root / cam_folder

    out_dir.mkdir(parents=True, exist_ok=True)
    return out_dir / filename


def calc_retention_days(cfg) -> int:
    val = max(1, int(cfg.get("retencion_valor", 12)))
    unit = cfg.get("retencion_unidad", "meses")
    if unit == "dias":
        days = val
    elif unit == "semanas":
        days = val * 7
    else:
        days = int(round(val * 30.5))
    return max(1, min(366, days))


def is_cam_enabled(cfg, cam_name: str) -> bool:
    if not cfg.get("activo", True):
        return False
    enabled_map = cfg.get("camaras_habilitadas") or {}
    return enabled_map.get(cam_name, True)


def match_event_filter(event_type: str, allowed_list):
    if not allowed_list:
        return True
    et_low = (event_type or "").lower()
    for f in allowed_list:
        f_low = str(f).lower()
        if f_low == et_low or f_low in et_low:
            return True
    return False


def friendly_event_tag(event_type: str) -> str:
    if event_type in EVENT_LABELS:
        return EVENT_LABELS[event_type]
    low = (event_type or "").lower()
    if "people" in low or "human" in low:
        return "Personas"
    if "motion" in low:
        return "Movimiento"
    if "pet" in low:
        return "Mascota"
    if "cry" in low or "sound" in low:
        return "Sonido"
    return safe_folder_name(event_type or "Evento")


def remux_segments_to_mp4(segment_paths, out_file: Path) -> bool:
    valid = [p for p in segment_paths if p.exists() and p.stat().st_size > 1024]
    if not valid:
        return False
    list_file = valid[0].parent / f"concat_{int(time.time() * 1000)}.txt"
    try:
        lines = [f"file '{str(p).replace(chr(39), chr(39) + chr(92) + chr(39) + chr(39))}'" for p in valid]
        list_file.write_text("\n".join(lines), encoding="utf-8")
        cmd = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel", "error",
            "-threads", "1",
            "-f", "concat",
            "-safe", "0",
            "-i", str(list_file),
            "-c", "copy",
            "-movflags", "+faststart",
            "-y",
            str(out_file),
        ]
        res = subprocess.run(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            creationflags=WIN_BG_FLAGS,
            timeout=60,
        )
        return res.returncode == 0 and out_file.exists() and out_file.stat().st_size > 2048
    except Exception as e:
        print(f"[REMUX WARN] {e}")
        return False
    finally:
        try:
            list_file.unlink(missing_ok=True)
        except Exception:
            pass


def is_nas_available(cfg) -> bool:
    try:
        dest = Path(cfg["destino"])
        return dest.parent.exists()
    except Exception:
        return False


def save_clip_with_offline_fallback(cfg, cam_name: str, seg_files, dt: datetime, tag: str):
    if is_nas_available(cfg):
        out_file = build_output_path(cfg, cam_name, dt, tag)
        if remux_segments_to_mp4(seg_files, out_file):
            print(f"[SMART-SAVED] {cam_name} -> {out_file}")
            return True
    # Si el NAS no responde (corte de luz), guardar en cola local de emergencia
    emerg_root = Path(cfg.get("emergencia_destino", r"C:\proyectos\Seguridad_camaras\Respaldo_Emergencia"))
    pending_dir = emerg_root / "Pendientes_NAS" / get_camera_folder(cfg, cam_name)
    pending_dir.mkdir(parents=True, exist_ok=True)
    date_iso = dt.strftime("%Y-%m-%d")
    hhmmss = dt.strftime("%H%M%S")
    suffix = f"_{safe_folder_name(tag)}" if tag else ""
    out_local = pending_dir / f"{get_camera_folder(cfg, cam_name)}-{date_iso}_{hhmmss}{suffix}.mp4"
    if remux_segments_to_mp4(seg_files, out_local):
        print(f"[OFFLINE-SAVED] {cam_name} -> {out_local}")
        return True
    return False


def flush_offline_queue(cfg):
    if not is_nas_available(cfg):
        return
    emerg_root = Path(cfg.get("emergencia_destino", r"C:\proyectos\Seguridad_camaras\Respaldo_Emergencia"))
    pending_root = emerg_root / "Pendientes_NAS"
    if not pending_root.exists():
        return
    for mp4 in list(pending_root.rglob("*.mp4")):
        try:
            cam_folder = mp4.parent.name
            st = mp4.stat()
            dt = datetime.fromtimestamp(st.st_mtime)
            # Guardar en NAS respetando la estructura actual
            dest_root = Path(cfg["destino"])
            struct = cfg.get("estructura_carpetas", "anio_mes_dia")
            if struct == "anio_mes_dia":
                dst_dir = dest_root / cam_folder / dt.strftime("%Y") / dt.strftime("%m") / dt.strftime("%d")
            elif struct == "anio_semana_dia":
                dst_dir = dest_root / cam_folder / dt.strftime("%Y") / f"Semana-{dt.isocalendar().week:02d}" / dt.strftime("%Y-%m-%d")
            elif struct == "anio_mes":
                dst_dir = dest_root / cam_folder / dt.strftime("%Y") / dt.strftime("%Y-%m")
            elif struct == "dia":
                dst_dir = dest_root / cam_folder / dt.strftime("%Y-%m-%d")
            else:
                dst_dir = dest_root / cam_folder
            dst_dir.mkdir(parents=True, exist_ok=True)
            shutil.move(str(mp4), str(dst_dir / mp4.name))
            print(f"[SYNC-NAS] Subido clip pendiente -> {dst_dir / mp4.name}")
        except Exception as e:
            print(f"[SYNC-NAS WARN] {e}")


def prune_emergency_folder(emerg_dir: Path, max_gb: float):
    if not emerg_dir.exists():
        return
    files = scan_mp4_files(emerg_dir)
    total = sum(sz for _, sz, _ in files)
    target = int(max_gb * 1024 * 1024 * 1024 * 0.92)
    for mtime, sz, p in files:
        if total <= target:
            break
        if time.time() - mtime < 180:
            continue
        try:
            p.unlink()
            total -= sz
        except OSError:
            pass


def emergency_monitor_loop():
    """
    Modo Emergencia Webcam:
    Solo se dispara cuando se pierden TODAS las cámaras habilitadas Y el NAS (Z:)
    al mismo tiempo durante emergencia_espera_seg segundos (ej. corte total de luz).
    Graba video + audio de la laptop en bloques de 2 min en la carpeta de respaldo elegida.
    Se apaga automáticamente apenas vuelve el NAS o cualquier cámara.
    """
    outage_start = None
    while not stop_event.is_set():
        cfg = load_config()
        if not cfg.get("emergencia_activa", True):
            outage_start = None
            with state_lock:
                emergency_state.update({"status": "desactivado", "current_file": "", "last_error": ""})
            stop_event.wait(5)
            continue

        nas_ok = is_nas_available(cfg)
        if nas_ok:
            flush_offline_queue(cfg)

        with state_lock:
            enabled_cams = [c for c in worker_states.keys() if is_cam_enabled(cfg, c)]
            any_cam_ok = any(
                worker_states.get(c, {}).get("status") in ("vigilando", "grabando", "grabando_evento")
                for c in enabled_cams
            )

        total_blackout = (not nas_ok) and (not any_cam_ok)
        if not total_blackout:
            outage_start = None
            with state_lock:
                emergency_state.update({"status": "en_espera", "since": "", "current_file": "", "last_error": ""})
            stop_event.wait(5)
            continue

        now_ts = time.time()
        if outage_start is None:
            outage_start = now_ts
        wait_secs = max(10, int(cfg.get("emergencia_espera_seg", 30)))
        elapsed = int(now_ts - outage_start)

        if elapsed < wait_secs:
            with state_lock:
                emergency_state.update({
                    "status": f"verificando_corte ({elapsed}/{wait_secs}s)",
                    "since": datetime.fromtimestamp(outage_start).isoformat(timespec="seconds"),
                    "current_file": "",
                })
            stop_event.wait(5)
            continue

        # CORTE TOTAL CONFIRMADO -> Grabar bloque de 2 minutos con webcam + audio de la laptop
        emerg_root = Path(cfg.get("emergencia_destino", r"C:\proyectos\Seguridad_camaras\Respaldo_Emergencia"))
        cam_dir = emerg_root / "Laptop_Emergencia" / datetime.now().strftime("%Y-%m-%d")
        cam_dir.mkdir(parents=True, exist_ok=True)
        prune_emergency_folder(emerg_root, float(cfg.get("emergencia_max_gb", 2)))

        ts = datetime.now()
        out_file = cam_dir / f"Laptop-{ts.strftime('%Y-%m-%d_%H%M%S')}_Emergencia.mp4"
        vid_dev = cfg.get("emergencia_video_dev", "HP 5MP Camera")
        aud_dev = cfg.get("emergencia_audio_dev", "")
        use_audio = bool(cfg.get("emergencia_audio", True)) and bool(aud_dev)

        inp = f"video={vid_dev}:audio={aud_dev}" if use_audio else f"video={vid_dev}"
        audio_args = ["-c:a", "aac", "-b:a", "48k", "-ac", "1", "-ar", "16000"] if use_audio else ["-an"]
        cmd = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel", "error",
            "-threads", "1",
            "-f", "dshow",
            "-rtbufsize", "64M",
            "-framerate", "15",
            "-video_size", "1280x720",
            "-i", inp,
            "-t", "120",
            "-c:v", "libx264",
            "-preset", "ultrafast",
            "-crf", "28",
            "-pix_fmt", "yuv420p",
            *audio_args,
            "-movflags", "+frag_keyframe+empty_moov+default_base_moof",
            "-y",
            str(out_file),
        ]

        with state_lock:
            emergency_state.update({
                "status": "grabando_webcam",
                "since": datetime.fromtimestamp(outage_start).isoformat(timespec="seconds"),
                "current_file": str(out_file),
                "last_error": "",
            })
        print(f"[EMERGENCIA] Corte total detectado -> grabando webcam en {out_file}")
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, creationflags=WIN_BG_FLAGS)
        while proc.poll() is None and not stop_event.is_set():
            c_now = load_config()
            if not c_now.get("emergencia_activa", True) or is_nas_available(c_now):
                terminate_proc(proc)
                break
            with state_lock:
                any_back = any(
                    worker_states.get(k, {}).get("status") in ("vigilando", "grabando", "grabando_evento")
                    for k in worker_states.keys()
                )
            if any_back:
                terminate_proc(proc)
                break
            stop_event.wait(3)

        if stop_event.is_set():
            terminate_proc(proc)
            break
        if out_file.exists() and out_file.stat().st_size < 1024:
            out_file.unlink(missing_ok=True)
        if proc.returncode and proc.returncode != 0 and proc.stderr:
            err = proc.stderr.read().decode("utf-8", errors="ignore").strip()
            with state_lock:
                emergency_state["last_error"] = err[-200:]
            stop_event.wait(10)


def terminate_proc(proc):
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=4)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def run_continuous_block(cam_name: str, cfg: dict):
    dest_root = Path(cfg["destino"])
    block_secs = max(60, int(cfg.get("duracion_bloque_min", 15)) * 60)
    if not dest_root.parent.exists():
        with state_lock:
            worker_states[cam_name] = {
                "status": "esperando_nas",
                "mode": "continuo",
                "folder": get_camera_folder(cfg, cam_name),
                "last_error": f"Unidad no disponible: {dest_root.parent}",
                "updated_at": datetime.now().isoformat(timespec="seconds"),
            }
        stop_event.wait(10)
        return

    now = datetime.now()
    out_file = build_output_path(cfg, cam_name, now)
    rtsp_url = f"rtsp://127.0.0.1:8554/{urllib.parse.quote(cam_name)}"
    audio_args = ["-c:a", "aac", "-b:a", "48k", "-ac", "1", "-ar", "16000"] if cfg.get("grabar_audio", True) else ["-an"]
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel", "error",
        "-threads", "1",
        "-rtsp_transport", "tcp",
        "-fflags", "+discardcorrupt",
        "-i", rtsp_url,
        "-t", str(block_secs),
        "-c:v", "copy",
        *audio_args,
        "-movflags", "+frag_keyframe+empty_moov+default_base_moof",
        "-y",
        str(out_file),
    ]

    try:
        rel_current = str(out_file.relative_to(dest_root)).replace("\\", "/")
    except Exception:
        rel_current = out_file.name

    with state_lock:
        worker_states[cam_name] = {
            "status": "grabando",
            "mode": "continuo",
            "folder": get_camera_folder(cfg, cam_name),
            "current_file": rel_current,
            "started_at": now.isoformat(timespec="seconds"),
            "last_error": "",
        }

    print(f"[REC-CONT] {cam_name} -> {out_file}")
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, creationflags=WIN_BG_FLAGS)
    while proc.poll() is None and not stop_event.is_set():
        c = load_config()
        if not is_cam_enabled(c, cam_name) or c.get("modo_grabacion") != "continuo":
            terminate_proc(proc)
            return
        stop_event.wait(5)

    if stop_event.is_set():
        terminate_proc(proc)
        return

    if out_file.exists() and out_file.stat().st_size < 1024:
        out_file.unlink(missing_ok=True)
    if proc.returncode != 0:
        err_txt = proc.stderr.read().decode("utf-8", errors="ignore").strip() if proc.stderr else ""
        with state_lock:
            worker_states[cam_name] = {
                "status": "reconectando",
                "mode": "continuo",
                "folder": get_camera_folder(cfg, cam_name),
                "last_error": err_txt[-200:],
                "updated_at": datetime.now().isoformat(timespec="seconds"),
            }
        stop_event.wait(8)


def run_smart_mode(cam_name: str):
    """
    Modo Inteligente con pre-grabación:
    - Mantiene un buffer circular local en %TEMP% con segmentos de 5s (-c:v copy, 0 escrituras al NAS).
    - Consulta la IA nativa de la cámara Xiaomi (/api/xiaomi/events) cada 5s (~0% CPU).
    - Cuando detecta un evento permitido, guarda pre-evento + post-evento en un único MP4 en el NAS.
    """
    buf_dir = RING_ROOT / safe_folder_name(cam_name)
    if buf_dir.exists():
        shutil.rmtree(buf_dir, ignore_errors=True)
    buf_dir.mkdir(parents=True, exist_ok=True)

    cfg = load_config()
    rtsp_url = f"rtsp://127.0.0.1:8554/{urllib.parse.quote(cam_name)}"
    audio_args = ["-c:a", "aac", "-b:a", "48k", "-ac", "1", "-ar", "16000"] if cfg.get("grabar_audio", True) else ["-an"]
    seg_pattern = str(buf_dir / "seg_%06d.ts")

    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel", "error",
        "-threads", "1",
        "-rtsp_transport", "tcp",
        "-fflags", "+discardcorrupt",
        "-i", rtsp_url,
        "-c:v", "copy",
        *audio_args,
        "-f", "segment",
        "-segment_time", "5",
        "-segment_format", "mpegts",
        "-reset_timestamps", "1",
        seg_pattern,
    ]

    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, creationflags=WIN_BG_FLAGS)
    proc_started_ts = time.time()
    last_seen_event_ts = int(time.time() * 1000) - 5000  # Ignorar eventos viejos al arrancar
    last_audio_cfg = cfg.get("grabar_audio", True)

    active_event = None  # {tag, started_dt, end_ts, files: [Path]}
    last_poll_ts = 0.0
    planned_recycle = False

    with state_lock:
        worker_states[cam_name] = {
            "status": "vigilando",
            "mode": "inteligente",
            "folder": get_camera_folder(cfg, cam_name),
            "last_event": "",
            "last_error": "",
            "updated_at": datetime.now().isoformat(timespec="seconds"),
        }

    print(f"[SMART] {cam_name} vigilando con buffer circular en {buf_dir}")
    try:
        while proc.poll() is None and not stop_event.is_set():
            cfg = load_config()
            if (
                not is_cam_enabled(cfg, cam_name)
                or cfg.get("modo_grabacion") != "inteligente"
                or cfg.get("grabar_audio", True) != last_audio_cfg
            ):
                break

            now_ts = time.time()
            pre_segs = max(1, math.ceil(int(cfg.get("pre_evento_seg", 10)) / 5))
            post_secs = max(15, int(cfg.get("duracion_evento_seg", 60)))

            # Listar segmentos .ts en orden; el último aún se está escribiendo
            all_segs = sorted(buf_dir.glob("seg_*.ts"))
            closed_segs = all_segs[:-1] if len(all_segs) > 1 else []

            # Consultar eventos nativos Xiaomi cada 5 segundos
            if now_ts - last_poll_ts >= 5.0:
                last_poll_ts = now_ts
                units = fetch_xiaomi_events(cfg["go2rtc_url"], cam_name, minutes=3, limit=5)
                allowed = cfg.get("eventos_filtro") or []
                newest_match = None
                for u in units:
                    ct = int(u.get("createTime") or 0)
                    et = u.get("eventType") or ""
                    if ct > last_seen_event_ts and match_event_filter(et, allowed):
                        if newest_match is None or ct > newest_match[0]:
                            newest_match = (ct, et)

                if newest_match:
                    ev_ts, ev_type = newest_match
                    last_seen_event_ts = ev_ts
                    tag = friendly_event_tag(ev_type)
                    if active_event is None:
                        pre_files = list(closed_segs[-pre_segs:])
                        active_event = {
                            "tag": tag,
                            "started_dt": datetime.now(),
                            "end_ts": now_ts + post_secs,
                            "files": pre_files,
                        }
                        print(f"[EVENTO] {cam_name}: {tag} -> capturando {len(pre_files)*5}s previos + {post_secs}s")
                        with state_lock:
                            worker_states[cam_name] = {
                                "status": "grabando_evento",
                                "mode": "inteligente",
                                "folder": get_camera_folder(cfg, cam_name),
                                "last_event": f"{tag} ({datetime.now().strftime('%H:%M:%S')})",
                                "last_error": "",
                                "updated_at": datetime.now().isoformat(timespec="seconds"),
                            }
                    else:
                        # Extender la grabación si ocurre otro evento seguido
                        active_event["end_ts"] = max(active_event["end_ts"], now_ts + post_secs)

            # Si hay evento activo, acumular segmentos cerrados y guardar al terminar
            if active_event is not None:
                existing = set(active_event["files"])
                for s in closed_segs:
                    if s not in existing:
                        active_event["files"].append(s)
                        existing.add(s)

                if now_ts >= active_event["end_ts"]:
                    save_clip_with_offline_fallback(
                        cfg, cam_name, active_event["files"], active_event["started_dt"], active_event["tag"]
                    )
                    # Limpiar segmentos ya usados salvo los últimos pre_segs
                    keep = set(closed_segs[-pre_segs:])
                    for s in active_event["files"]:
                        if s not in keep:
                            s.unlink(missing_ok=True)
                    active_event = None
                    with state_lock:
                        worker_states[cam_name] = {
                            "status": "vigilando",
                            "mode": "inteligente",
                            "folder": get_camera_folder(cfg, cam_name),
                            "last_event": worker_states.get(cam_name, {}).get("last_event", ""),
                            "last_error": "",
                            "updated_at": datetime.now().isoformat(timespec="seconds"),
                        }
            else:
                # Modo reposo: mantener solo los últimos pre_segs + 1 segmentos cerrados (~2 MB en %TEMP%)
                keep_count = pre_segs + 1
                if len(closed_segs) > keep_count:
                    for old_seg in closed_segs[:-keep_count]:
                        old_seg.unlink(missing_ok=True)

                # Reciclar ffmpeg cada 4h cuando NO hay evento activo para mantener RAM en ~30 MB
                if now_ts - proc_started_ts >= MAX_FFMPEG_AGE_SEC:
                    planned_recycle = True
                    print(f"[RECYCLE] Reciclando ffmpeg de {cam_name} tras 4h para liberar RAM")
                    break

            stop_event.wait(2)
    finally:
        # Detectar si la cámara se cortó de golpe (no fue pausa, reciclado ni apagado manual)
        cfg_now = load_config()
        unexpected_cut = (
            not planned_recycle
            and not stop_event.is_set()
            and is_cam_enabled(cfg_now, cam_name)
            and cfg_now.get("modo_grabacion") == "inteligente"
            and proc.poll() is not None
        )
        terminate_proc(proc)
        try:
            if active_event is not None:
                save_clip_with_offline_fallback(
                    cfg_now, cam_name, active_event["files"], active_event["started_dt"], active_event["tag"]
                )
            elif unexpected_cut:
                # Rescate ante sabotaje/corte: guardar los últimos segmentos del buffer circular
                leftover = sorted(buf_dir.glob("seg_*.ts"))
                if leftover:
                    save_clip_with_offline_fallback(cfg_now, cam_name, leftover, datetime.now(), "Corte")
                with state_lock:
                    worker_states[cam_name] = {
                        "status": "sin_senal",
                        "mode": "inteligente",
                        "folder": get_camera_folder(cfg_now, cam_name),
                        "last_error": "Cámara desconectada (reintentando...)",
                        "updated_at": datetime.now().isoformat(timespec="seconds"),
                    }
        except Exception:
            pass
        shutil.rmtree(buf_dir, ignore_errors=True)


def record_camera_loop(cam_name: str):
    while not stop_event.is_set():
        cfg = load_config()
        if not is_cam_enabled(cfg, cam_name):
            with state_lock:
                worker_states[cam_name] = {
                    "status": "pausada",
                    "mode": cfg.get("modo_grabacion", "inteligente"),
                    "folder": get_camera_folder(cfg, cam_name),
                    "last_error": "",
                    "updated_at": datetime.now().isoformat(timespec="seconds"),
                }
            stop_event.wait(4)
            continue

        if cfg.get("modo_grabacion", "inteligente") == "inteligente":
            run_smart_mode(cam_name)
            if not stop_event.is_set():
                stop_event.wait(3)
        else:
            run_continuous_block(cam_name, cfg)


def scan_mp4_files(dest_root: Path):
    files = []
    if not dest_root.exists():
        return files
    for root, _, filenames in os.walk(dest_root):
        for fn in filenames:
            if fn.lower().endswith(".mp4"):
                p = Path(root) / fn
                try:
                    st = p.stat()
                    files.append((st.st_mtime, st.st_size, p))
                except OSError:
                    pass
    files.sort(key=lambda x: x[0])
    return files


def run_cleanup_once():
    cfg = load_config()
    dest_root = Path(cfg["destino"])
    max_bytes = int(float(cfg.get("max_gb", 100)) * 1024 * 1024 * 1024)
    max_days = calc_retention_days(cfg)
    cutoff_ts = (datetime.now() - timedelta(days=max_days)).timestamp()

    deleted = 0
    total_bytes = 0
    if dest_root.exists():
        files = scan_mp4_files(dest_root)
        total_bytes = sum(sz for _, sz, _ in files)

        remaining = []
        for mtime, sz, path in files:
            if mtime < cutoff_ts:
                try:
                    path.unlink()
                    total_bytes -= sz
                    deleted += 1
                except OSError:
                    remaining.append((mtime, sz, path))
            else:
                remaining.append((mtime, sz, path))

        target_bytes = int(max_bytes * 0.96)
        for mtime, sz, path in remaining:
            if total_bytes <= target_bytes:
                break
            if time.time() - mtime < 1200:
                continue
            try:
                path.unlink()
                total_bytes -= sz
                deleted += 1
            except OSError:
                pass

        for root, dirs, filenames in os.walk(dest_root, topdown=False):
            if Path(root) == dest_root:
                continue
            if not dirs and not filenames:
                try:
                    Path(root).rmdir()
                except OSError:
                    pass

    return deleted, round(total_bytes / (1024 ** 3), 3)


def refresh_disk_stats_cache():
    cfg = load_config()
    dest_root = Path(cfg["destino"])
    files = scan_mp4_files(dest_root)
    used_bytes = sum(sz for _, sz, _ in files)
    nas_free_gb = None
    nas_total_gb = None
    try:
        usage = shutil.disk_usage(dest_root if dest_root.exists() else dest_root.parent)
        nas_free_gb = round(usage.free / (1024 ** 3), 2)
        nas_total_gb = round(usage.total / (1024 ** 3), 2)
    except Exception:
        pass
    with stats_lock:
        disk_stats_cache["used_gb"] = round(used_bytes / (1024 ** 3), 3)
        disk_stats_cache["clips_count"] = len(files)
        disk_stats_cache["nas_free_gb"] = nas_free_gb
        disk_stats_cache["nas_total_gb"] = nas_total_gb
        disk_stats_cache["updated_at"] = time.time()


def stats_cache_loop():
    while not stop_event.is_set():
        try:
            refresh_disk_stats_cache()
        except Exception as e:
            print(f"[STATS WARN] {e}")
        stop_event.wait(300)  # Actualizar caché SMB cada 5 min en segundo plano


def cleanup_loop():
    while not stop_event.is_set():
        try:
            deleted, used_gb = run_cleanup_once()
            if deleted:
                print(f"[CLEANUP] Eliminados {deleted} clips antiguos. Uso actual: {used_gb:.2f} GB")
        except Exception as e:
            print(f"[CLEANUP WARN] {e}")
        stop_event.wait(900)


def manager_loop():
    active_threads = {}
    while not stop_event.is_set():
        cfg = load_config()
        cams = get_go2rtc_streams(cfg["go2rtc_url"])
        for cam in cams:
            if cam not in active_threads or not active_threads[cam].is_alive():
                t = threading.Thread(target=record_camera_loop, args=(cam,), daemon=True)
                t.start()
                active_threads[cam] = t
        stop_event.wait(60)


def extract_date_time_tag(rel_parts, mtime):
    joined = "/".join(rel_parts)
    stem = Path(rel_parts[-1]).stem

    # Formato nuevo: Nombre-YYYY-MM-DD_HHMMSS(_Evento)
    m_new = re.search(r"(\d{4}-\d{2}-\d{2})_(\d{2})(\d{2})(\d{2})(?:_(.+))?$", stem)
    if m_new:
        return (
            m_new.group(1),
            f"{m_new.group(2)}:{m_new.group(3)}:{m_new.group(4)}",
            m_new.group(5) or "",
        )

    m = re.search(r"(\d{4})/(\d{2})/(\d{2})", joined)
    if m:
        day = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    else:
        m2 = re.search(r"(\d{4}-\d{2}-\d{2})", joined)
        day = m2.group(1) if m2 else datetime.fromtimestamp(mtime).strftime("%Y-%m-%d")

    tm = re.search(r"(\d{2})-(\d{2})-(\d{2})", stem)
    time_lbl = f"{tm.group(1)}:{tm.group(2)}:{tm.group(3)}" if tm else datetime.fromtimestamp(mtime).strftime("%H:%M:%S")
    return day, time_lbl, ""


class RecorderHTTPHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def _is_localhost(self):
        ip = self.client_address[0]
        return ip in ("127.0.0.1", "::1", "::ffff:127.0.0.1")

    def _check_write_allowed(self, cfg):
        if cfg.get("solo_local_config", True) and not self._is_localhost():
            self._send_json(
                {"ok": False, "error": "Por seguridad, los cambios solo se permiten desde la PC principal (localhost)."},
                403,
            )
            return False
        return True

    def _send_cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def _send_json(self, obj, status=200):
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self._send_cors()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_OPTIONS(self):
        self.send_response(204)
        self._send_cors()
        self.end_headers()

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        cfg = load_config()
        dest_root = Path(cfg["destino"])

        if parsed.path == "/api/status":
            with stats_lock:
                st_cache = dict(disk_stats_cache)
            with state_lock:
                workers_copy = dict(worker_states)
                emerg_copy = dict(emergency_state)
            self._send_json({
                "ok": True,
                "is_localhost": self._is_localhost(),
                "activo": cfg["activo"],
                "modo_grabacion": cfg["modo_grabacion"],
                "eventos_filtro": cfg.get("eventos_filtro") or [],
                "pre_evento_seg": cfg.get("pre_evento_seg", 10),
                "duracion_evento_seg": cfg.get("duracion_evento_seg", 60),
                "emergencia_activa": cfg.get("emergencia_activa", True),
                "emergencia_destino": cfg.get("emergencia_destino", r"C:\proyectos\Seguridad_camaras\Respaldo_Emergencia"),
                "emergencia_max_gb": cfg.get("emergencia_max_gb", 2),
                "emergencia_espera_seg": cfg.get("emergencia_espera_seg", 30),
                "emergencia_audio": cfg.get("emergencia_audio", True),
                "emergencia_estado": emerg_copy,
                "inicio_automatico": STARTUP_VBS.exists(),
                "solo_local_config": cfg["solo_local_config"],
                "destino": str(dest_root),
                "estructura_carpetas": cfg["estructura_carpetas"],
                "usar_nombre_amigable_carpeta": cfg["usar_nombre_amigable_carpeta"],
                "nombres_camaras": cfg.get("nombres_camaras") or {},
                "max_gb": cfg["max_gb"],
                "retencion_valor": cfg["retencion_valor"],
                "retencion_unidad": cfg["retencion_unidad"],
                "retencion_dias": calc_retention_days(cfg),
                "duracion_bloque_min": cfg["duracion_bloque_min"],
                "grabar_audio": cfg["grabar_audio"],
                "camaras_habilitadas": cfg.get("camaras_habilitadas") or {},
                "camaras_disponibles": get_go2rtc_streams(cfg["go2rtc_url"]),
                "used_gb": st_cache["used_gb"],
                "clips_count": st_cache["clips_count"],
                "nas_free_gb": st_cache["nas_free_gb"],
                "nas_total_gb": st_cache["nas_total_gb"],
                "workers": workers_copy,
            })
            return

        if parsed.path == "/api/recordings":
            tree = {}
            if dest_root.exists():
                for cam_dir in sorted(dest_root.iterdir()):
                    if not cam_dir.is_dir():
                        continue
                    days = {}
                    for mp4 in cam_dir.rglob("*.mp4"):
                        try:
                            st = mp4.stat()
                            if st.st_size < 1024:
                                continue
                            rel = mp4.relative_to(dest_root)
                            rel_parts = rel.parts
                            day, time_lbl, tag = extract_date_time_tag(rel_parts, st.st_mtime)
                            url_path = "/video/" + "/".join(urllib.parse.quote(p) for p in rel_parts)
                            days.setdefault(day, []).append({
                                "name": mp4.name,
                                "rel": "/".join(rel_parts),
                                "time": time_lbl,
                                "tag": tag,
                                "mtime": st.st_mtime,
                                "size_mb": round(st.st_size / (1024 ** 2), 2),
                                "url": url_path,
                            })
                        except OSError:
                            pass
                    if days:
                        ordered_days = {}
                        for d in sorted(days.keys(), reverse=True):
                            ordered_days[d] = sorted(days[d], key=lambda c: c["mtime"], reverse=True)
                        tree[cam_dir.name] = ordered_days
            self._send_json({"ok": True, "recordings": tree})
            return

        if parsed.path.startswith("/video/"):
            rel = urllib.parse.unquote(parsed.path[len("/video/"):])
            target = (dest_root / rel).resolve()
            try:
                target.relative_to(dest_root.resolve())
            except ValueError:
                self._send_json({"error": "ruta inválida"}, 403)
                return
            if not target.exists() or not target.is_file():
                self._send_json({"error": "archivo no encontrado"}, 404)
                return

            file_size = target.stat().st_size
            range_hdr = self.headers.get("Range")
            start = 0
            end = file_size - 1
            status = 200

            if range_hdr and range_hdr.startswith("bytes="):
                m = re.match(r"bytes=(\d*)-(\d*)", range_hdr)
                if m:
                    if m.group(1):
                        start = int(m.group(1))
                    if m.group(2):
                        end = min(int(m.group(2)), file_size - 1)
                    if start > end or start >= file_size:
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{file_size}")
                        self.end_headers()
                        return
                    status = 206

            length = end - start + 1
            self.send_response(status)
            self._send_cors()
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(length))
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
            self.end_headers()

            with open(target, "rb") as f:
                f.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = f.read(min(65536, remaining))
                    if not chunk:
                        break
                    try:
                        self.wfile.write(chunk)
                    except (BrokenPipeError, ConnectionResetError):
                        break
                    remaining -= len(chunk)
            return

        self._send_json({"error": "not found"}, 404)

    def do_DELETE(self):
        parsed = urllib.parse.urlparse(self.path)
        cfg = load_config()
        if not self._check_write_allowed(cfg):
            return
        if parsed.path.startswith("/video/"):
            dest_root = Path(cfg["destino"])
            rel = urllib.parse.unquote(parsed.path[len("/video/"):])
            target = (dest_root / rel).resolve()
            try:
                target.relative_to(dest_root.resolve())
            except ValueError:
                self._send_json({"ok": False, "error": "ruta inválida"}, 403)
                return
            if not target.exists():
                self._send_json({"ok": False, "error": "no existe"}, 404)
                return
            try:
                target.unlink()
                self._send_json({"ok": True})
            except OSError as e:
                self._send_json({"ok": False, "error": str(e)}, 500)
            return
        self._send_json({"error": "not found"}, 404)

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        cfg = load_config()
        if not self._check_write_allowed(cfg):
            return

        if parsed.path == "/api/config":
            try:
                n = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(n).decode("utf-8"))
                if "activo" in body:
                    cfg["activo"] = bool(body["activo"])
                if "modo_grabacion" in body and body["modo_grabacion"] in VALID_MODES:
                    cfg["modo_grabacion"] = body["modo_grabacion"]
                if "eventos_filtro" in body and isinstance(body["eventos_filtro"], list):
                    cfg["eventos_filtro"] = [str(x) for x in body["eventos_filtro"]]
                if "pre_evento_seg" in body:
                    cfg["pre_evento_seg"] = max(5, min(20, int(body["pre_evento_seg"])))
                if "duracion_evento_seg" in body:
                    cfg["duracion_evento_seg"] = max(15, min(300, int(body["duracion_evento_seg"])))
                if "emergencia_activa" in body:
                    cfg["emergencia_activa"] = bool(body["emergencia_activa"])
                if "emergencia_destino" in body and str(body["emergencia_destino"]).strip():
                    cfg["emergencia_destino"] = str(body["emergencia_destino"]).strip()
                if "emergencia_max_gb" in body:
                    cfg["emergencia_max_gb"] = max(1, min(20, int(body["emergencia_max_gb"])))
                if "emergencia_espera_seg" in body:
                    cfg["emergencia_espera_seg"] = max(10, min(180, int(body["emergencia_espera_seg"])))
                if "emergencia_audio" in body:
                    cfg["emergencia_audio"] = bool(body["emergencia_audio"])
                if "inicio_automatico" in body:
                    cfg["inicio_automatico"] = bool(body["inicio_automatico"])
                    sync_windows_autostart(cfg["inicio_automatico"])
                if "solo_local_config" in body:
                    cfg["solo_local_config"] = bool(body["solo_local_config"])
                if "destino" in body and str(body["destino"]).strip():
                    cfg["destino"] = str(body["destino"]).strip()
                if "estructura_carpetas" in body and body["estructura_carpetas"] in VALID_STRUCTURES:
                    cfg["estructura_carpetas"] = body["estructura_carpetas"]
                if "usar_nombre_amigable_carpeta" in body:
                    cfg["usar_nombre_amigable_carpeta"] = bool(body["usar_nombre_amigable_carpeta"])
                if "nombres_camaras" in body and isinstance(body["nombres_camaras"], dict):
                    merged_names = dict(cfg.get("nombres_camaras") or {})
                    for k, v in body["nombres_camaras"].items():
                        merged_names[str(k)] = str(v).strip()
                    cfg["nombres_camaras"] = merged_names
                if "max_gb" in body:
                    cfg["max_gb"] = max(5, min(1400, int(body["max_gb"])))
                if "retencion_unidad" in body and body["retencion_unidad"] in VALID_UNITS:
                    cfg["retencion_unidad"] = body["retencion_unidad"]
                if "retencion_valor" in body:
                    unit = cfg["retencion_unidad"]
                    max_val = 365 if unit == "dias" else 52 if unit == "semanas" else 12
                    cfg["retencion_valor"] = max(1, min(max_val, int(body["retencion_valor"])))
                if "duracion_bloque_min" in body:
                    cfg["duracion_bloque_min"] = max(1, min(60, int(body["duracion_bloque_min"])))
                if "grabar_audio" in body:
                    cfg["grabar_audio"] = bool(body["grabar_audio"])
                if "camaras_habilitadas" in body and isinstance(body["camaras_habilitadas"], dict):
                    cfg["camaras_habilitadas"] = {str(k): bool(v) for k, v in body["camaras_habilitadas"].items()}
                save_config(cfg)
                self._send_json({"ok": True, "config": cfg, "inicio_automatico": STARTUP_VBS.exists()})
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, 400)
            return

        if parsed.path == "/api/cleanup":
            try:
                deleted, used_gb = run_cleanup_once()
                self._send_json({"ok": True, "deleted": deleted, "used_gb": used_gb})
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, 500)
            return

        self._send_json({"error": "not found"}, 404)


class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


def main():
    cfg = load_config()
    sync_windows_autostart(cfg.get("inicio_automatico", True))
    port = int(cfg.get("puerto_grabaciones", 1985))
    print(
        f"[INIT] Grabador ({cfg['modo_grabacion'].upper()}) -> Destino: {cfg['destino']} "
        f"| Tope: {cfg['max_gb']} GB / {cfg['retencion_valor']} {cfg['retencion_unidad']} "
        f"| Autostart: {STARTUP_VBS.exists()}"
    )
    threading.Thread(target=stats_cache_loop, daemon=True).start()
    threading.Thread(target=manager_loop, daemon=True).start()
    threading.Thread(target=cleanup_loop, daemon=True).start()
    threading.Thread(target=emergency_monitor_loop, daemon=True).start()

    server = ThreadingHTTPServer(("0.0.0.0", port), RecorderHTTPHandler)
    print(f"[HTTP] API de grabaciones activa en http://localhost:{port}/api/status")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        stop_event.set()
        server.shutdown()


if __name__ == "__main__":
    main()
