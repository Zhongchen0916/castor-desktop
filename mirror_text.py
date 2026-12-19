import datetime,json,uuid
def date(at):
    return datetime.datetime.fromtimestamp(at,datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def codex_rows(cid,events,marker):
    rows=[];turn='castor-'+marker
    def event(at,kind,**fields):
        rows.append(dict(timestamp=date(at),type='event_msg',payload=dict(type=kind,**fields),castorMirror=marker))
    start=int(events[0][0])
    event(events[0][0],'task_started',turn_id=turn,started_at=start,model_context_window=None,collaboration_mode_kind='default')
    for i,(at,_,user,text,_) in enumerate(events):
        item=dict(type='UserMessage' if user else 'AgentMessage',id=turn+'-'+str(i),content=[dict(type='text',text=text,text_elements=[]) if user else dict(type='Text',text=text)])
        event(at,'item_completed',thread_id=cid,turn_id=turn,item=item,completed_at_ms=int(at*1000))
    event(events[-1][0],'task_complete',turn_id=turn,last_agent_message=None,started_at=start)
    return rows

import os,time,hashlib,ctypes,msvcrt
from pathlib import Path
import native_sync as ns
from metadata_sync import Client
from contextlib import contextmanager

@contextmanager
def exclusive(p,version):
    # OPEN_EXISTING, share reads only. No truncation, no replacement.
    openfile=ctypes.WinDLL('kernel32',use_last_error=True).CreateFileW
    openfile.restype=ctypes.c_void_p
    h=openfile(str(p),0x80000004,1,None,3,0,None)
    if h==ctypes.c_void_p(-1).value:raise ctypes.WinError(ctypes.get_last_error())
    with os.fdopen(msvcrt.open_osfhandle(h,os.O_BINARY|os.O_RDWR),'r+b',buffering=262144) as f:
        if ns.stat(p)!=version:raise RuntimeError('busy')
        f.seek(-1,2)
        if f.read(1)!=b'\n':raise RuntimeError('partial')
        f.seek(0)
        yield f

def append(f,rows):
    blob=b''.join(json.dumps(x,ensure_ascii=False,separators=(',',':')).encode()+b'\n' for x in rows)
    if not blob:return
    if len(blob)>32000000:raise ValueError('large batch')
    f.seek(0,2)
    if f.write(blob)!=len(blob):raise IOError('short write')

def chunks(events):
    group=[]
    for e in events:
        if e[2]:
            if group and not group[-1][2]:yield group;group=[]
            if not ns.human(e[3]):continue
        if group or e[2]:group.append(e)
    if group and not group[-1][2]:yield group

def marker(cid,sid,group):
    raw=json.dumps([cid,sid,[(e[0],e[2],e[3]) for e in group]])
    return hashlib.sha256(raw.encode()).hexdigest()[:32]

@contextmanager
def writer(base,cid):
    # Keep the native writer lock for the entire append, release before resume.

    lock=base/'thread-writer-locks'/(cid+'.lock')
    if lock.exists():
        with lock.open('r+b') as test:
            msvcrt.locking(test.fileno(),msvcrt.LK_NBLCK,1)
            try:yield
            finally:
                test.seek(0)
                msvcrt.locking(test.fileno(),msvcrt.LK_UNLCK,1)
    else:yield

def forward(p,cid,sid,events,v,base,boundary):
    added=0
    # Decide whether there is anything to deliver using an ordinary read.
    # A loaded Codex thread can hold the writer lock for hours while idle.
    if ns.stat(p)!=v:raise RuntimeError('busy')
    with p.open('rb') as f:
        first=json.loads(f.readline())
        if first['payload']['id']!=cid or first.get('ordinal') not in (None,0):raise ValueError('format')
        marks=set();last=first
        for line in f:
            if b'castor-' in line or b'"castorMirror":' in line or b'EXTERNAL SESSION IMPORTED' in line:
                d=json.loads(line)
                if d.get('castorMirror'):marks.add(d['castorMirror'])
                payload=d.get('payload') or {}
                if payload.get('type')=='task_complete' and str(payload.get('turn_id','')).startswith('castor-'):marks.add(payload['turn_id'][7:])
                if d.get('type')=='event_msg' and (payload.get('message') or ns.body((payload.get('item') or {}).get('content')))=='<EXTERNAL SESSION IMPORTED>':boundary=ns.ts(d['timestamp'])
            last=line
        if not boundary:return 0
        if not isinstance(last,bytes):return 0
        paged='ordinal' in first
        if paged!=('ordinal' in json.loads(last)):raise ValueError('mixed format')
        n=json.loads(last)['ordinal']+1 if paged else 0
        rows=[]
        for group in chunks(e for e in events if e[0]>boundary):
            tag=marker(cid,sid,group)
            if tag in marks:continue
            for d in codex_rows(cid,group,tag):
                if paged:d['ordinal']=n+len(rows)
                elif d['payload']['type']=='item_completed':
                    item=d['payload']['item']
                    text=ns.body(item['content'])
                    d['payload']=(dict(type='user_message',message=text,images=[],local_images=[],text_elements=[]) if item['type']=='UserMessage' else dict(type='agent_message',message=text,phase='final_answer'))
                rows.append(d)
            added+=1
    if ns.stat(p)!=v:raise RuntimeError('busy')
    if rows:
        with writer(base,cid),exclusive(p,v) as f:
            append(f,rows)
    return added

def reverse(p,cid,sid,events,v):
    parent=None;seen=set();through=0;cwd=''
    if ns.stat(p)!=v:raise RuntimeError('busy')
    with p.open('rb') as f:
        for line in f:
            d=json.loads(line)
            if d.get('isSidechain') or d.get('type') not in ('user','assistant','system','attachment'):continue
            if d.get('sessionId')!=sid or not d.get('uuid'):continue
            parent=d['uuid'];cwd=d.get('cwd') or cwd
            if d.get('castorSource')==cid:
                if d.get('castorMirror'):seen.add(d['castorMirror'])
                else:through=max(through,d.get('castorThrough',0))
        if not parent:raise ValueError('no parent')
        rows=[];end=0
        for group in chunks(e for e in events if e[0]>through):
            tag=marker(cid,sid,group);end=group[-1][0]
            if tag in seen:continue
            for i,(at,_,user,text,_) in enumerate(group):
                role='user' if user else 'assistant'
                msg=dict(role=role,content=text)
                if not user:msg.update(type='message',id='msg_'+tag+str(i),model='codex',content=[dict(type='text',text=text)],stop_reason='end_turn',stop_sequence=None,usage=dict(input_tokens=0,output_tokens=0))
                uid=str(uuid.uuid5(uuid.NAMESPACE_URL,tag+str(i)))
                rows.append(dict(type=role,uuid=uid,parentUuid=parent,isSidechain=False,userType='external',sessionId=sid,cwd=cwd,message=msg,castorSource=cid,castorThrough=end,castorMirror=tag,timestamp=date(at)))
                parent=uid
    if ns.stat(p)!=v:raise RuntimeError('busy')
    if rows:
        with exclusive(p,v) as f:
            append(f,rows)
    return end

def sync(connect,key,r,base=None,claude=None):
    home=base or ns.cod
    cid,sid=r['Codex'],r['Claude']
    uuid.UUID(cid);uuid.UUID(sid)
    p,q=r['roll'].resolve(),r['file'].resolve()
    if not p.is_relative_to((home/'sessions').resolve()) or not p.name.endswith(cid+'.jsonl'):raise ValueError('codex path')
    if not q.is_relative_to(((claude or ns.claude)/'projects').resolve()) or q.name!=sid+'.jsonl':raise ValueError('claude path')
    vp,vq=ns.stat(p),ns.stat(q)
    events,meta=ns.logs(r,gentle=True)
    if meta['Codex']['active'] or ns.stat(p)!=vp or ns.stat(q)!=vq:raise RuntimeError('busy')
    with connect() as db:
        if not db.execute('select 1 from relay_pair where root=? and codex=? and claude=?',(key,cid,sid)).fetchone():return
    ce=[e for e in events if e[1]=='Codex']
    if r.get('imported') and not meta['Codex']['cut']:raise ValueError('unknown import boundary')
    if ce and not ce[-1][2]:
        if meta['Claude']['queued']:raise RuntimeError('Claude queue')
        for status in (claude or ns.claude).joinpath('sessions').glob('*.json'):
            try:info=json.loads(status.read_bytes())
            except (OSError,ValueError):continue
            if info.get('sessionId')==sid and info.get('status') in ('busy','running','working','waiting_for_permission'):
                if time.time()-status.stat().st_mtime<600:raise RuntimeError('Claude busy')
        end=reverse(q,cid,sid,ce,vq)
        if end:
            with connect() as db:db.execute('update relay_pair set delivered=? where root=? and cast(coalesce(delivered,0) as real)<?',(str(end),key,end))
    ae=[e for e in events if e[1]=='Claude']
    if ae:
        boundary=0
        if not meta['Codex']['cut']:
            with q.open('rb') as f:head=json.loads(f.readline())
            if head.get('castorSource')!=cid:return
            boundary=head.get('castorThrough',0)
        added=forward(p,cid,sid,ae,vp,home,boundary)
        if added:
            c=Client(base)
            try:c.rpc('thread/resume',threadId=cid,excludeTurns=True)
            finally:c.close()

