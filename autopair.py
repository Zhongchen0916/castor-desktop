"""Register only new local, user-started conversations; never edit existing native logs."""
from pathlib import Path
import datetime,json,os,re,sqlite3,time,uuid
import handoff,native_sync as ns,publish
from bridge import catalog
def ensure(db):
    db.execute('create table if not exists auto_start(id integer primary key, since real)')
    db.execute('insert or ignore into auto_start values(1,?)',(time.time(),))
    db.execute('create table if not exists auto_queue(source text primary key,side text,target text,state text,due real)')
    return db.execute('select since from auto_start where id=1').fetchone()[0]
def project(cwd):
    cwd=str(cwd).removeprefix('\\\\?\\')
    if not re.match(r'^[a-zA-Z]:[\\/]',cwd) or not Path(cwd).is_dir():return
    return str(Path(cwd).resolve())
def candidates(since):
    state=ns.cod/'state_5.sqlite'
    if state.is_file():
        c=sqlite3.connect(state.as_uri()+'?mode=ro',uri=True,timeout=2)
        try:
            for cid,p,cwd,title in c.execute("""select id,rollout_path,cwd,coalesce(nullif(name,''),title)
              from threads where created_at>=? and coalesce(created_at_ms,created_at*1000)>=?
              and archived=0 and agent_role is null and attached_thread_parent_id is null
              and source in ('vscode','cli','appServer','app-server') and coalesce(thread_source,'user')='user'
              and (originator='Codex Desktop' or source='cli')""",(int(since),int(since*1000))):
                if not p or not cwd:continue
                f=Path(p).resolve()
                if f.is_relative_to((ns.cod/'sessions').resolve()) and f.name.endswith(cid+'.jsonl'):
                    yield 'Codex',cid,f,cwd,title or ''
        finally:c.close()
    for r in catalog():
        f=r.get('file')
        if not f or r['kind'] not in ('Code','CLI') or r['archived'] or r['scheduled'] or r.get('parent'):continue
        if f.stat().st_ctime<since or f.is_symlink() or f.stem!=r['id']:continue
        yield 'Claude',r['id'],f,r.get('cwd'),r['title']
def first_human(f):
    with f.open('rb') as src:
        for raw in src:
            d=json.loads(raw)
            if d.get('castorSource') or d.get('isSidechain'):return
            if d.get('type')!='user' or d.get('isMeta'):continue
            if d.get('entrypoint') not in ('cli','claude-desktop'):
                if d.get('entrypoint')!='sdk-cli' or not publish.desktop_entry(f.stem):return
            if (d.get('origin') or {}).get('kind','human')!='human':return
            return d
def mirror(cid,sid,cwd,title,events):
    # Only user-visible text. No tool calls, permissions, injected commands or internal notes.
    name=re.sub('[^a-zA-Z0-9]','-',cwd)
    if len(name)>200:raise ValueError('path')
    folder=ns.claude/'projects'/name
    folder.mkdir(exist_ok=True)
    if folder.resolve().parent!=(ns.claude/'projects').resolve():raise ValueError('folder')
    f=folder/(sid+'.jsonl')
    if f.exists():
        with f.open('rb') as src:
            head=json.loads(next(src))
            if head.get('castorSource')!=cid:raise ValueError('collision')
            return head['castorThrough']
    records=[];parent=None
    for at,_,user,text,_ in events:
        role='user' if user else 'assistant'
        msg=dict(role=role,content=text)
        if not user:
            msg.update(type='message',id='msg_'+uuid.uuid4().hex,model='codex',content=[dict(type='text',text=text)],stop_reason='end_turn',stop_sequence=None,usage=dict(input_tokens=0,output_tokens=0))
        uid=str(uuid.uuid4())
        records.append(dict(type=role,uuid=uid,parentUuid=parent,isSidechain=False,userType='external',
            sessionId=sid,cwd=cwd,message=msg,castorSource=cid,castorThrough=events[-1][0],
            timestamp=datetime.datetime.fromtimestamp(at,datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')))
        parent=uid
    records.append(dict(type='custom-title',sessionId=sid,customTitle=title[:90]))
    tmp=f.with_suffix('.'+uuid.uuid4().hex+'.tmp')
    try:
        with tmp.open('x',encoding='utf8') as out:
            for d in records:out.write(json.dumps(d,ensure_ascii=False)+'\n')
        tmp.rename(f)
    finally:tmp.unlink(missing_ok=True)
    return events[-1][0]
def scan(api,connect):
    with connect() as db:
        since=ensure(db)
        blocked={s for row in db.execute('select claude,codex from relay_pair') for s in row}
        blocked.update(s for s, in db.execute('select sid from native_links'))
        blocked.update(s for s, in db.execute('select root from relay_exceptions'))
        blocked.update(s for s, in db.execute('select sid from publish_jobs'))
        blocked.update(s for s,v in db.execute('select id,value from preferences') if json.loads(v).get('hidden'))
        blocked.update(s for s, in db.execute('select source from auto_queue where state="done" or due>?',(time.time(),)))
        pending=list(db.execute('select source,target from auto_queue where state="desktop" and due<=?',(time.time(),)))
    blocked.update(j.native for j in list(api._jobs.values()) if j.native)
    for cid,sid in pending:
        with connect() as db:
            if not db.execute('select 1 from relay_pair where claude=? and codex=?',(sid,cid)).fetchone():continue
        f=next((ns.claude/'projects').glob('*/'+sid+'.jsonl'),None)
        if not f:continue
        with f.open('rb') as src:cwd=project(json.loads(next(src))['cwd'])
        if not cwd:continue
        with connect() as db:db.execute('update auto_queue set due=? where source=?',(time.time()+600,cid))
        if publish.open_claude(sid,cwd):
            with connect() as db:db.execute("update auto_queue set state='done' where source=?",(cid,))
        return
    for side,key,f,cwd,title in candidates(since):
        if key in blocked or not f.is_file() or time.time()-f.stat().st_mtime<8:continue
        try:
            uuid.UUID(key)
            if side=='Claude':
                human=first_human(f)
                if not human or ns.ts(human['timestamp'])<since:continue
                cwd=human.get('cwd') or cwd
            cwd=project(cwd)
            if not cwd:continue
            version=ns.stat(f)
            events,meta=ns.read(f,side,gentle=True)
            if not events or meta['active'] or meta['cut'] or events[-1][2] or not events[0][2] or version!=ns.stat(f):continue
            if not ns.human(events[0][3]) or events[0][0]<since:continue
            title=' '.join((title if title and title!=key else events[0][3]).split())[:80]
            if not title:continue
            if side=='Claude':
                with connect() as db:
                    publish.enqueue(db,key,key,cwd,title)
                    db.execute('update publish_jobs set claude=1 where root=?',(key,))
                return
            sid=str(uuid.uuid5(uuid.NAMESPACE_URL,'castor:codex:'+key))
            with connect() as db:
                db.execute('begin immediate')
                if db.execute("select 1 from native_links where sid=?",(key,)).fetchone():continue
                mark=mirror(key,sid,cwd,title,events)
                ns.link(db,key,'Claude',sid,mark);ns.link(db,key,'Codex',key,mark)
                db.execute('insert into relay_pair values(?,?,?,?,?,?)',(key,sid,key,mark,'已从 Codex 接续',str(mark)))
                db.execute("insert or replace into auto_queue values(?,?,?,'desktop',0)",(key,side,sid))
            return
        except (ValueError,OSError,sqlite3.Error,KeyError,StopIteration) as e:
            with connect() as db:db.execute('insert or replace into auto_queue values(?,?,?,?,?)',(key,side,None,type(e).__name__,time.time()+120))
