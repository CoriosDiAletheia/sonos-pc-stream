<p align="center">
  <img src="assets/banner.gif" alt="Sonos PC Stream — stream your Windows PC audio to Sonos with less than 1 second of delay" width="100%">
</p>

<p align="center">
  <img alt="Platform" src="https://img.shields.io/badge/platform-Windows%2010%20%7C%2011-0078D6">
  <img alt="Python" src="https://img.shields.io/badge/python-3.9%2B-3776AB">
  <img alt="License" src="https://img.shields.io/badge/license-MIT-green">
</p>

# Sonos PC Stream

**Send whatever your Windows PC is playing to your Sonos speakers: YouTube, Spotify web, a browser tab, a game, anything. It takes one click and adds less than a second of delay.**

Sonos has no built-in way to use a speaker as a PC audio output. The usual workarounds need a Line-In capable device, an AirPlay bridge, or paid software, and most of them add 3 to 7 seconds of delay. Sonos PC Stream is a small, open-source Python app that captures your system audio and streams it straight to any Sonos speaker on your local network. You don't need extra hardware, cables, or accounts.

## Features

- 🔊 **Streams all system audio.** It captures the PC's output mix with WASAPI loopback, so every app is included.
- ⚡ **Low latency, about 0.5 s.** The audio is sent as uncompressed WAV, which Sonos plays almost immediately (see [why](#why-is-it-fast)).
- 🔍 **Finds your speakers automatically.** It discovers them on your network, and you can also type a speaker's IP address by hand.
- 🎚️ **Remote volume control** for the speaker, or for the whole group if it is grouped.
- 🧩 **Adjustable PC buffer (20–300 ms)** to trade a little latency for robustness on busy Wi-Fi.
- 📉 **No delay build-up over time.** If the PC and speaker clocks drift apart, old audio is dropped so the delay stays constant.
- 📻 **Optional MP3 mode** that uses less bandwidth on weak networks.
- 🎛️ **Handles surround output.** 5.1 and 7.1 devices are downmixed to stereo, and 96/192 kHz devices are converted automatically.
- 💾 **Remembers your last speaker, device and settings.**

## Quick start

1. Install **Python 3.9+** from [python.org](https://www.python.org/downloads/). During setup, tick *"Add python.exe to PATH"* or keep the *py launcher* selected.
2. Download this repository (**Code → Download ZIP**) and extract it.
3. Double-click **`Iniciar Sonos Stream.bat`**.
   The first run creates a private virtual environment and installs the dependencies, which takes about a minute. Later runs start instantly.
4. Pick your speaker and press **▶ Transmitir a Sonos** ("Stream to Sonos").
5. When Windows Firewall asks, allow access on **private networks**. Your Sonos speaker has to connect to your PC to pull the audio.

> The interface is currently in Spanish. Here is a short glossary:
> *Bocina* = speaker · *Buscar* = search · *Audio a capturar* = audio source · *Modo* = mode · *Búfer de la PC* = PC buffer · *Transmitir* = stream · *Detener* = stop · *Volumen* = volume · *Nivel del PC* = PC level meter.

### Manual install

```powershell
git clone https://github.com/CoriosDiAletheia/sonos-pc-stream.git
cd sonos-pc-stream
py -3 -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
.\.venv\Scripts\python sonos_stream.py
```

## How it works

```
┌──────────────── Windows PC ───────────────┐                ┌──── Sonos ────┐
│ any app ─► output mix ─► WASAPI loopback  │                │               │
│                              │            │   HTTP (LAN)   │   pulls the   │
│              steady 10 ms clock + buffer  │ ─────────────► │   stream and  │
│                              │            │  /stream.wav   │   plays it    │
│              WAV (or MP3) ─► HTTP server  │                │               │
└───────────────────────────────────────────┘                └───────────────┘
              ▲                                                     ▲
              └────────── UPnP "play this URL" (SoCo) ──────────────┘
```

1. **Capture.** [PyAudioWPatch](https://github.com/s0d3s/PyAudioWPatch) opens the WASAPI loopback of the selected output device.
2. **Steady clock.** Windows sends no audio at all while the PC is silent. The app has its own 10 ms clock that fills those gaps with silence, so the speaker always gets a continuous stream and never drops the connection.
3. **Serve.** A small built-in HTTP server sends the stream to anyone on your LAN who requests it.
4. **Play.** [SoCo](https://github.com/SoCo/SoCo) tells the speaker (or the coordinator of its group) to play that URL over UPnP.

## Why is it fast?

Most PC-to-Sonos tools send MP3 as an internet radio stream. In radio mode Sonos fills a large buffer before it starts playing. Sending uncompressed WAV as a regular track avoids that. Here is what it took a Sonos speaker on firmware 98.0 to start playing:

| Stream type | Startup buffering on the speaker |
|---|---|
| MP3 320 kbps, radio mode | 4.1 s |
| MP3 128 kbps, radio mode | 6.6 s |
| **WAV 48 kHz / 16-bit, track mode** | **0.37 s** |

WAV uses about 1.5 Mbps, which any home network handles easily. If your Wi-Fi struggles, switch the *Modo* setting to MP3.

## Settings

| Setting | What it does |
|---|---|
| **Modo** (mode) | *Baja latencia (WAV)*: about 0.5 s of delay, about 1.5 Mbps. *Ahorro de red (MP3)*: about 5 s of delay, 128–320 kbps. |
| **Búfer de la PC** (PC buffer) | How much audio the PC holds before sending it. Lower values are faster. If you hear crackles or dropouts, raise it. The default is 60 ms. |
| **Audio a capturar** (audio source) | Which Windows output device to capture. It defaults to your current default output. |
| **Calidad MP3** (MP3 quality) | The bitrate, used only in MP3 mode. |

Changes apply the next time you press *Transmitir* or *Reiniciar transmisión* (restart stream).

## Tips & troubleshooting

- **To hear audio only on Sonos and not on the PC:** make an output you don't use (for example your monitor's HDMI audio) the Windows default, and select it as the audio source.
- **No speakers found:** make sure the PC is on the same network and subnet as Sonos, then type the speaker's IP. You can find it in the Sonos app under *Settings → System → About My System*.
- **The level meter doesn't move:** your audio is going to a different device. Pick it under *Audio a capturar*.
- **The speaker can't connect:** allow Python through Windows Firewall on private networks. The app listens on the first free port between 8090 and 8099.
- **Crackles:** raise the PC buffer to 100–150 ms, or use a wired connection or a stronger Wi-Fi signal.

## Limitations

- **Windows only**, because it relies on WASAPI loopback.
- Each stream is plain HTTP on your LAN and is not encrypted. Anyone on your network who knows the URL can listen while it is running.
- In WAV mode the speaker sees a "track" of about 6 hours. If you reach that, press *Reiniciar transmisión*.
- About 0.5 s of delay remains, and the speaker decides it. That is fine for music, but you may notice it with video lip-sync or in games.

## Dependencies

- [SoCo](https://github.com/SoCo/SoCo) controls Sonos over UPnP.
- [PyAudioWPatch](https://github.com/s0d3s/PyAudioWPatch) is a PortAudio fork with WASAPI loopback.
- [lameenc](https://github.com/chrisstaite/lameenc) provides LAME MP3 encoding.
- [NumPy](https://numpy.org/)

## Disclaimer

This is an independent, community project. It is not affiliated with, endorsed by, or sponsored by Sonos, Inc. "Sonos" is a trademark of Sonos, Inc. and is used here only to describe compatibility.

## License

[MIT](LICENSE)
