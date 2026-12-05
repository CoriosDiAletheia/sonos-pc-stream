# Sonos PC Stream

Envía todo el sonido de tu PC (YouTube, Spotify web, juegos, lo que suene) a una bocina Sonos de tu red.

## Uso
1. Doble clic en **`Iniciar Sonos Stream.bat`**. La primera vez instala lo que falta y tarda un poco.
2. Elige la bocina (si no aparece, presiona **Buscar** o escribe su IP).
3. Presiona **▶ Transmitir a Sonos**.
4. Si Windows pregunta por el **Firewall**, permite el acceso en **redes privadas**. Si no, la bocina no podrá conectarse a la PC.

## Notas
- **Modo "Baja latencia (WAV)"** (recomendado): envía el audio sin comprimir. La Sonos lo trata como una canción y casi no lo guarda antes de reproducir: empieza a sonar en menos de 1 segundo. Usa unos 1.5 Mbps de tu red, que no es problema en una red de casa.
- **Modo "Ahorro de red (MP3)"**: la Sonos lo trata como una radio y guarda de 4 a 7 segundos antes de reproducir. Úsalo solo si el WiFi tiene problemas con el modo WAV.
- **Búfer de la PC** (20-300 ms): cuánto audio guarda la PC antes de enviarlo. Menos es más rápido. Si oyes cortes o chasquidos, súbelo un poco. Los cambios se aplican al presionar "Transmitir" o "Reiniciar transmisión".
- En modo WAV, la Sonos ve una "canción" de unas 6 horas. Si llegas a ese límite, presiona "Reiniciar transmisión".
- **"Audio a capturar"** es la salida de la PC que se envía. Si quieres que se escuche **solo en Sonos**, elige ahí una salida que no estés usando (por ejemplo, el HDMI del monitor) y ponla como predeterminada en Windows.
- Si la barra **"Nivel del PC"** no se mueve, el audio sale por otro dispositivo: cámbialo en la lista.
- Al cerrar la ventana, la bocina deja de reproducir.
- Si la bocina está agrupada, el audio suena en todo el grupo.
