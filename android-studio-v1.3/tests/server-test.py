"""Protocol tests only: Qwen inference is mocked, no model downloaded."""
import os, sys, io, base64, importlib.util, types, tempfile
from pathlib import Path
os.environ['STUDIO_TOKEN'] = 'test-token-32-characters-long-abc'
voice_test_dir = tempfile.TemporaryDirectory()
os.environ['STUDIO_VOICE_HOME'] = voice_test_dir.name
spec=importlib.util.spec_from_file_location('studio_server',Path(__file__).resolve().parents[1] / 'server' / 'server.py')
m=importlib.util.module_from_spec(spec);sys.modules['studio_server']=m;spec.loader.exec_module(m)
from fastapi.testclient import TestClient
import numpy as np
import soundfile as sf
class MockModel:
    def generate_voice_design(self, **kw):
        assert kw['language']=='Spanish'
        return [np.zeros(8000,dtype=np.float32)],16000
    def create_voice_clone_prompt(self, **kw):
        assert kw['ref_audio'][0].shape[0] == 48000
        return ['prompt']
    def generate_voice_clone(self, **kw):
        assert kw['voice_clone_prompt']==['prompt']
        return [np.zeros(8000,dtype=np.float32)],16000
m.get_model=lambda mode:MockModel()
sys.modules['librosa']=types.SimpleNamespace(effects=types.SimpleNamespace(time_stretch=lambda a,rate:a))
c=TestClient(m.app);h={'Authorization':'Bearer '+os.environ['STUDIO_TOKEN']}
assert c.get('/live').status_code==200 and c.get('/live').json()=={'ok':True}
assert c.get('/health').status_code==401
assert c.get('/health',headers=h).json()['ok'] is True
assert c.post('/synthesize',headers=h,json={'mode':'design','text':'Hola','description':''}).status_code==400
r=c.post('/synthesize',headers=h,json={'mode':'design','text':'Hola mundo','description':'Voz cálida'})
assert r.status_code==200 and r.content.startswith(b'RIFF'),r.text
r=c.post('/synthesize',headers=h,json={'mode':'design','text':'Hola','description':'Voz cálida','language':'Klingon'})
assert r.status_code==422
b=io.BytesIO();sf.write(b,np.zeros(48000,dtype=np.float32),16000,format='WAV')
ref=base64.b64encode(b.getvalue()).decode()
r=c.post('/synthesize',headers=h,json={'mode':'clone','text':'Hola','reference_audio':ref,'reference_text':'Muestra de voz'})
assert r.status_code==200 and r.content.startswith(b'RIFF'),r.text
profile_response=c.post('/voices/profiles',headers=h,json={'name':'Voz de prueba','samples':[{'audio_base64':ref,'reference_text':'Muestra de voz'}],'authorized':True})
assert profile_response.status_code==200,profile_response.text
profile_id=profile_response.json()['id']
assert c.get('/voices/profiles',headers=h).json()['profiles'][0]['sample_count']==1
r=c.post('/voices/profiles/'+profile_id+'/samples',headers=h,json={'audio_base64':ref,'reference_text':'Segunda muestra'})
assert r.status_code==200 and r.json()['sample_count']==2,r.text
r=c.post('/synthesize',headers=h,json={'mode':'clone','text':'Hola desde perfil','profile_id':profile_id,'sample_index':1})
assert r.status_code==200 and r.content.startswith(b'RIFF'),r.text
assert c.delete('/voices/profiles/'+profile_id,headers=h).json()['deleted'] is True
assert c.get('/voices/profiles',headers=h).json()['profiles']==[]
assert c.post('/voices/profiles',headers=h,json={'name':'No autorizada','samples':[{'audio_base64':ref}],'authorized':False}).status_code==400
assert c.post('/synthesize',headers=h,json={'mode':'clone','text':'Hola','reference_audio':'not-base64'}).status_code==400
assert c.post('/synthesize',headers=h,json={'mode':'clone','text':'x'*12001}).status_code==422
m.lock.acquire()
try: assert c.post('/synthesize',headers=h,json={'mode':'design','text':'Hola','description':'voz'}).status_code==429
finally:m.lock.release()
assert ''.join(m.chunks('Uno. Dos. '+'Texto largo. '*200)) == 'Uno. Dos. '+'Texto largo. '*200
print('PASS server contract: public liveness, protected health, design/clone WAV, reusable voice profiles with multiple samples, consent, invalid inputs and concurrency. Inference mocked.')

# Local text endpoint: mock only the actual Ollama inference transport.
class OllamaResult:
    def __enter__(self): return self
    def __exit__(self,*a): pass
    def read(self,*a):
        import json
        return json.dumps({'done':True,'done_reason':'stop','message':{'content':'{"text":"Hola"}'}}).encode()
import json
old_open=m.urllib.request.urlopen
captured=[]
def fake_open(req,timeout):
    captured.append((req.full_url,json.loads(req.data)))
    return OllamaResult()
m.urllib.request.urlopen=fake_open
try:
    r=c.post('/generate',headers=h,json={'instructions':'Devuelve JSON','input':'Hola'})
    assert r.status_code==200,r.text
    assert json.loads(r.json()['text'])['text']=='Hola'
    assert captured[0][0]=='http://127.0.0.1:11434/api/chat'
    assert captured[0][1]['stream'] is False
    assert captured[0][1]['keep_alive']==0
    assert c.post('/generate',json={'instructions':'x','input':'x'}).status_code==401
finally:m.urllib.request.urlopen=old_open
# ASR endpoint: test streaming upload, result and cleanup with a fake model.
paths=[]
class Whisper:
    def __init__(self,*a,**kw):assert kw['device']=='cpu'
    def transcribe(self,path,**kw):
        paths.append(path)
        assert os.path.exists(path)
        return [types.SimpleNamespace(start=1.25,end=2.75,text=' Hola servidor local.')],types.SimpleNamespace(language='es')
sys.modules['faster_whisper']=types.SimpleNamespace(WhisperModel=Whisper)
r=c.post('/transcribe',headers={**h,'Content-Type':'application/octet-stream'},content=b'audio-test')
assert r.status_code==200 and 'Hola servidor local' in r.json()['text'],r.text
assert r.json()['segments']==[{'start':1.25,'end':2.75,'text':'Hola servidor local.'}],r.json()
assert paths and not os.path.exists(paths[0])
assert c.post('/transcribe',content=b'audio-test').status_code==401
print('PASS own-server processing: Ollama routing, no cloud fallback, ASR upload, auth and temporary-file cleanup. Inference mocked.')

sys.modules.pop('faster_whisper',None)
assert c.get('/diagnostics').status_code == 401
r=c.get('/diagnostics',headers=h)
assert r.status_code==200 and r.json()['inference_verified'] is False
assert 'summary' in r.json() and 'dependencies' in r.json()
print('PASS local setup diagnostics: authorized access, explicit unverified inference, dependency/model report.')

# Authenticated YouTube/Facebook URL import: downloader mocked, no external media fetched.
import socket
from pathlib import Path
import_dirs=[]
class FakeYDL:
    def __init__(self, options):
        self.options = options
        import_dirs.append(Path(options['outtmpl']).parent)
    def __enter__(self): return self
    def __exit__(self, *args): return False
    def extract_info(self, url, download=True):
        assert url in ('https://youtu.be/test-video', 'https://www.facebook.com/watch/?v=123')
        output = self.options['outtmpl'].replace('%(ext)s', 'm4a')
        Path(output).write_bytes(b'fake-audio-data')
        return {'title':'fixture','filepath':output,'ext':'m4a'}
    def prepare_filename(self, info): return info['filepath']
sys.modules['yt_dlp'] = types.SimpleNamespace(YoutubeDL=FakeYDL)
old_getaddrinfo=m.socket.getaddrinfo
m.socket.getaddrinfo=lambda *a,**kw:[(socket.AF_INET,socket.SOCK_STREAM,6,'',('142.250.72.14',443))]
try:
    assert c.post('/import-url',json={'url':'https://youtu.be/test-video'}).status_code==401
    bad=c.post('/import-url',headers=h,json={'url':'https://example.org/video'})
    assert bad.status_code==400,bad.text
    imported=c.post('/import-url',headers=h,json={'url':'https://youtu.be/test-video'})
    assert imported.status_code==200 and imported.content==b'fake-audio-data',imported.text
    assert 'attachment' in imported.headers.get('content-disposition','')
    assert import_dirs and not import_dirs[0].exists(), 'temporary server download folder was not removed'
    facebook=c.post('/import-url',headers=h,json={'url':'https://www.facebook.com/watch/?v=123'})
    assert facebook.status_code==200 and facebook.content==b'fake-audio-data',facebook.text
    assert not import_dirs[-1].exists(), 'Facebook temporary folder was not removed'
finally:
    m.socket.getaddrinfo=old_getaddrinfo
    sys.modules.pop('yt_dlp',None)
print('PASS temporary URL import: authentication, domain allowlist, mocked downloader, file response and cleanup hook.')

voice_test_dir.cleanup()
