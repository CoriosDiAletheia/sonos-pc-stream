"""
Sonos PC Stream
===============
Captura el sonido que sale de tu PC (WASAPI loopback) y lo sirve por HTTP en
tu red local, luego le ordena a la bocina Sonos que lo reproduzca.

Dos modos:
  * WAV (sin comprimir): la Sonos lo trata como una pista y casi no acumula
    bufer (~0.4 s medido)  -> baja latencia.
  * MP3: la Sonos lo trata como radio y acumula 4-7 s de bufer -> alta latencia,
    pero usa mucho menos ancho de banda.

Requisitos: Windows 10/11, Python 3.9+,
            pip install pyaudiowpatch lameenc soco numpy
"""

import json
import os
import queue
import socket
import struct
import threading
import time
import tkinter as tk
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from tkinter import messagebox, ttk

import lameenc
import numpy as np
import pyaudiowpatch as pyaudio
import soco

APP_TITLE = "Sonos PC Stream"
STREAM_PATHS = {"wav": "/stream.wav", "mp3": "/stream.mp3"}
CONTENT_TYPES = {"wav": "audio/wav", "mp3": "audio/mpeg"}
PORT_RANGE = range(8090, 8100)
CONFIG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")

TICK = 0.01               # se genera audio cada 10 ms
DEFAULT_BUFFER_MS = 60    # bufer de la PC (ajustable en la ventana)
MODES = {
    "Baja latencia (WAV, ~0.5 s)": "wav",
    "Ahorro de red (MP3, ~5 s)": "mp3",
}


# --------------------------------------------------------------------------
# Captura + codificacion
# --------------------------------------------------------------------------
class AudioPipeline:
    """Captura el audio del sistema y lo reparte como MP3 a los clientes HTTP."""

    def __init__(self, pa, device, fmt="wav", bitrate=320, buffer_ms=DEFAULT_BUFFER_MS):
        self.pa = pa
        self.fmt = fmt
        self.buffer_ms = buffer_ms
        self.device = device
        self.in_rate = int(device["defaultSampleRate"])
        self.in_ch = max(1, int(device["maxInputChannels"]))

        # MP3 solo admite 32/44.1/48 kHz: si el dispositivo va mas alto, se diezma.
        self.decim = 1
        for factor in (1, 2, 4):
            if self.in_rate // factor in (32000, 44100, 48000) and self.in_rate % factor == 0:
                self.decim = factor
                break
        else:
            raise RuntimeError(
                f"Frecuencia de muestreo no soportada: {self.in_rate} Hz.\n"
                "Cambia el formato del dispositivo a 48000 Hz en la configuracion de sonido de Windows."
            )
        self.out_rate = self.in_rate // self.decim

        self.encoder = None
        if fmt == "mp3":
            self.encoder = lameenc.Encoder()
            self.encoder.set_bit_rate(bitrate)
            self.encoder.set_in_sample_rate(self.out_rate)
            self.encoder.set_channels(2)
            self.encoder.set_quality(2)

        # Cola maxima por cliente: si la bocina lee mas lento que la PC (deriva
        # de reloj), se descarta lo mas viejo para que el retraso no crezca.
        self.max_client_chunks = int((buffer_ms / 1000 + 0.25) / TICK)
        if fmt == "mp3":
            self.max_client_chunks = int(3.0 / TICK)

        self.buf = bytearray()
        self.buf_lock = threading.Lock()
        self.clients = set()
        self.clients_lock = threading.Lock()
        self.running = False
        self.level = 0.0
        self.stream = None
        self.thread = None

    # -- captura ---------------------------------------------------------
    def _callback(self, in_data, frame_count, time_info, status):
        with self.buf_lock:
            self.buf += in_data
        return (None, pyaudio.paContinue)

    def start(self):
        self.running = True
        self.stream = self.pa.open(
            format=pyaudio.paInt16,
            channels=self.in_ch,
            rate=self.in_rate,
            input=True,
            input_device_index=self.device["index"],
            frames_per_buffer=max(128, self.in_rate // 100),
            stream_callback=self._callback,
        )
        self.stream.start_stream()
        self.thread = threading.Thread(target=self._encode_loop, daemon=True)
        self.thread.start()

    def stop(self):
        self.running = False
        if self.stream is not None:
            try:
                self.stream.stop_stream()
                self.stream.close()
            except Exception:
                pass
            self.stream = None
        if self.thread is not None:
            self.thread.join(timeout=2)

    # -- conversion a estereo ---------------------------------------------
    def _to_stereo(self, data):
        a = np.frombuffer(data, dtype=np.int16).reshape(-1, self.in_ch)
        ch = self.in_ch
        if ch == 1:
            st = np.repeat(a, 2, axis=1).astype(np.float32)
        elif ch == 2:
            st = a.astype(np.float32)
        else:
            # Downmix de surround (orden WAVE: FL FR FC LFE BL BR SL SR)
            f = a.astype(np.float32)
            left, right = f[:, 0].copy(), f[:, 1].copy()
            left += 0.707 * f[:, 2]
            right += 0.707 * f[:, 2]
            if ch >= 6:
                left += 0.707 * f[:, 4]
                right += 0.707 * f[:, 5]
            if ch >= 8:
                left += 0.707 * f[:, 6]
                right += 0.707 * f[:, 7]
            st = np.stack([left, right], axis=1) * 0.6
        if self.decim > 1:
            n = (len(st) // self.decim) * self.decim
            st = st[:n].reshape(-1, self.decim, 2).mean(axis=1)
        return np.clip(st, -32768, 32767).astype(np.int16)

    # -- bucle del codificador (reloj propio => stream continuo) ------------
    def _encode_loop(self):
        frame_bytes = self.in_ch * 2
        need = int(self.in_rate * TICK) * frame_bytes
        buf_sec = self.buffer_ms / 1000
        prime = int(self.in_rate * buf_sec) * frame_bytes
        max_buf = int(self.in_rate * (buf_sec * 2 + 0.05)) * frame_bytes
        trim_to = prime
        priming = True
        next_t = time.perf_counter()

        while self.running:
            next_t += TICK
            delay = next_t - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
            elif delay < -0.5:          # nos atrasamos mucho (PC suspendida, etc.)
                next_t = time.perf_counter()

            with self.buf_lock:
                avail = len(self.buf)
                if avail > max_buf:
                    drop = avail - trim_to
                    drop -= drop % frame_bytes
                    del self.buf[:drop]
                    avail = len(self.buf)
                if priming and avail >= prime:
                    priming = False
                if priming:
                    data = b""
                else:
                    take = min(need, avail)
                    data = bytes(self.buf[:take])
                    del self.buf[:take]
                    if take < need:      # se quedo sin audio: rellena y vuelve a cebar
                        priming = True

            # Cuando no suena nada Windows no entrega audio: se envia silencio
            # para que la bocina Sonos no corte la conexion.
            if len(data) < need:
                data += b"\x00" * (need - len(data))

            pcm = self._to_stereo(data)
            peak = int(np.abs(pcm.astype(np.int32)).max()) if len(pcm) else 0
            self.level = max(peak / 32768.0, self.level * 0.85)

            if self.encoder is not None:
                out = bytes(self.encoder.encode(pcm.tobytes()))
            else:
                out = pcm.tobytes()
            if out:
                self._broadcast(out)

    def _broadcast(self, chunk):
        with self.clients_lock:
            for q in self.clients:
                while q.qsize() >= self.max_client_chunks:
                    try:
                        q.get_nowait()   # descarta lo mas viejo
                    except queue.Empty:
                        break
                q.put_nowait(chunk)

    def stream_header(self):
        """Cabecera WAV de tamano 'infinito' (~6 h a 48 kHz)."""
        if self.fmt != "wav":
            return b""
        rate = self.out_rate
        return (b"RIFF" + struct.pack("<I", 0xFFFFFFFF) + b"WAVEfmt "
                + struct.pack("<IHHIIHH", 16, 1, 2, rate, rate * 4, 4, 16)
                + b"data" + struct.pack("<I", 0xFFFFFFFF - 36))

    def add_client(self):
        q = queue.Queue()
        with self.clients_lock:
            self.clients.add(q)
        return q

    def remove_client(self, q):
        with self.clients_lock:
            self.clients.discard(q)


# --------------------------------------------------------------------------
# Servidor HTTP
# --------------------------------------------------------------------------
class StreamHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def _fmt(self):
        path = self.path.split("?")[0]
        for fmt, p in STREAM_PATHS.items():
            if path == p:
                return fmt
        return None

    def _headers(self, fmt):
        self.send_response(200)
        self.send_header("Content-Type", CONTENT_TYPES[fmt])
        self.send_header("Cache-Control", "no-cache, no-store")
        self.send_header("Connection", "close")
        if fmt == "mp3":
            self.send_header("icy-name", "Audio del PC")
        self.end_headers()

    def do_HEAD(self):
        fmt = self._fmt()
        if fmt is None:
            self.send_error(404)
            return
        self._headers(fmt)

    def do_GET(self):
        fmt = self._fmt()
        pipeline = self.server.pipeline
        if fmt is None:
            self.send_error(404)
            return
        if pipeline is None or not pipeline.running or pipeline.fmt != fmt:
            self.send_error(503)
            return
        try:
            # paquetes pequenos salen de inmediato y sin acumularse en el sistema
            self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 64 * 1024)
        except OSError:
            pass
        self._headers(fmt)
        q = pipeline.add_client()
        self.server.on_client(+1)
        try:
            header = pipeline.stream_header()
            if header:
                self.wfile.write(header)
            while pipeline.running and self.server.pipeline is pipeline:
                try:
                    chunk = q.get(timeout=1)
                except queue.Empty:
                    continue
                self.wfile.write(chunk)
        except (ConnectionError, OSError):
            pass
        finally:
            pipeline.remove_client(q)
            self.server.on_client(-1)

    def log_message(self, fmt, *args):
        pass


class StreamServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, port):
        super().__init__(("0.0.0.0", port), StreamHandler)
        self.pipeline = None
        self.client_count = 0
        self._lock = threading.Lock()

    def on_client(self, delta):
        with self._lock:
            self.client_count += delta


def start_server():
    last_err = None
    for port in PORT_RANGE:
        try:
            srv = StreamServer(port)
        except OSError as e:
            last_err = e
            continue
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return srv, port
    raise RuntimeError(f"No se pudo abrir ningun puerto ({PORT_RANGE.start}-{PORT_RANGE.stop - 1}): {last_err}")


def local_ip_towards(target_ip):
    """IP de esta PC en la interfaz que llega a la bocina."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((target_ip, 1400))
        return s.getsockname()[0]
    finally:
        s.close()


# --------------------------------------------------------------------------
# Dispositivos de audio
# --------------------------------------------------------------------------
def list_loopback_devices(pa):
    devices = list(pa.get_loopback_device_info_generator())
    default_idx = 0
    try:
        wasapi = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
        out = pa.get_device_info_by_index(wasapi["defaultOutputDevice"])
        for i, d in enumerate(devices):
            if out["name"] in d["name"]:
                default_idx = i
                break
    except Exception:
        pass
    return devices, default_idx


# --------------------------------------------------------------------------
# Interfaz grafica
# --------------------------------------------------------------------------
class App:
    def __init__(self, root):
        self.root = root
        self.pa = pyaudio.PyAudio()
        self.speakers = []          # lista de objetos SoCo
        self.devices = []
        self.pipeline = None
        self.playing_on = None      # coordinador Sonos que esta reproduciendo
        self.config = self._load_config()
        self._vol_job = None

        self.server, self.port = start_server()

        root.title(APP_TITLE)
        root.resizable(False, False)
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self._build_ui()
        self.refresh_devices()
        self.discover()
        self._tick_ui()

    # -- configuracion ------------------------------------------------------
    def _load_config(self):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}

    def _save_config(self):
        try:
            with open(CONFIG_FILE, "w", encoding="utf-8") as f:
                json.dump(self.config, f, indent=2, ensure_ascii=False)
        except Exception:
            pass

    # -- UI -----------------------------------------------------------------
    def _build_ui(self):
        pad = {"padx": 8, "pady": 4}
        frm = ttk.Frame(self.root, padding=12)
        frm.grid(sticky="nsew")

        ttk.Label(frm, text="Bocina Sonos:").grid(row=0, column=0, sticky="w", **pad)
        self.cb_speaker = ttk.Combobox(frm, state="readonly", width=42)
        self.cb_speaker.grid(row=0, column=1, columnspan=2, sticky="we", **pad)
        self.cb_speaker.bind("<<ComboboxSelected>>", lambda e: self.on_speaker_selected())
        self.btn_discover = ttk.Button(frm, text="Buscar", command=self.discover)
        self.btn_discover.grid(row=0, column=3, **pad)

        ttk.Label(frm, text="o IP manual:").grid(row=1, column=0, sticky="w", **pad)
        self.ent_ip = ttk.Entry(frm, width=20)
        self.ent_ip.grid(row=1, column=1, sticky="w", **pad)
        ttk.Button(frm, text="Agregar", command=self.add_manual_ip).grid(row=1, column=2, sticky="w", **pad)

        ttk.Label(frm, text="Audio a capturar:").grid(row=2, column=0, sticky="w", **pad)
        self.cb_device = ttk.Combobox(frm, state="readonly", width=42)
        self.cb_device.grid(row=2, column=1, columnspan=2, sticky="we", **pad)
        ttk.Button(frm, text="Actualizar", command=self.refresh_devices).grid(row=2, column=3, **pad)

        ttk.Label(frm, text="Modo:").grid(row=3, column=0, sticky="w", **pad)
        self.cb_mode = ttk.Combobox(frm, state="readonly", width=30, values=list(MODES))
        saved_mode = self.config.get("mode")
        self.cb_mode.set(saved_mode if saved_mode in MODES else list(MODES)[0])
        self.cb_mode.grid(row=3, column=1, columnspan=2, sticky="w", **pad)
        self.cb_mode.bind("<<ComboboxSelected>>", lambda e: self._update_mode_widgets())

        ttk.Label(frm, text="Calidad MP3:").grid(row=4, column=0, sticky="w", **pad)
        self.cb_bitrate = ttk.Combobox(frm, state="readonly", width=12,
                                       values=["128 kbps", "192 kbps", "256 kbps", "320 kbps"])
        self.cb_bitrate.set(self.config.get("bitrate", "320 kbps"))
        self.cb_bitrate.grid(row=4, column=1, sticky="w", **pad)

        ttk.Label(frm, text="Bufer de la PC:").grid(row=5, column=0, sticky="w", **pad)
        self.buf_var = tk.IntVar(value=int(self.config.get("buffer_ms", DEFAULT_BUFFER_MS)))
        ttk.Scale(frm, from_=20, to=300, orient="horizontal", variable=self.buf_var,
                  command=self._show_buffer).grid(row=5, column=1, columnspan=2, sticky="we", **pad)
        self.lbl_buf = ttk.Label(frm, width=8)
        self.lbl_buf.grid(row=5, column=3, sticky="w", **pad)
        ttk.Label(frm, text="Menos = mas rapido. Si escuchas cortes o chasquidos, subelo.",
                  foreground="#777").grid(row=6, column=1, columnspan=3, sticky="w", padx=8)
        self._show_buffer()
        self._update_mode_widgets()

        btns = ttk.Frame(frm)
        btns.grid(row=7, column=0, columnspan=4, pady=(10, 6))
        self.btn_play = ttk.Button(btns, text="▶  Transmitir a Sonos", command=self.play, width=24)
        self.btn_play.grid(row=0, column=0, padx=6)
        self.btn_stop = ttk.Button(btns, text="■  Detener", command=self.stop, width=14, state="disabled")
        self.btn_stop.grid(row=0, column=1, padx=6)

        ttk.Label(frm, text="Volumen Sonos:").grid(row=8, column=0, sticky="w", **pad)
        self.vol_var = tk.IntVar(value=0)
        self.scale_vol = ttk.Scale(frm, from_=0, to=100, orient="horizontal",
                                   variable=self.vol_var, command=self.on_volume)
        self.scale_vol.grid(row=8, column=1, columnspan=2, sticky="we", **pad)
        self.lbl_vol = ttk.Label(frm, text="--", width=4)
        self.lbl_vol.grid(row=8, column=3, sticky="w", **pad)

        ttk.Label(frm, text="Nivel del PC:").grid(row=9, column=0, sticky="w", **pad)
        self.meter = ttk.Progressbar(frm, maximum=100, length=300)
        self.meter.grid(row=9, column=1, columnspan=3, sticky="we", **pad)

        self.status = tk.StringVar(value="Iniciando...")
        ttk.Label(frm, textvariable=self.status, foreground="#555", wraplength=460,
                  justify="left").grid(row=10, column=0, columnspan=4, sticky="w", padx=8, pady=(10, 0))

    def _show_buffer(self, _value=None):
        self.lbl_buf.config(text=f"{int(float(self.buf_var.get()))} ms")

    def _update_mode_widgets(self):
        is_mp3 = MODES[self.cb_mode.get()] == "mp3"
        self.cb_bitrate.config(state="readonly" if is_mp3 else "disabled")

    def set_status(self, text):
        self.status.set(text)

    def run_bg(self, work, done=None, error_prefix="Error"):
        """Ejecuta trabajo de red en segundo plano y vuelve al hilo de la UI."""
        def runner():
            try:
                result = work()
            except Exception as e:  # noqa: BLE001
                err = e
                self.root.after(0, lambda: self.set_status(f"{error_prefix}: {err}"))
                return
            if done:
                self.root.after(0, lambda: done(result))
        threading.Thread(target=runner, daemon=True).start()

    # -- dispositivos de captura --------------------------------------------
    def refresh_devices(self):
        if self.pipeline:
            self.set_status("Deten la transmision antes de actualizar los dispositivos.")
            return
        try:
            self.pa.terminate()
        except Exception:
            pass
        self.pa = pyaudio.PyAudio()   # nueva instancia para ver cambios de dispositivos
        self.devices, default_idx = list_loopback_devices(self.pa)
        names = [d["name"].replace(" [Loopback]", "") for d in self.devices]
        self.cb_device["values"] = names
        if not names:
            self.set_status("No se encontraron dispositivos de salida WASAPI.")
            return
        saved = self.config.get("device")
        idx = names.index(saved) if saved in names else default_idx
        self.cb_device.current(idx)

    # -- bocinas Sonos ------------------------------------------------------
    def discover(self):
        self.btn_discover.config(state="disabled")
        self.set_status("Buscando bocinas Sonos en la red...")

        def work():
            found = soco.discover(timeout=5) or set()
            return sorted(found, key=lambda s: s.player_name)

        def done(found):
            self.btn_discover.config(state="normal")
            # conserva las agregadas a mano
            known = {s.ip_address: s for s in self.speakers}
            for s in found:
                known[s.ip_address] = s
            saved_ip = self.config.get("speaker_ip")
            if saved_ip and saved_ip not in known and not found:
                try:
                    known[saved_ip] = soco.SoCo(saved_ip)
                except Exception:
                    pass
            self.speakers = list(known.values())
            self._fill_speakers()
            if self.speakers:
                self.set_status(f"Se encontraron {len(self.speakers)} bocina(s). "
                                f"Stream en el puerto {self.port}.")
            else:
                self.set_status("No se encontro ninguna bocina. Revisa que la PC este en la misma red "
                                "o escribe la IP de la bocina (app Sonos > Ajustes > Sistema > Acerca de).")

        def safe_work():
            try:
                return work()
            finally:
                self.root.after(0, lambda: self.btn_discover.config(state="normal"))

        self.run_bg(safe_work, done, "Error al buscar")

    def _fill_speakers(self):
        labels = []
        for s in self.speakers:
            try:
                labels.append(f"{s.player_name}  ({s.ip_address})")
            except Exception:
                labels.append(s.ip_address)
        self.cb_speaker["values"] = labels
        if not labels:
            return
        saved_ip = self.config.get("speaker_ip")
        idx = 0
        for i, s in enumerate(self.speakers):
            if s.ip_address == saved_ip:
                idx = i
        self.cb_speaker.current(idx)
        self.on_speaker_selected()

    def add_manual_ip(self):
        ip = self.ent_ip.get().strip()
        if not ip:
            return
        self.set_status(f"Conectando con {ip}...")

        def work():
            s = soco.SoCo(ip)
            _ = s.player_name  # valida que responda
            return s

        def done(s):
            self.speakers = [x for x in self.speakers if x.ip_address != s.ip_address] + [s]
            self.config["speaker_ip"] = s.ip_address
            self._fill_speakers()
            self.set_status(f"Bocina agregada: {s.player_name}")

        self.run_bg(work, done, f"No responde {ip}")

    def selected_speaker(self):
        i = self.cb_speaker.current()
        if i < 0 or i >= len(self.speakers):
            return None
        return self.speakers[i]

    def on_speaker_selected(self):
        spk = self.selected_speaker()
        if not spk:
            return
        self.run_bg(lambda: spk.group.volume, self._show_volume, "Volumen")

    def _show_volume(self, vol):
        self._setting_volume = True
        self.vol_var.set(int(vol))
        self.lbl_vol.config(text=str(int(vol)))
        self._setting_volume = False

    def on_volume(self, _value):
        if getattr(self, "_setting_volume", False):
            return
        vol = int(float(self.vol_var.get()))
        self.lbl_vol.config(text=str(vol))
        if self._vol_job:
            self.root.after_cancel(self._vol_job)
        self._vol_job = self.root.after(250, lambda: self._apply_volume(vol))

    def _apply_volume(self, vol):
        spk = self.selected_speaker()
        if spk:
            def work():
                spk.group.volume = vol
            self.run_bg(work, None, "Volumen")

    # -- reproducir / detener ------------------------------------------------
    def play(self):
        spk = self.selected_speaker()
        if not spk:
            messagebox.showwarning(APP_TITLE, "Primero elige una bocina Sonos.")
            return
        di = self.cb_device.current()
        if di < 0:
            messagebox.showwarning(APP_TITLE, "No hay dispositivo de audio para capturar.")
            return
        device = self.devices[di]
        bitrate = int(self.cb_bitrate.get().split()[0])
        fmt = MODES[self.cb_mode.get()]
        buffer_ms = int(float(self.buf_var.get()))

        # (re)inicia la captura
        self._stop_pipeline()
        try:
            self.pipeline = AudioPipeline(self.pa, device, fmt, bitrate, buffer_ms)
            self.pipeline.start()
        except Exception as e:  # noqa: BLE001
            self.pipeline = None
            messagebox.showerror(APP_TITLE, f"No se pudo capturar el audio:\n{e}")
            return
        self.server.pipeline = self.pipeline

        self.config.update({
            "speaker_ip": spk.ip_address,
            "device": self.cb_device.get(),
            "bitrate": self.cb_bitrate.get(),
            "mode": self.cb_mode.get(),
            "buffer_ms": buffer_ms,
        })
        self._save_config()

        self.btn_play.config(state="disabled")
        self.set_status("Enviando orden a la bocina...")

        def work():
            coord = spk.group.coordinator
            ip = local_ip_towards(coord.ip_address)
            # el parametro t evita que la bocina reutilice una conexion vieja
            url = f"http://{ip}:{self.port}{STREAM_PATHS[fmt]}?t={int(time.time())}"
            t0 = time.perf_counter()
            if fmt == "wav":
                coord.play_uri(url, title="Audio del PC", mime_type="audio/wav")
            else:
                coord.play_uri(url, title="Audio del PC", force_radio=True)
            # mide cuanto tarda en empezar a sonar
            started = None
            while time.perf_counter() - t0 < 15:
                state = coord.get_current_transport_info()["current_transport_state"]
                if state == "PLAYING":
                    started = time.perf_counter() - t0
                    break
                time.sleep(0.1)
            return coord, url, started

        def done(result):
            coord, url, started = result
            self.playing_on = coord
            self.btn_play.config(state="normal", text="↻  Reiniciar transmision")
            self.btn_stop.config(state="normal")
            when = f"empezo a sonar en {started:.1f} s" if started else "aun no confirma que este sonando"
            self.set_status(f"Transmitiendo a {coord.player_name} ({fmt.upper()}, bufer PC {buffer_ms} ms): "
                            f"{when}.\n{url}")

        def fail_safe():
            try:
                return work()
            except Exception:
                self.root.after(0, lambda: self.btn_play.config(state="normal"))
                raise

        self.run_bg(fail_safe, done, "La bocina no acepto el stream")

    def stop(self):
        coord = self.playing_on
        self.playing_on = None
        self.btn_stop.config(state="disabled")
        self.btn_play.config(text="▶  Transmitir a Sonos")
        if coord:
            self.run_bg(coord.stop, lambda _: self.set_status("Transmision detenida."), "Al detener")
        self._stop_pipeline()

    def _stop_pipeline(self):
        if self.pipeline:
            self.server.pipeline = None
            self.pipeline.stop()
            self.pipeline = None

    # -- refresco periodico --------------------------------------------------
    def _tick_ui(self):
        level = self.pipeline.level if self.pipeline else 0.0
        self.meter["value"] = min(100, level * 100)
        self.root.after(100, self._tick_ui)

    def on_close(self):
        if self.playing_on:
            try:
                self.playing_on.stop()
            except Exception:
                pass
        self._stop_pipeline()
        try:
            self.server.shutdown()
            self.pa.terminate()
        except Exception:
            pass
        self.root.destroy()


def main():
    root = tk.Tk()
    try:
        root.tk.call("tk", "scaling", 1.3)
    except Exception:
        pass
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
