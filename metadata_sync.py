"""One-way Claude desktop -> Codex metadata. Never import or edit transcripts."""
import json,sqlite3,subprocess,threading,time,uuid
from collections import defaultdict,Counter
from pathlib import Path
from bridge import desktop,data
from engine import executable,env,HIDE
import native_sync as ns

def source(d):
    title=d.get('title')
    sid=d.get('cliSessionId')
    if not sid or d.get('scheduledTaskId'):return
    if not isinstance(title,str) or not title.strip() or title==sid:return
    if type(d.get('isArchived')) is not bool:return
    return title.strip(),d['isArchived']

def pairs(local,codex):
    found=defaultdict(set)
    for raw, in codex.execute('select successes from external_agent_config_imports'):
        for x in json.loads(raw):
            if x.get('item_type')=='SESSIONS' and x.get('source') and x.get('target'):
                found[x['target']].add(Path(x['source']).stem)
    for sql in ('select codex,claude from relay_pair',
                "select b.sid,a.sid from native_links a join native_links b on a.root=b.root where a.side='Claude' and b.side='Codex'"):
        for cid,sid in local.execute(sql):found[cid].add(sid)
    return found

def changes(local,base=None,folder=None):
    src={}
    for path in (folder or desktop/'claude-code-sessions').glob('*/*/local_*.json'):
        d=data(path);sid=d.get('cliSessionId')
        if sid:src[sid]=None if sid in src else source(d)
    state=(base or ns.cod)/'state_5.sqlite'
    if not state.is_file():return []
    db=sqlite3.connect(state.as_uri()+'?mode=ro',uri=True,timeout=2)
    try:
        db.execute('begin')
        mapping=pairs(local,db)
        rows=list(db.execute("select id,coalesce(nullif(name,''),title),archived from threads where agent_role is null and attached_thread_parent_id is null"))
    finally:db.close()
    counts=Counter(s for c,_,_ in rows for s in mapping.get(c,()))
    result=[]
    for cid,title,arch in rows:
        if len(mapping.get(cid,()))!=1:continue
        sid=next(iter(mapping[cid]))
        target=src.get(sid)
        if not target or counts[sid]!=1:continue
        try:uuid.UUID(cid);uuid.UUID(sid)
        except (ValueError,TypeError):continue
        if (title,bool(arch))!=target:result.append((cid,sid,title,bool(arch),*target))
    return result

class Client:
    def __init__(self,base=None):
        opts=env()
        if base:opts['CODEX_HOME']=str(base)
        self.p=subprocess.Popen([executable('Codex'),'app-server'],env=opts,cwd=base or ns.cod,creationflags=HIDE,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,encoding='utf8',errors='replace')
        self.timer=threading.Timer(35,self.p.kill)
        self.timer.daemon=True;self.timer.start()
        self.n=0
        try:
            self.rpc('initialize',clientInfo=dict(name='castor_metadata',version='1'),capabilities=dict(experimentalApi=True))
            self.p.stdin.write('{"method":"initialized","params":{}}\n')
        except Exception:
            self.close();raise
    def rpc(self,method,**params):
        self.n+=1
        self.p.stdin.write(json.dumps(dict(method=method,id=self.n,params=params))+'\n')
        self.p.stdin.flush()
        for line in self.p.stdout:
            obj=json.loads(line)
            if obj.get('id')!=self.n:continue
            if 'error' in obj:raise RuntimeError(method+' rejected')
            return obj['result']
        raise RuntimeError('Codex disconnected')
    def apply(self,row):
        cid,_,title,old,name,new=row
        # The local app-server can only rename a thread in the active store.
        if old:self.rpc('thread/unarchive',threadId=cid)
        try:
            if title!=name:self.rpc('thread/name/set',threadId=cid,name=name)
        finally:
            if new:self.rpc('thread/archive',threadId=cid)
    def close(self):
        self.timer.cancel()
        try:self.p.stdin.close();self.p.wait(timeout=2)
        except (OSError,subprocess.TimeoutExpired):self.p.kill()

def worker(api,connect,stop=None):
    previous=set();retry={}
    while True:
        if stop is None:time.sleep(5)
        elif stop.wait(5):return
        try:
            with connect() as db:pending=set(changes(db))
            now=time.monotonic()
            retry={k:v for k,v in retry.items() if k in pending and v>now}
            ready=(pending & previous)-retry.keys()
            previous=pending
            if not ready:continue
            client=Client()
            try:
                for row in sorted(ready)[:12]:
                    if stop is not None and stop.is_set():return
                    busy={j.native for j in list(api._jobs.values())}
                    if busy.intersection(row[:2]) or api._pushing:continue
                    with connect() as db:
                        if row not in changes(db):continue
                    retry[row]=time.monotonic()+60
                    try:client.apply(row)
                    except RuntimeError:continue
            finally:client.close()
        except Exception:
            if stop is not None and stop.wait(15):return
            if stop is None:time.sleep(15)
