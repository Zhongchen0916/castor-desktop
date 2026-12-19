"""The desktop supervisor owns exactly one UI or one headless worker."""
import sys,os,ctypes as c,threading,time,sqlite3,json
from pathlib import Path
import native_sync as ns, handoff,publish
k=c.WinDLL('kernel32',use_last_error=True)
for f in (k.OpenEventW,k.OpenProcess):f.restype=c.c_void_p
k.WaitForSingleObject.argtypes=[c.c_void_p,c.c_uint]
k.SetEvent.argtypes=[c.c_void_p]
def event(name):
    h=k.OpenEventW(0x100002,False,'Local\\CastorDesktopV2'+name)
    if not h:raise OSError(name)
    return h
def signaled(h):return bool(h and k.WaitForSingleObject(h,0)==0)
def connect():return sqlite3.connect(ns.cod/'shared-chat.sqlite',timeout=5)
class Sync:
    def __init__(self):
        self._lock=threading.Lock();self._jobs={};self._pushing=None;self._rows={}
        with connect() as db:
            ns.ensure(db);handoff.ensure(db);publish.ensure(db)
    def refresh(self):
        with connect() as db:
            pairs=list(db.execute('select root,claude,codex from relay_pair'))
            hidden={key for key,value in db.execute('select id,value from preferences') if json.loads(value).get('hidden')}
            files={p.stem:p for p in (ns.claude/'projects').glob('*/*.jsonl')}
            rows={sid:dict(id=sid,kind='CLI',file=files[sid],title='',time=0) for sid in files}
            ns.index(rows,db)
            for key in hidden:rows.pop(key,None)
            handoff.defaults(db,rows)
            for root,sid,cid in pairs:
                if root in hidden or root in rows or sid not in files:continue
                r=rows.get(cid)
                if r and r.get('Codex')==cid:rows[root]=dict(r,file=files[sid],Claude=sid)
            self._rows=rows
def background():
    k.SetDllDirectoryW(None)
    stop=threading.Event();request=event('Stop')
    parent=k.OpenProcess(0x100000,False,int(sys.argv[2]))
    def watch():
        while not stop.wait(.15):
            if signaled(request) or signaled(parent):stop.set()
    threading.Thread(target=watch,daemon=True).start()
    handoff.worker(Sync(),connect,stop)
def manage(window,api):
    show,quit,stay=map(event,['Show','Quit','Stay'])
    closing=threading.Event();allow=threading.Event()
    def intercept():
        if allow.is_set():return True
        closing.set()
        return False
    window.events.closing+=intercept
    def monitor():
        hidden=False;nextcheck=0
        while True:
            time.sleep(.2)
            if signaled(show):
                hidden=False;closing.clear();window.show();window.restore()
            exit_requested=signaled(quit)
            if not exit_requested and not closing.is_set() and not (hidden and time.time()>nextcheck):continue
            closing.clear();nextcheck=time.time()+4
            try:
                busy=bool(api._jobs) or window.evaluate_js('window.castorPending ? window.castorPending() : true')
                if not busy:
                    allow.set();window.destroy();return
                if exit_requested:
                    k.SetEvent(stay);hidden=False;window.show();window.restore()
                elif not hidden:
                    window.hide();hidden=True
            except Exception:
                if exit_requested:k.SetEvent(stay)
    window.events.loaded+=lambda:threading.Thread(target=monitor,daemon=True).start()
