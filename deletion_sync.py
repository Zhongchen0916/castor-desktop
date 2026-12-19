"""Cascade explicit deletions across exact local conversation identities only."""
import datetime,json,os,re,sqlite3,time,uuid,hashlib,collections,stat
from pathlib import Path
import bridge,metadata_sync as m,native_sync as ns
from mirror_text import date
def ensure(db):
    db.execute("create table if not exists erased(root text primary key,sid text,cid text,origin text,phase text,stamp real)")
def valid(s):
    try:return str(uuid.UUID(s))==s
    except (ValueError,TypeError,AttributeError):return False
def queue(db,key,sid,cid,origin):
    ensure(db)
    if not key or any(x and not valid(x) for x in (sid,cid)):raise ValueError('id')
    db.execute("insert or ignore into erased values(?,?,?,?,?,?)",(key,sid or '',cid or '',origin,'pending',time.time()))
    for x in {key,sid,cid}-{None,''}:db.execute('insert or ignore into relay_exceptions values(?)',(x,))
    db.execute('delete from publish_jobs where root=?',(key,))
    if db.execute("select 1 from sqlite_master where name='tri_intent'").fetchone():
        db.execute('delete from tri_intent where root=?',(key,))
def guard(p,base):
    if p.is_symlink() or p.resolve()!=p.absolute() or not p.resolve().is_relative_to(base.resolve()) or p.resolve()==base.resolve():raise ValueError('unsafe path')
    if p.exists() and getattr(p.stat(),'st_file_attributes',0)&stat.FILE_ATTRIBUTE_REPARSE_POINT:raise ValueError('reparse point')
    return p
def erase_cache_tree(p,base):
    if not p.exists():return
    guard(p,base)
    if not valid(p.name):raise ValueError('cache id')
    entries=list(p.rglob('*'))
    for e in entries:guard(e,p)
    for e in sorted(entries,key=lambda x:-len(x.parts)):
        if e.is_file():e.unlink(missing_ok=True)
        elif e.is_dir():e.rmdir()
    p.rmdir()
def erase_claude(sid,files,metadata):
    if not valid(sid):raise ValueError('invalid session')
    projects=ns.claude/'projects';desktop=bridge.desktop/'claude-code-sessions'
    if len(files)>1 or len(metadata)>1:raise ValueError('duplicate source')
    for path in metadata:
        guard(path,desktop)
        obj=json.loads(path.read_bytes())
        if obj.get('cliSessionId')!=sid or obj.get('sessionId')!=path.stem:raise ValueError('metadata identity')
    for p in files:
        guard(p,projects)
        if p.name!=sid+'.jsonl':raise ValueError('source identity')
        with p.open('rb') as f:
            first=next((d for d in (json.loads(line) for line in f) if d.get('type') in ('user','assistant') and d.get('sessionId')),None)
        if not first or first['sessionId']!=sid:raise ValueError('source identity')
        mark=guard(p.with_suffix('.desktop-released.json'),projects)
        if not mark.exists():
            with mark.open('x',encoding='utf8') as f:json.dump(dict(v=1,releasedAt=date(time.time()),reason='delete'),f)
        elif json.loads(mark.read_bytes()).get('reason')!='delete':raise ValueError('release conflict')
        erase_cache_tree(p.with_suffix(''),projects)
        p.unlink(missing_ok=True)
    for p in metadata:p.unlink(missing_ok=True);bridge.cache.pop(p,None)
    for name in ('session-env','file-history'):
        base=ns.claude/name
        erase_cache_tree(base/sid,base)

def local_cleanup(db,key,sid,cid):
    ids={key,sid,cid}-{'',None}
    for v in ids:
        db.execute('delete from detail where turn in (select rowid from chat where id=?)',(v,))
        db.execute('delete from chat where id=?',(v,))
        db.execute('delete from branches where id=?',(v,))
        for (names,) in db.execute('select paths from attachments where root=?',(v,)).fetchall():
            for n in json.loads(names):
                if not re.fullmatch(r'[a-f0-9]{32}\.(png|jpg)',n):continue
                base=ns.cod/'castor-images'
                if not db.execute("select 1 from attachments where root<>? and instr(paths,?)>0",(v,n)).fetchone():
                    guard(base/n,base).unlink(missing_ok=True)
        for table in ('attachments','relay_pair','native_links','seen','windows','excerpts','publish_jobs','tri_intent'):
            db.execute('delete from '+table+' where root=?',(v,))
        db.execute('delete from auto_queue where source=? or target=?',(v,v))
        db.execute('delete from missing_titles where id=?',(v,))
        db.execute('delete from preferences where id=?',(v,))
    for table in ('tri_state','tri_errors','context_checks'):
        if db.execute("select 1 from sqlite_master where name=?",(table,)).fetchone():
            db.execute('delete from '+table+' where cid=?',(cid,))
    with ns.readers_lock:
        for p,side in list(ns.readers):
            if p.stem==sid or (cid and p.name.endswith(cid+'.jsonl')):ns.readers.pop((p,side),None)
    for p in ns.store.glob('*.bin'):
        if not re.fullmatch('[0-9a-f]{32}',p.stem):continue
        with p.open('rb') as f:head=f.read(2048)
        for v,side in ((sid,'Claude'),(cid,'Codex')):
            if v and (v+'.jsonl').encode() in head and b'path' in head:
                start=head.find(b'path')+4
                end=head.index((v+'.jsonl').encode())+len(v)+6
                if any(hashlib.sha256(head[n:end]+side.encode()).hexdigest()[:32]==p.stem for n in range(start,start+16)):
                    guard(p,ns.store).unlink(missing_ok=True)
    db.execute("update erased set phase='done' where root=?",(key,))

class Observer:
    def __init__(self,logs=None):
        self.logs=logs or Path(os.environ['LOCALAPPDATA'])/'Packages/OpenAI.Codex_2p2nqsd0c76g0/LocalCache/Local/Codex/Logs'
        self.seen={};self.deleted=set()
    def scan_logs(self):
        # Only a routed successful desktop delete response. A missing rollout,
        # archive, request, failure, permission change or account switch is insufficient.
        for path in self.logs.rglob('codex-desktop-*.log'):
            try:
                ver=ns.stat(path);old=self.seen.get(path)
                if ver==old:continue
                with path.open('rb') as f:
                    if old and ver[1]>old[1]:f.seek(old[1])
                    for line in f:
                        if b' method=thread/delete ' not in line:continue
                        if not re.match(rb'^\d{4}-\d\d-\d\dT\S+ info \[AppServerConnection\] response_routed ',line):continue
                        if b' errorCode=null ' not in line or b' hadPending=true ' not in line:continue
                        hit=re.search(rb' conversationId=([a-f0-9-]{36}) ',line)
                        if hit and valid(hit[1].decode()):self.deleted.add(hit[1].decode())
                self.seen[path]=ver
            except OSError:continue
    def step(self,db,api,base=None):
        ensure(db);self.scan_logs()
        gone=set();files=collections.defaultdict(list);metadata=collections.defaultdict(list)
        for p in (ns.claude/'projects').glob('*/*.desktop-released.json'):
            try:
                sid=p.name.split('.')[0]
                if valid(sid) and bridge.data(p).get('reason')=='delete':gone.add(sid)
            except OSError:continue
        for p in (ns.claude/'projects').glob('*/*.jsonl'):files[p.stem].append(p)
        for p in (bridge.desktop/'claude-code-sessions').glob('*/*/local_*.json'):
            metadata[bridge.data(p).get('cliSessionId')].append(p)
        home=base or ns.cod
        sql=sqlite3.connect((home/'state_5.sqlite').as_uri()+'?mode=ro',uri=True,timeout=3)
        try:
            mapping=m.pairs(db,sql)
            current={x[0] for x in sql.execute('select id from threads')}
        finally:sql.close()
        paired={(s,c):k for k,s,c in db.execute('select root,claude,codex from relay_pair')}
        count=collections.Counter(s for c,ss in mapping.items() for s in ss if c in current or c in self.deleted)
        existing={k:(s,c,phase) for k,s,c,phase in db.execute('select root,sid,cid,phase from erased')}
        for c,ss in mapping.items():
            if len(ss)!=1 or not valid(c):continue
            s=next(iter(ss))
            if not valid(s) or count[s]>1:continue
            key=paired.get((s,c),s)
            if key in existing:continue
            if s in gone and not files[s] and (c in current or (s,c) in paired or c in self.deleted):queue(db,key,s,c,'Claude')
            elif c in self.deleted and c not in current and (files[s] or metadata[s] or (s,c) in paired):queue(db,key,s,c,'Codex')
        for (s,c),key in paired.items():
            if c not in current and c not in self.deleted and s not in gone:
                db.execute("update relay_pair set state='已暂停 · 缺少 Codex 记录，未确认删除' where root=? and state like '待重试%'",(key,))
            elif c in current and files[s]:
                db.execute("update relay_pair set state='已恢复关联' where root=? and state='已暂停 · 缺少 Codex 记录，未确认删除'",(key,))
        db.commit()
        for key,s,c,origin,phase in list(db.execute('select root,sid,cid,origin,phase from erased')):
            if phase=='done' and (not s or not files[s] and not metadata[s]) and c not in current:continue
            if key in api._jobs or api._pushing:continue
            try:
                if c and c in current:
                    if origin not in ('Claude','Castor') or (origin=='Claude' and (s not in gone or files[s])):continue
                    if s and mapping.get(c,{s})!={s}:continue
                    client=m.Client(base)
                    try:client.rpc('thread/delete',threadId=c)
                    finally:client.close()
                    continue
                if s and (files[s] or metadata[s]):
                    if origin=='Codex' and c in current:continue
                    if origin=='Claude' and files[s]:continue
                    if count[s]>1:continue
                    erase_claude(s,files[s],metadata[s])
                local_cleanup(db,key,s,c)
                db.commit()
            except Exception as error:
                db.rollback()
                db.execute("update erased set phase=? where root=?",(type(error).__name__,key));db.commit()

