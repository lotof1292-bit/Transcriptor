# Transcriptor

Aplicación de escritorio para convertir audio, video y enlaces compatibles en texto, generar resúmenes y traducir resultados sin depender de servicios de IA en la nube.

## Características

- Transcripción local con Whisper mediante `faster-whisper`.
- Compatibilidad con MP3, WAV, M4A, AAC, FLAC, OGG, MP4, MKV, MOV y WEBM.
- Procesamiento de enlaces públicos compatibles con `yt-dlp`.
- Resúmenes orientados a ideas principales, acuerdos y tareas, cifras, fechas o argumentos.
- Traducción local con un modelo Qwen 3 cuantizado.
- Búsqueda, sustitución o eliminación de palabras completas en los resultados.
- Comprobación y descarga de actualizaciones desde GitHub Releases.

Los modelos y el texto procesado permanecen en el equipo. No se necesita una API key para transcribir, resumir o traducir.

## Instalación para desarrollo

Requisitos: Windows, Python 3.10 o posterior y FFmpeg disponible en el sistema.

```powershell
git clone https://github.com/lotof1292-bit/Transcriptor.git
cd Transcriptor
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python main.py
```

## Importación temporal de enlaces

La aplicación acepta enlaces públicos compatibles con `yt-dlp`. Al transcribir una URL:

1. Valida que el enlace sea HTTP o HTTPS y no apunte a una dirección local.
2. Descarga un único elemento (no una lista completa) en una carpeta temporal.
3. Limita la descarga a 1 GB y cancela si el espacio libre baja de 100 MB.
4. Si FFmpeg está instalado, prepara un WAV mono de 16 kHz para Whisper.
5. Elimina los archivos temporales al finalizar la transcripción o si ocurre un error.

Los enlaces privados, que requieren iniciar sesión, DRM o restricciones de la plataforma pueden fallar. En ese caso, importa un archivo al que tengas acceso y permiso de uso. La extracción depende de los cambios de cada plataforma y de la versión de `yt-dlp`.

Para ejecutar las pruebas de validación de enlaces desde el entorno de desarrollo:

```powershell
python -m unittest discover -s tests -v
```

## Modelos locales

La primera transcripción descarga el modelo Whisper seleccionado. Las funciones de resumen y traducción descargan una vez el modelo `Qwen3-0.6B-Q4_K_M.gguf` y lo guardan en `%LOCALAPPDATA%\Transcriptor\models`. Los usos posteriores pueden funcionar sin conexión.

## Distribución para Windows

Las versiones publicadas se entregan como un paquete ZIP autocontenido. Extrae todo el contenido en una carpeta y ejecuta `Transcriptor.exe`; el ejecutable necesita los archivos incluidos junto a él.

Consulta las versiones disponibles en [GitHub Releases](https://github.com/lotof1292-bit/Transcriptor/releases).

## Consideraciones

- El tiempo de procesamiento depende del modelo elegido, la duración del contenido y el hardware disponible.
- Los enlaces dependen de las reglas y cambios de cada plataforma; el contenido con autenticación o restricciones puede no estar disponible.
- Las carpetas de transcripciones, modelos y archivos temporales se mantienen fuera del repositorio para proteger datos personales y evitar binarios de gran tamaño.

## Estado

Versión de aplicación: `1.1.3`. Proyecto activo para Windows.
