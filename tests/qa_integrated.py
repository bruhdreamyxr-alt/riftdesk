"""Black-box offline smoke for production RiftDesk APIs and FFmpeg.

This harness generates a short local clip; it intentionally substitutes a frame-
duplication fixture for RIFE. It does NOT exercise inference, GPU speed or quality.
Run on a Unix QA host with FFmpeg and ffprobe on PATH; the fixture is a script.
"""

from __future__ import annotations
import http.client
import json
import math
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
from fractions import Fraction
from urllib.parse import urlencode, urlsplit

ROOT = Path(__file__).resolve().parent.parent
FAKE_CLI = '''#!/usr/bin/env python3
# Offline duplicate-frame fixture. Deliberately not RIFE. Never deploy.
import sys, time, shutil
from pathlib import Path
def value(flag):
    return sys.argv[sys.argv.index(flag)+1]
source = Path(value('-i'))
out = Path(value('-o'))
n = int(value('-n'))
pattern = value('-f')
assert '-v' in sys.argv and n>0
assert pattern == '%08d.png'
if '-g' in sys.argv and value('-g')=='15':
    print('invalid gpu device', file=sys.stderr, flush=True)
    raise SystemExit(1)
files = sorted(source.glob('*.png'))
assert len(files) >= 2
factor = n//len(files)
assert len(files)*factor == n
for i in range(n):
    j = i//factor
    dest = out/(pattern % (i+1))
    shutil.copyfile(files[j], dest)
    print(f"{files[j]} {files[min(j+1,len(files)-1)]} {i%factor/factor:f} -> {dest} done",file=sys.stderr,flush=True)
    time.sleep(.023)
'''

def ffprobe(path):
    return json.loads(subprocess.check_output([
        'ffprobe','-v','error','-count_frames','-show_streams','-show_format',
        '-of','json',str(path)]))


def synthetic(folder, rate='30000/1001', frames=30, audio=True):
    path = folder/f'Original clip {rate.replace("/", "-")} {frames} {audio}.mp4'
    duration = float(frames/Fraction(rate))
    cmd = ['ffmpeg','-v','error','-nostdin','-n','-f','lavfi','-i',
           f'testsrc2=size=160x96:rate={rate}:duration={duration:.9f}']
    if audio:
        cmd += ['-f','lavfi','-i',f'sine=frequency=440:sample_rate=48000:duration={duration:.9f}',
                '-c:a','aac', '-b:a','128k']
    cmd += ['-t', f'{duration:.9f}', '-c:v','libx264','-preset','ultrafast',
            '-pix_fmt','yuv420p', '-threads','2',str(path)]
    subprocess.run(cmd, check=True, timeout=15)
    meta = ffprobe(path)
    video = next(s for s in meta['streams'] if s['codec_type']=='video')
    assert int(video['nb_read_frames'])==frames, video
    assert Fraction(video['avg_frame_rate'])==Fraction(rate),video
    return path


def verify_output(path, source, factor, want_audio):
    out, src=ffprobe(path),ffprobe(source)
    sv=next(s for s in src['streams'] if s['codec_type']=='video')
    videos=[s for s in out['streams'] if s['codec_type']=='video']
    audio=[s for s in out['streams'] if s['codec_type']=='audio']
    assert len(videos)==1 and len(audio)==int(want_audio), out
    v=videos[0]
    fps=Fraction(sv['avg_frame_rate'])*factor
    count=int(sv['nb_read_frames'])*factor
    duration=Fraction(count)/fps
    assert Fraction(v['avg_frame_rate'])==fps, v
    assert int(v['nb_read_frames'])==count,v
    assert v['codec_name']=='h264' and v['pix_fmt']=='yuv420p',v
    assert v['width']==sv['width'] and v['height']==sv['height'],v
    assert abs(Fraction(v['duration'])-duration)<Fraction(1,1000), (v,duration)
    ts = json.loads(subprocess.check_output([
        'ffprobe','-v','error','-select_streams','v:0','-show_entries',
        'frame=best_effort_timestamp', '-of','json',str(path)]))['frames']
    times = [int(t['best_effort_timestamp'])*Fraction(v['time_base']) for t in ts]
    assert len(times)==count
    assert all(abs(t-i/fps)<=Fraction(v['time_base']) for i,t in enumerate(times)), times
    if audio:
        a=audio[0];assert a['codec_name']=='aac',a
        assert abs(float(a['duration'])-float(duration))<0.05,(a,duration)
        assert abs(float(a.get('start_time',0)))<0.05,a
        pcm = subprocess.check_output(['ffmpeg','-v','error','-i',str(path),'-map','0:a:0',
            '-ac','1','-ar','8000','-f','s16le','-'])
        import struct
        samples=struct.unpack('<%dh'%(len(pcm)//2),pcm)
        rms=math.sqrt(sum(v*v for v in samples)/len(samples))
        assert rms>300, rms
    return count, fps


class RunningApp:
    def __init__(self, folder, executable, model, extra=()):
        self.folder=folder
        self.out=folder/'output'
        self.argv=[sys.executable, '-B', '-u',str(ROOT/'app.py'),'--no-browser','--port','0',
                   '--output',str(self.out),'--rife',str(executable),'--model-dir',str(model),
                   '--scratch',str(folder/'scratch'), '--practical',str(folder/'unavailable model'), *extra]
    def __enter__(self):
        self.proc=subprocess.Popen(self.argv,cwd=ROOT,stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT,text=True,bufsize=1)
        self.notes=[]; q=queue.Queue()
        def read():
            for line in self.proc.stdout:
                self.notes.append(line.rstrip());q.put(line)
            q.put(None)
        self.reader=threading.Thread(target=read,daemon=True);self.reader.start()
        try:
            end=time.monotonic()+10
            while time.monotonic()<end:
                line=q.get(timeout=10)
                if line is None:
                    break
                match=re.search(r'http://127\.0\.0\.1:\d+',line)
                if match:
                    self.origin=match[0]; self.addr=urlsplit(self.origin)
                    self.config=self.call('GET','/api/config')[1]
                    self.token=self.config['token']
                    return self
            raise AssertionError('App did not start: '+repr(self.notes))
        except BaseException:
            self.stop();raise

    def stop(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:self.proc.kill();self.proc.wait()
        self.reader.join(timeout=2)
        self.proc.stdout.close()

    def __exit__(self,ty,v,trace):
        self.stop()
        if ty:print('RiftDesk server notes:', self.notes[-8:])

    def call(self,method,path,body=None,token=True,bad_origin=False,allowed=(200,),binary=False):
        conn=http.client.HTTPConnection(self.addr.hostname,self.addr.port,timeout=8)
        headers={}
        if method=='POST':
            headers['Content-Type']='application/octet-stream'
            headers['Origin']='https://untrusted.invalid' if bad_origin else self.origin
            if token:headers['X-App-Token']=self.token
        try:
            conn.request(method,path,body,headers)
            response=conn.getresponse();data=response.read()
            assert response.status in allowed, (method,path,response.status,data[:600])
            return response.status,(data if binary else json.loads(data))
        finally:conn.close()

    def add(self,source,**options):
        params=dict(name=source.name,model='v46',gpu='auto',quality='balanced',factor=2,audio=1)
        params.update(options)
        return self.call('POST','/api/upload?'+urlencode(params),
                         source.read_bytes(),allowed=(200,201,202))[1]['id']

    def wait(self,id,statuses=('done','failed','cancelled'),timeout=20):
        history=[];end=time.monotonic()+timeout
        while time.monotonic()<end:
            jobs=self.call('GET','/api/jobs')[1]['jobs']
            job=next(j for j in jobs if j['id']==id)
            history.append(job)
            if job['status'] in statuses:return history
            if job['status'] in ('done','failed','cancelled'):
                raise AssertionError('Stopped before expected '+repr(statuses)+' : '+repr(job))
            time.sleep(.027)
        raise AssertionError('Timed out: '+repr(history[-1:]))

    def cancel(self,id):
        self.call('POST',f'/api/jobs/{id}/cancel',b'{}',allowed=(200,202))


def main():
    if os.name=='nt':
        raise SystemExit('Offline CLI fixture needs a Unix host; no Windows test implied.')
    with tempfile.TemporaryDirectory(prefix='RiftDesk QA ') as d:
        base=Path(d)
        cli=base/'rife-ncnn-vulkan';cli.write_text(FAKE_CLI);cli.chmod(0o700)
        model=base/'rife-v4.6';model.mkdir()
        for name in ('flownet.param','flownet.bin'):(model/name).write_bytes(b'STUB ONLY')
        src=synthetic(base)
        silent=synthetic(base,'24',12,False)
        originals={p:p.read_bytes() for p in (src,silent)}
        with RunningApp(base,cli,base/'missing model') as app:
            assert not app.config['rife'] and not app.config['latest']
            for backend in ('v46','v426','v426cuda'):
                _,err=app.call('POST',f'/api/upload?name=s.mp4&model={backend}',b'x',allowed=(409,))
                assert err.get('error'),err
            assert not app.call('GET','/api/jobs')[1]['jobs']
            print('PASS  Missing Vulkan and Practical-RIFE models fail with setup hints')
        with RunningApp(base,cli,model) as app:
            _,page=app.call('GET','/',binary=True)
            assert b'<html' in page.lower()
            assert app.config['ffmpeg'] and app.config['rife'],app.config.keys()
            assert app.call('GET','/api/jobs')[1]['jobs']==[]
            path='/api/upload?name=clip.mp4&factor=2&quality=fast&model=v46&gpu=auto&audio=1'
            app.call('POST',path,b'x',token=False,allowed=(403,))
            app.call('POST',path,b'x',bad_origin=True,allowed=(403,))
            app.call('POST',path.replace('factor=2','factor=99'),b'x',allowed=(400,422))
            print('PASS  Launch, UI served, config, token, origin and bounds')
            _,response=app.call('POST',path,b'not a video',allowed=(201,))
            invalid=app.wait(response['id'])[-1]
            assert invalid['status']=='failed' and not invalid['output'],invalid
            print('PASS  Corrupt input rejected without export')
            for source,factor,quality,keep_audio in ((src,2,'balanced',1),(silent,3,'fast',1),(src,4,'high',0)):
                id=app.add(source,quality=quality,factor=factor,audio=keep_audio)
                timeline=app.wait(id);last=timeline[-1]
                assert last['status']=='done',last
                saved=app.out/last['output']
                count,rate=verify_output(saved,source,factor,source==src and bool(keep_audio))
                assert app.call('GET',f'/api/jobs/{id}/file',binary=True)[1]==saved.read_bytes()
                assert abs(float(last['sourceFps'])-float(rate/factor))<.01,last
                assert abs(float(last['targetFps'])-float(rate))<.01,last
                assert last['progress']==100 and last['frames']==count,last
                assert Fraction(last['targetRate'])==rate
                assert Fraction(last['sourceRate'])==rate/factor
                order=['queued','probing','decoding','interpolating','encoding','done']
                stages=[order.index(j['status']) for j in timeline]
                assert stages==sorted(stages),stages
                fractions=[j['progress'] for j in timeline if j['progress'] is not None]
                assert all(0<=v<=100 for v in fractions),fractions
                assert fractions==sorted(fractions),fractions
                interpolating=[j for j in timeline if j['status']=='interpolating']
                measured=[j for j in interpolating if (j.get('processingFps') or 0)>0]
                assert measured and all(j['totalFrames']==count for j in measured),timeline[-3:]
                assert all(j['processingFps']<200 for j in measured[-2:]),measured[-2:]
                assert max(j['frames'] for j in measured)>0
                assert all(j['eta'] is None or j['eta']>=0 for j in measured)
                print(f'PASS  {factor}x {quality}: {count} frames @ {rate} fps; exact PTS, duration, audio={source==src and bool(keep_audio)}, live fixture FPS, file download')
            bad_id=app.add(src,gpu='15')
            failed=app.wait(bad_id)[-1]
            assert failed['status']=='failed' and not failed['output'],failed
            assert 'gpu' in failed['message'].lower() or 'vulkan' in failed['message'].lower(),failed
            print('PASS  Synthetic GPU rejection, no partial export')
            active=app.add(src,factor=4);pending=app.add(src)
            app.wait(active,statuses=('interpolating',))
            app.cancel(pending);app.cancel(active)
            for id in (active,pending):
                last=app.wait(id, timeout=8)[-1]
                assert last['status']=='cancelled' and not last['output'],last
            ok=app.wait(app.add(silent))[-1]
            assert ok['status']=='done',ok
            assert len(list(app.out.glob('*.mp4')))==4
            print('PASS  Active and queued cancellation; subsequent export and collision safety')
        if '--rife426' in (ROOT/'app.py').read_text():
            new_model=base/'rife-v4.26';new_model.mkdir()
            for name in ('flownet.param','flownet.bin'):(new_model/name).write_bytes(b'STUB ONLY')
            with RunningApp(base,cli,model,['--rife426',str(cli),'--model-dir426',str(new_model)]) as app:
                backend=next(x for x in app.config['models'] if x['id']=='v426')
                assert backend['available'], backend
                assert app.config['defaultModel']=='v426'
                demo=ROOT/'Samples'/'RiftDesk Demo 12fps.mp4'
                test_video=demo if demo.is_file() else silent
                id=app.add(test_video, factor=2, quality='fast', model='v426')
                last=app.wait(id)[-1]
                assert last['status']=='done',last
                assert '4.26' in last['model'],last
                count,fps = verify_output(app.out/last['output'],test_video,2,demo.is_file())
                if demo.is_file():assert (count,fps)==(48,24)
                print('PASS  v4.26 Vulkan mock dispatch, PTS and exact duration:',count,'frames at',fps,'fps')
        for p,data in originals.items():assert p.read_bytes()==data
        print('PASS  Source files unchanged. This test uses no GPU and no real RIFE model.')


if __name__=='__main__':main()
