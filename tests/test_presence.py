"""Tests never connect to Discord or access any Discord account."""
from pathlib import Path
import json
import os
import struct
import sys
import tempfile
import time
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import presence as p
_FAKE = "123456789012345678"

class FakePipe:
    def __init__(self, answer_ready=True):
        self.incoming=[]; self.sent=[]; self.closed=False
        self.broken=False; self.ready=answer_ready
    def write(self,data):
        if self.closed or self.broken: raise OSError("broken")
        op, length=struct.unpack("<II",data[:8])
        assert length==len(data)-8
        value=json.loads(data[8:]); self.sent.append((op,value))
        if op==p._HANDSHAKE and self.ready:
            reply=p._frame(p._FRAME,{"cmd":"DISPATCH","evt":"READY","data":{}})
            self.incoming.extend([reply[:3],reply[3:]])
        if op==p._FRAME:
            self.incoming.append(p._frame(p._FRAME,{"cmd":value["cmd"],"nonce":value["nonce"],"data":{}}))
    def read(self):
        if self.closed or self.broken: raise OSError("broken")
        return self.incoming.pop(0) if self.incoming else b""
    def close(self):
        self.closed=True

def wait_for(predicate,timeout=2):
    end=time.monotonic()+timeout
    while time.monotonic()<end:
        if predicate():return True
        time.sleep(.01)
    return bool(predicate())
def activities(pipe):
    return [v["args"]["activity"] for op,v in pipe.sent if op==p._FRAME]

class Tests(unittest.TestCase):
    def setUp(self):
        self.pipes=[]; self.fail_open=False
        def factory():
            if self.fail_open:raise OSError("Discord not running")
            result=FakePipe(); self.pipes.append(result); return result
        self.client=p.DiscordPresence(_FAKE,transport_factory=factory)
        self.client._interval=.12
        self.client._retry_min=.06
        self.client._poll_interval=.02
    def tearDown(self):
        self.client.close()
    def test_off_by_default(self):
        self.client.update("interpolating","v426",60,45)
        time.sleep(.05)
        self.assertEqual(self.pipes,[])
        self.assertEqual(self.client.status,"Disabled")
    def test_config(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"discord_presence.json"
            client=p.DiscordPresence(config_path=path,transport_factory=lambda:self.fail("no IPC"))
            self.assertFalse(client.configured)
            self.assertFalse(client.configure(True))
            self.assertEqual(client.status,"Not configured")
            client.close()
            path.write_text(json.dumps({"application_id":_FAKE}),encoding="utf-8")
            self.assertTrue(p.DiscordPresence(config_path=path).configured)
            for value in ["x","1e20",123456789012345678,"9"*22,"00000000000000000"]:
                path.write_text(json.dumps({"application_id":value}),encoding="utf-8")
                self.assertFalse(p.DiscordPresence(config_path=path).configured)
            path.write_text(json.dumps({"application_id":_FAKE,"client_id":"123456789012345679"}),encoding="utf-8")
            self.assertFalse(p.DiscordPresence(config_path=path).configured)
    def test_frame_and_privacy(self):
        v=p._activity("interpolating","v426",60,53)
        self.assertEqual(v["state"],"RIFE 4.26 Vulkan · 60 FPS · 50%")
        self.assertEqual(p._activity("encoding",'C:\\private\\"name".mp4',float("nan"),"secret"),{"type":0,"details":"Encoding output"})
        self.assertIsNone(p._activity("private.mp4"))
        value={"text":'quote" slash\\ snow 雪'}
        frame=p._frame(p._FRAME,value)
        self.assertEqual(struct.unpack("<II",frame[:8]),(1,len(frame)-8))
        decoder=p._Decoder()
        self.assertEqual(decoder.feed(frame[:5]),[])
        self.assertEqual(json.loads(decoder.feed(frame[5:])[0][1]),value)
        with self.assertRaises(OSError):decoder.feed(struct.pack("<II",1,p._MAX_FRAME+1))
    def test_handshake_activity_clear(self):
        self.assertTrue(self.client.configure(True))
        self.assertTrue(wait_for(lambda:self.pipes and activities(self.pipes[0])))
        pipe=self.pipes[0]
        self.assertEqual(pipe.sent[0],(0,{"v":1,"client_id":_FAKE}))
        req=next(v for op,v in pipe.sent if op==p._FRAME)
        self.assertEqual(req["args"]["pid"],os.getpid())
        self.assertTrue(req["nonce"])
        self.assertTrue(self.client.connected)
        self.client.update("interpolating","v426",120,21)
        self.assertTrue(wait_for(lambda:len(activities(pipe))==2))
        self.client.update("interpolating","v426",120,22)
        time.sleep(.16)
        self.assertEqual(len(activities(pipe)),2)
        self.client.configure(False)
        self.assertTrue(wait_for(lambda:pipe.closed))
        self.assertIsNone(activities(pipe)[-1])
        self.assertFalse(self.client.connected)
    def test_rate_limit_cancel_idle(self):
        self.client.configure(True)
        self.assertTrue(wait_for(lambda:self.pipes and activities(self.pipes[0])))
        pipe=self.pipes[0]
        for value in range(16):self.client.update("interpolating","v426",60,value*5)
        self.assertTrue(wait_for(lambda:len(activities(pipe))==2))
        self.assertIn("75%",activities(pipe)[-1]["state"])
        self.client.update("cancelled","v426",60,75)
        self.assertTrue(wait_for(lambda:len(activities(pipe))==3))
        self.assertEqual(activities(pipe)[-1],{"type":0,"details":"Ready to interpolate"})
        self.client.close()
        self.assertTrue(pipe.closed)
        self.assertIsNone(activities(pipe)[-1])
    def test_reconnect_missing_client(self):
        self.fail_open=True
        self.client.configure(True)
        time.sleep(.1)
        self.assertFalse(self.client.connected)
        self.assertFalse(self.pipes)
        self.fail_open=False
        self.assertTrue(wait_for(lambda:self.pipes and activities(self.pipes[0])))
        self.client.update("encoding","v426",60,90)
        self.pipes[0].broken=True
        self.assertTrue(wait_for(lambda:len(self.pipes)>1 and activities(self.pipes[1])))
        self.assertIn("90%",activities(self.pipes[1])[-1]["state"])
    def test_ping_pong(self):
        pipe=FakePipe()
        session=p._Session(pipe)
        session.handshake(_FAKE)
        pipe.incoming.append(p._frame(p._PING,{"heartbeat":42}))
        session._poll()
        self.assertEqual(pipe.sent[-1],(p._PONG,{"heartbeat":42}))
    def test_bounded_close_during_handshake(self):
        stalled=FakePipe(False)
        client=p.DiscordPresence(_FAKE,transport_factory=lambda:stalled)
        client.configure(True)
        self.assertTrue(wait_for(lambda:stalled.sent))
        start=time.monotonic(); client.close()
        self.assertLess(time.monotonic()-start,.75)
        self.assertTrue(wait_for(lambda:stalled.closed))
        self.assertEqual(activities(stalled),[])
    @unittest.skipUnless(sys.platform=="win32","Windows named pipe only")
    def test_real_windows_pipe_private_fake_server(self):
        # Unique QA endpoint; never open a discord-ipc-* path.
        import ctypes
        import uuid
        k=ctypes.WinDLL("kernel32",use_last_error=True)
        uint,ptr=ctypes.c_uint32,ctypes.c_void_p
        k.CreateNamedPipeW.argtypes=[ctypes.c_wchar_p,uint,uint,uint,uint,uint,uint,ptr]
        k.CreateNamedPipeW.restype=ptr
        k.ConnectNamedPipe.argtypes=[ptr,ptr]
        k.ConnectNamedPipe.restype=ctypes.c_int
        k.CloseHandle.argtypes=[ptr]
        k.CloseHandle.restype=ctypes.c_int
        for API in ("ReadFile","WriteFile"):
            fn=getattr(k,API);fn.argtypes=[ptr,ptr,uint,ctypes.POINTER(uint),ptr];fn.restype=ctypes.c_int
        name=r"\\?\pipe\riftdesk-presence-test-"+uuid.uuid4().hex
        handle=k.CreateNamedPipeW(name,3,1,1,65536,65536,0,None)
        self.assertNotEqual(handle,ptr(-1).value)
        self.assertIsNotNone(handle)
        pipe=None
        try:
            pipe=p._PipeTransport(names=[name])
            ok=k.ConnectNamedPipe(handle,None)
            self.assertTrue(ok or ctypes.get_last_error()==535)
            sent=p._frame(p._HANDSHAKE,{"v":1,"client_id":_FAKE});pipe.write(sent)
            buf=ctypes.create_string_buffer(4096);count=uint()
            self.assertTrue(k.ReadFile(handle,buf,len(buf),ctypes.byref(count),None))
            self.assertEqual(buf.raw[:count.value],sent)
            self.assertEqual(pipe.read(),b"")
            reply=p._frame(p._FRAME,{"cmd":"DISPATCH","evt":"READY"})
            buffer=ctypes.create_string_buffer(reply);count=uint()
            self.assertTrue(k.WriteFile(handle,buffer,len(reply),ctypes.byref(count),None))
            self.assertEqual(count.value,len(reply))
            self.assertEqual(pipe.read(),reply)
        finally:
            if pipe:pipe.close()
            k.CloseHandle(handle)
if __name__=="__main__":unittest.main()