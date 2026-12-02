"""Servidor Qwen para Transcriptor Studio. Ejecutar un solo worker."""
from __future__ import annotations
import base64, gc, io, os, secrets, threading, shutil, socket, tempfile, sys
from typing import Literal
from pathlib import Path
from urllib.parse import urlsplit
from starlette.background import BackgroundTask
from fastapi.responses import FileResponse
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field
SERVER_DIR = str(Path(__file__).resolve().parent)
if SERVER_DIR not in sys.path:
    sys.path.insert(0, SERVER_DIR)
from voice_library import VoiceLibrary, VOICE_PACKS

if os.environ.get('STUDIO_OFFLINE') == '1':
    os.environ['HF_HUB_OFFLINE'] = '1'

TOKEN = os.environ.get('STUDIO_TOKEN', '')
if len(TOKEN) < 24:
    raise RuntimeError('Define STUDIO_TOKEN con al menos 24 caracteres aleatorios.')
app = FastAPI(title='Transcriptor Studio · Servidor local', docs_url=None, redoc_url=None)
lock = threading.Lock()
loaded_model = None
loaded_mode = None
voice_library = VoiceLibrary()

class Speech(BaseModel):
    mode: Literal['design', 'clone']
    text: str = Field(min_length=1, max_length=12000)
    language: Literal['Auto','Spanish','English','Chinese','Japanese','Korean','German','French','Russian','Portuguese','Italian'] = 'Spanish'
    description: str = Field(default='', max_length=3000)
    reference_audio: str = Field(default='', max_length=11200000)
    reference_text: str = Field(default='', max_length=5000)
    profile_id: str = Field(default='', max_length=32)
    sample_index: int = Field(default=0, ge=0, le=4)
    speed: float = Field(default=1, ge=0.5, le=2)
    pause_ms: int = Field(default=250, ge=0, le=1500)

class VoiceSampleInput(BaseModel):
    audio_base64: str = Field(min_length=1, max_length=11200000)
    reference_text: str = Field(default='', max_length=5000)


class VoiceProfileInput(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    samples: list[VoiceSampleInput] = Field(min_length=1, max_length=5)
    authorized: bool = False


def authorize(header: str | None):
    if not header or not secrets.compare_digest(header, 'Bearer ' + TOKEN):
        raise HTTPException(401, 'Token de servidor incorrecto')

@app.middleware('http')
async def max_body(request, call_next):
    # Check before JSON parsing; chunked requests are explicitly rejected.
    raw = request.headers.get('content-length', '0')
    try:
        size = int(raw)
    except ValueError:
        return Response('Invalid content length', status_code=400)
    limit = 105 * 1024 * 1024 if request.url.path == '/transcribe' else 26 * 1024 * 1024
    if request.method == 'POST' and (size <= 0 or size > limit):
        return Response('Request size not supported', status_code=413)
    return await call_next(request)


class ImportURL(BaseModel):
    url: str = Field(min_length=10, max_length=4096)

def validate_import_url(value: str) -> str:
    parsed = urlsplit(value.strip())
    host = (parsed.hostname or '').lower().rstrip('.')
    allowed = ('youtube.com', 'youtu.be', 'facebook.com', 'fb.watch')
    if parsed.scheme != 'https' or not host or parsed.username or parsed.password:
        raise HTTPException(400, 'Usa un enlace HTTPS público de YouTube o Facebook.')
    if not any(host == domain or host.endswith('.' + domain) for domain in allowed):
        raise HTTPException(400, 'Por ahora solo se admiten enlaces de YouTube y Facebook.')
    try:
        addresses = {item[4][0] for item in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)}
        if not addresses or any(not __import__('ipaddress').ip_address(ip).is_global for ip in addresses):
            raise HTTPException(400, 'El enlace no apunta a un servidor público.')
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(400, 'No se pudo validar el dominio del enlace.') from exc
    return value.strip()

@app.post('/import-url')
def import_url(data: ImportURL, authorization: str | None = Header(None)):
    authorize(authorization)
    url = validate_import_url(data.url)
    folder = Path(tempfile.mkdtemp(prefix='transcriptor-import-'))
    try:
        import yt_dlp
        max_bytes = 100 * 1024 * 1024
        def progress(hook):
            if hook.get('status') == 'downloading':
                if int(hook.get('downloaded_bytes') or 0) > max_bytes:
                    raise RuntimeError('La descarga superó el límite temporal de 100 MB.')
                if shutil.disk_usage(folder).free < 100 * 1024 * 1024:
                    raise RuntimeError('Queda poco espacio libre; se canceló la descarga.')
        options = {
            'format': 'bestaudio/best',
            'outtmpl': str(folder / 'media.%(ext)s'),
            'noplaylist': True,
            'quiet': True,
            'no_warnings': True,
            'restrictfilenames': True,
            'socket_timeout': 30,
            'retries': 2,
            'fragment_retries': 2,
            'max_filesize': max_bytes,
            'progress_hooks': [progress],
        }
        with yt_dlp.YoutubeDL(options) as downloader:
            info = downloader.extract_info(url, download=True)
            candidates = [info.get('filepath')]
            candidates.extend(item.get('filepath') for item in (info.get('requested_downloads') or []))
            try:
                candidates.append(downloader.prepare_filename(info))
            except Exception:
                pass
        media = next((Path(item) for item in candidates if item and Path(item).is_file()), None)
        if media is None:
            matches = [item for item in folder.iterdir() if item.is_file()]
            media = matches[0] if len(matches) == 1 else None
        if media is None or media.stat().st_size == 0:
            raise HTTPException(502, 'La plataforma no entregó un archivo descargable.')
        if media.stat().st_size > max_bytes:
            raise HTTPException(413, 'El contenido supera el límite temporal de 100 MB.')
        safe_name = 'contenido' + (media.suffix.lower() or '.media')
        return FileResponse(
            media,
            media_type='application/octet-stream',
            filename=safe_name,
            background=BackgroundTask(shutil.rmtree, folder, ignore_errors=True),
        )
    except HTTPException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    except Exception as exc:
        shutil.rmtree(folder, ignore_errors=True)
        detail = str(exc).strip()
        raise HTTPException(
            502,
            'No se pudo descargar ese enlace. Puede ser privado, estar restringido o requerir acceso. '
            'También puedes importar el archivo manualmente. ' + detail[:500],
        ) from exc

@app.get('/live')
def live():
    """Sonda mínima para Docker/proxy; no revela motores ni configuración."""
    return {'ok': True}

@app.get('/health')
def health(authorization: str | None = Header(None)):
    authorize(authorization)
    return {'ok': True, 'loaded': loaded_mode, 'engine': 'Servidor propio', 'version': 2, 'capabilities':['transcribe','generate','design','clone'], 'text_model':os.environ.get('STUDIO_TEXT_MODEL','qwen3:4b'), 'asr_model':os.environ.get('STUDIO_ASR_MODEL','small')}

def release_voice():
    global loaded_model, loaded_mode
    if loaded_model is not None:
        loaded_model = None
        loaded_mode = None
        gc.collect()
        try:
            import torch
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except ImportError:
            pass

def get_model(mode):
    global loaded_model, loaded_mode
    if loaded_mode == mode and loaded_model is not None:
        return loaded_model
    import torch
    from qwen_tts import Qwen3TTSModel
    loaded_model = None
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()
    pack_key = 'voice-design' if mode == 'design' else 'clone-base'
    pack_path = voice_library.pack_path(pack_key)
    repo_id = ('Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign' if mode == 'design'
               else os.environ.get('STUDIO_CLONE_MODEL', 'Qwen/Qwen3-TTS-12Hz-0.6B-Base'))
    if pack_path.is_dir() and any(pack_path.rglob('*.safetensors')):
        model_id = str(pack_path)
    elif Path(repo_id).is_dir():
        model_id = repo_id
    else:
        # Never start a multi-GB download as a side effect of pressing Generate.
        # The user downloads packs explicitly from the voice library.
        try:
            from huggingface_hub import snapshot_download
            model_id = snapshot_download(repo_id=repo_id, local_files_only=True)
        except Exception as exc:
            raise RuntimeError('El modelo no está descargado. Abre Biblioteca local de voces y pulsa Descargar antes de generar sin conexión.') from exc
    device = os.environ.get('STUDIO_DEVICE', 'cuda:0' if torch.cuda.is_available() else 'cpu')
    loaded_model = Qwen3TTSModel.from_pretrained(
        model_id, device_map=device,
        dtype=torch.float32 if device == 'cpu' else torch.bfloat16,
        attn_implementation='sdpa')
    loaded_mode = mode
    return loaded_model

def chunks(text, limit=600):
    result = []
    while len(text) > limit:
        cut = max(text.rfind('\n', 0, limit), text.rfind('. ', 0, limit), text.rfind(' ', 0, limit))
        if cut < limit // 2:
            cut = limit
        else:
            cut += 1
        result.append(text[:cut]); text = text[cut:]
    if text:
        result.append(text)
    return result

@app.get('/voices/catalog')
def voices_catalog(authorization: str | None = Header(None)):
    authorize(authorization)
    return {'offline': os.environ.get('STUDIO_OFFLINE') == '1',
            'profiles': voice_library.list_profiles(),
            'packs': voice_library.pack_status()}


@app.get('/voices/profiles')
def list_voice_profiles(authorization: str | None = Header(None)):
    authorize(authorization)
    return {'profiles': voice_library.list_profiles()}


@app.post('/voices/profiles')
def create_voice_profile(data: VoiceProfileInput, authorization: str | None = Header(None)):
    authorize(authorization)
    if not data.authorized:
        raise HTTPException(400, 'Confirma que tienes permiso para guardar y utilizar esta voz.')
    try:
        import soundfile as sf
        checked = []
        for sample in data.samples:
            raw = base64.b64decode(sample.audio_base64, validate=True)
            if not raw or len(raw) > 8 * 1024 * 1024:
                raise ValueError('Cada audio debe ocupar como máximo 8 MB.')
            audio, rate = sf.read(io.BytesIO(raw), dtype='float32', always_2d=True)
            duration = len(audio) / rate
            if not 3 <= duration <= 30:
                raise ValueError('Cada muestra debe durar entre 3 y 30 segundos.')
            checked.append({'audio_base64': sample.audio_base64,
                            'duration_seconds': round(duration, 3),
                            'reference_text': sample.reference_text})
        return voice_library.create_profile(data.name, checked)
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(400, 'No se pudo leer el audio. Usa WAV o FLAC compatible.') from exc


@app.post('/voices/profiles/{profile_id}/samples')
def add_voice_profile_sample(profile_id: str, data: VoiceSampleInput, authorization: str | None = Header(None)):
    authorize(authorization)
    try:
        import soundfile as sf
        raw = base64.b64decode(data.audio_base64, validate=True)
        if not raw or len(raw) > 8 * 1024 * 1024:
            raise ValueError('La muestra debe ocupar como máximo 8 MB.')
        audio, rate = sf.read(io.BytesIO(raw), dtype='float32', always_2d=True)
        duration = len(audio) / rate
        if not 3 <= duration <= 30:
            raise ValueError('La muestra debe durar entre 3 y 30 segundos.')
        return voice_library.add_sample(profile_id, {
            'audio_base64': data.audio_base64,
            'duration_seconds': round(duration, 3),
            'reference_text': data.reference_text,
        })
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(400, 'No se pudo leer el audio. Usa WAV o FLAC compatible.') from exc


@app.delete('/voices/profiles/{profile_id}')
def delete_voice_profile(profile_id: str, authorization: str | None = Header(None)):
    authorize(authorization)
    try:
        voice_library.delete_profile(profile_id)
        return {'deleted': True, 'id': profile_id}
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(404, str(exc)) from exc


@app.post('/voices/models/{pack_key}/download')
def download_voice_pack(pack_key: str, authorization: str | None = Header(None)):
    authorize(authorization)
    if pack_key not in VOICE_PACKS:
        raise HTTPException(404, 'Paquete de voz desconocido.')
    if not lock.acquire(blocking=False):
        raise HTTPException(429, 'El servidor está ocupado. Inténtalo después.')
    try:
        release_voice()
        destination = voice_library.pack_path(pack_key)
        destination.mkdir(parents=True, exist_ok=True)
        from huggingface_hub import snapshot_download
        offline = os.environ.get('STUDIO_OFFLINE') == '1'
        try:
            snapshot_download(
                repo_id=VOICE_PACKS[pack_key]['repo_id'],
                local_dir=str(destination),
                local_files_only=offline,
            )
        except Exception as exc:
            if offline:
                raise HTTPException(409, 'El paquete no está completo en este dispositivo y el modo sin conexión impide descargarlo.') from exc
            raise HTTPException(502, 'No se pudo descargar el paquete de voz: ' + str(exc)[:300]) from exc
        status = next(item for item in voice_library.pack_status() if item['id'] == pack_key)
        if not status['installed']:
            raise HTTPException(502, 'La descarga terminó, pero no se encontraron los pesos del modelo.')
        return {'downloaded': True, 'pack': status}
    finally:
        lock.release()


@app.post('/synthesize')
def synthesize(data: Speech, authorization: str | None = Header(None)):
    authorize(authorization)
    if not data.text.strip():
        raise HTTPException(400, 'Agrega texto para generar la narración.')
    if not lock.acquire(blocking=False):
        raise HTTPException(429, 'El servidor ya está generando otra voz. Inténtalo después.')
    try:
        import numpy as np
        import soundfile as sf
        import librosa
        model = None
        prompt = None
        if data.mode == 'clone':
            try:
                if data.profile_id:
                    raw, saved_reference_text = voice_library.get_sample(data.profile_id, data.sample_index)
                    reference_text = data.reference_text.strip() or saved_reference_text
                else:
                    raw = base64.b64decode(data.reference_audio, validate=True)
                    reference_text = data.reference_text.strip()
                if len(raw) > 8 * 1024 * 1024:
                    raise ValueError('máximo 8 MB')
                ref, rate = sf.read(io.BytesIO(raw), dtype='float32', always_2d=True)
                duration = len(ref) / rate
                if not 3 <= duration <= 30:
                    raise ValueError('la muestra debe durar de 3 a 30 segundos')
                ref = ref.mean(axis=1)
            except Exception as exc:
                raise HTTPException(400, 'Referencia inválida: selecciona una muestra WAV/FLAC de 3–30 s o crea un perfil válido. ' + str(exc)) from exc
            model = get_model(data.mode)
            prompt = model.create_voice_clone_prompt(
                ref_audio=(ref, rate), ref_text=reference_text or None,
                x_vector_only_mode=not bool(reference_text))
        elif not data.description.strip():
            raise HTTPException(400, 'Describe la voz que quieres crear')
        if model is None:
            model = get_model(data.mode)
        segments = []
        rate_out = None
        # Design is independent per segment; use a short audition and clone it
        # afterwards if consistent long narration is required.
        for part in chunks(data.text):
            if data.mode == 'design':
                wavs, sr = model.generate_voice_design(
                    text=part, language=data.language, instruct=data.description)
            else:
                wavs, sr = model.generate_voice_clone(
                    text=part, language=data.language, voice_clone_prompt=prompt)
            samples = np.asarray(wavs[0], dtype=np.float32).reshape(-1)
            if data.speed != 1:
                samples = librosa.effects.time_stretch(samples, rate=data.speed)
            if rate_out is not None and rate_out != sr:
                raise RuntimeError('Cambió la frecuencia de audio')
            rate_out = sr
            if segments and data.pause_ms:
                segments.append(np.zeros(int(sr * data.pause_ms / 1000), dtype=np.float32))
            segments.append(samples)
        audio = np.concatenate(segments)
        out = io.BytesIO()
        sf.write(out, audio, rate_out, format='WAV', subtype='PCM_16')
        return Response(out.getvalue(), media_type='audio/wav', headers={'X-Voice-Origin': 'synthetic'})
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(500, 'No se pudo generar: ' + str(exc)) from exc
    finally:
        lock.release()

# Local processing: no OpenAI calls and no automatic cloud fallback.
import json, tempfile, urllib.request, urllib.error
from fastapi import Request
from starlette.concurrency import run_in_threadpool

class Generate(BaseModel):
    instructions: str = Field(min_length=1, max_length=10000)
    input: str = Field(min_length=1, max_length=60000)

@app.post('/generate')
def generate_local(data: Generate, authorization: str | None = Header(None)):
    authorize(authorization)
    if not lock.acquire(blocking=False):
        raise HTTPException(429, 'El servidor está ocupado; vuelve a intentarlo después.')
    try:
        release_voice()
        # Ollama must be installed on the server. Model selection is server-owned.
        endpoint = os.environ.get('STUDIO_OLLAMA_URL', 'http://127.0.0.1:11434').rstrip('/')
        payload = json.dumps({'model': os.environ.get('STUDIO_TEXT_MODEL', 'qwen3:4b'),
            'messages': [{'role':'system', 'content':data.instructions}, {'role':'user', 'content':data.input}],
            'stream':False, 'format':'json', 'think':False, 'keep_alive':0,
            'options':{'temperature':0.15, 'num_ctx':32768, 'num_predict':12000}}).encode()
        req = urllib.request.Request(endpoint+'/api/chat', data=payload, headers={'Content-Type':'application/json'})
        try:
            with urllib.request.urlopen(req, timeout=1800) as response:
                body = response.read(4*1024*1024+1)
            if len(body)>4*1024*1024:
                raise HTTPException(502, 'Respuesta local demasiado grande')
            result=json.loads(body)
        except urllib.error.HTTPError as exc:
            raise HTTPException(502, 'Ollama respondió HTTP '+str(exc.code)+'. Comprueba que el modelo local esté descargado.') from exc
        except urllib.error.URLError as exc:
            raise HTTPException(503, 'No se puede conectar con Ollama. Instálalo e inicia su servicio en el servidor.') from exc
        if result.get('done_reason') == 'length' or not result.get('done',False):
            raise HTTPException(422, 'El modelo local no terminó. Divide el texto en partes más pequeñas.')
        text=result.get('message',{}).get('content','')
        if not text.strip():
            raise HTTPException(502, 'El modelo local no devolvió texto')
        try:
            json.loads(text)
        except ValueError as exc:
            raise HTTPException(502, 'El modelo local devolvió JSON inválido. Prueba otra vez o usa un modelo mayor.') from exc
        return {'text':text, 'engine':'Ollama', 'model':os.environ.get('STUDIO_TEXT_MODEL','qwen3:4b')}
    finally:
        lock.release()

@app.post('/transcribe')
async def transcribe_local(request: Request, authorization: str | None = Header(None)):
    authorize(authorization)
    if not lock.acquire(blocking=False):
        raise HTTPException(429, 'El servidor está ocupado; vuelve a intentarlo después.')
    path=None
    try:
        # Bound the actual streamed body, not only the claimed Content-Length.
        with tempfile.NamedTemporaryFile(suffix='.media', delete=False) as temp:
            path=temp.name
            length=0
            async for chunk in request.stream():
                length+=len(chunk)
                if length>100*1024*1024:
                    raise HTTPException(413, 'El máximo de esta versión es 100 MB por archivo.')
                temp.write(chunk)
        if length==0:
            raise HTTPException(400, 'El archivo está vacío')
        def infer():
            release_voice()
            from faster_whisper import WhisperModel
            device=os.environ.get('STUDIO_ASR_DEVICE','cpu')
            model=WhisperModel(os.environ.get('STUDIO_ASR_MODEL','small'), device=device,
                compute_type=os.environ.get('STUDIO_ASR_COMPUTE','int8' if device=='cpu' else 'float16'),
                local_files_only=os.environ.get('STUDIO_OFFLINE','0')=='1')
            try:
                segments,info=model.transcribe(path,beam_size=5,vad_filter=True)
                rows=[]
                parts=[]
                for segment in segments:
                    phrase=(segment.text or '').strip()
                    if phrase:
                        parts.append(phrase)
                        rows.append({'start':round(float(segment.start),3),'end':round(float(segment.end),3),'text':phrase})
                text=' '.join(parts).strip()
                return {'text':text,'language':info.language,'engine':'faster-whisper','segments':rows}
            finally:
                del model
                gc.collect()
        result = await run_in_threadpool(infer)
        if not result['text']:
            raise HTTPException(422, 'No se detectó voz. Prueba un archivo donde se escuche a alguien hablar.')
        return result
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(500, 'No se pudo transcribir localmente: '+str(exc)) from exc
    finally:
        if path:
            try:os.unlink(path)
            except OSError:pass
        lock.release()

@app.get('/diagnostics')
def diagnostics(authorization: str | None = Header(None)):
    """Read-only setup checks. Does not download models or claim inference works."""
    authorize(authorization)
    import importlib.util
    from pathlib import Path
    dependencies = {name: importlib.util.find_spec(name) is not None
                    for name in ['faster_whisper', 'qwen_tts', 'torch', 'soundfile']}
    text_model = os.environ.get('STUDIO_TEXT_MODEL', 'qwen3:4b')
    asr_model = os.environ.get('STUDIO_ASR_MODEL', 'small')
    ollama = {'reachable': False, 'model_found': False}
    try:
        endpoint = os.environ.get('STUDIO_OLLAMA_URL', 'http://127.0.0.1:11434').rstrip('/')
        with urllib.request.urlopen(endpoint + '/api/tags', timeout=5) as response:
            payload = json.loads(response.read(1024*1024))
        names = [item.get('name','') for item in payload.get('models', [])]
        ollama = {'reachable': True, 'model_found': text_model in names or text_model+':latest' in names}
    except Exception:
        pass
    def cached(repo, kind):
        try:
            if Path(repo).is_dir():
                path = Path(repo)
            else:
                from huggingface_hub import snapshot_download
                path = Path(snapshot_download(repo, local_files_only=True))
            if kind == 'asr':
                return (path/'model.bin').is_file()
            shards = list(path.glob('*.safetensors'))
            if not shards:
                return False
            index = path/'model.safetensors.index.json'
            if index.is_file():
                expected = set(json.loads(index.read_text()).get('weight_map',{}).values())
                if not expected or not all((path/name).is_file() for name in expected):
                    return False
            return all(p.stat().st_size > 0 for p in shards)
        except Exception:
            return False
    asr_repo = asr_model if '/' in asr_model or Path(asr_model).is_dir() else 'Systran/faster-whisper-'+asr_model
    found = {'asr':cached(asr_repo,'asr'),
             'voice_design':cached('Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign','voice'),
             'voice_clone':cached(os.environ.get('STUDIO_CLONE_MODEL','Qwen/Qwen3-TTS-12Hz-0.6B-Base'),'voice')}
    lines = ['Dependencias: '+(', '.join(k for k,v in dependencies.items() if not v) or 'instaladas')+'.',
             'Ollama: '+('conectado' if ollama['reachable'] else 'no responde')+'; modelo de texto '+text_model+': '+('encontrado' if ollama['model_found'] else 'no encontrado')+'.',
             'Whisper '+asr_model+': '+('archivo de modelo encontrado' if found['asr'] else 'modelo no encontrado en caché')+'.',
             'Qwen diseño: '+('pesos encontrados' if found['voice_design'] else 'pesos no encontrados')+'; clonación: '+('pesos encontrados' if found['voice_clone'] else 'pesos no encontrados')+'.',
             'Estos controles no prueban la inferencia ni todos los archivos auxiliares de los modelos.']
    if not all(dependencies.values()):lines[0]='Faltan dependencias: '+', '.join(k for k,v in dependencies.items() if not v)+'.'
    return {'ok':True, 'text_model':text_model,'asr_model':asr_model,
            'dependencies':dependencies,'ollama':ollama,'cached_weights':found,
            'inference_verified':False,'summary':'\n'.join(lines)}
