"""Field-level reconciliation. Missing records never mean delete."""
import os,json,time,sqlite3,uuid
from collections import Counter
import metadata_sync as m
import native_sync as ns
from bridge import data,desktop
fields=('title','archived','section')
def ensure(db):
    db.execute('create table if not exists tri_state(cid text primary key,sid text,snapshot text)')
    db.execute('create table if not exists tri_intent(root text,field text,val text,at integer,primary key(root,field))')
    db.execute('create table if not exists tri_errors(cid text primary key,reason text)')
def queue(db,key,field,value):
    ensure(db)
    db.execute('insert or replace into tri_intent values(?,?,?,?)',(key,field,json.dumps(value),time.time_ns()))
def replace(path,original,edit):
    if path.is_symlink() or not path.is_file():raise ValueError('unsafe')
    raw=path.read_bytes()
    d=json.loads(raw)
    if d!=original:raise RuntimeError('changed')
    edit(d)
    tmp=path.with_suffix('.'+uuid.uuid4().hex+'.tmp')
    try:
        tmp.write_bytes(json.dumps(d,ensure_ascii=False,indent=2).encode())
        if path.read_bytes()!=raw:raise RuntimeError('changed')
        os.replace(tmp,path)
    finally:tmp.unlink(missing_ok=True)
def groups(d):
    p=d['preferences']['epitaxyPrefs']
    scopes=p['dframe-group-scopes']
    if len(scopes)!=1:raise ValueError('ambiguous scope')
    scope=next(iter(scopes))
    return scopes[scope]['assignments'],p['dframe-code-sections'][scope]['sections']
def move(d,key,name):
    a,s=groups(d)
    if not name:a.pop(key,None);return
    manual=[g for g in s if g.get('kind')=='manual']
    matches=[g for g in manual if g['name']==name]
    if len(matches)>1:raise ValueError('duplicate section')
    if not matches:
        new=dict(manual[0],id='cg-'+str(uuid.uuid4()),name=name,members=[],collapsed=False,shown=True,order=max(g['order'] for g in manual)+1)
        s.append(new);matches=[new]
    a[key]=matches[0]['id']
def reconcile(db,api,base=None,folder=desktop):
    ensure(db)
    src={}
    for p in (folder/'claude-code-sessions').glob('*/*/local_*.json'):
        d=data(p);sid=d.get('cliSessionId')
        if sid:src[sid]=None if sid in src or not m.source(d) else (p,d)
    config=folder/'claude_desktop_config.json'
    home=base or ns.cod
    sql=sqlite3.connect((home/'state_5.sqlite').as_uri()+'?mode=ro',uri=True,timeout=2)
    try:
        sql.execute('begin')
        mapping=m.pairs(db,sql)
        rows=list(sql.execute("""select t.id,coalesce(nullif(t.name,''),t.title),t.archived,s.name,t.updated_at_ms,t.section_entered_at_ms,t.rollout_path from threads t left join thread_sections s on t.thread_section_id=s.id where t.agent_role is null and t.attached_thread_parent_id is null"""))
        sections=list(sql.execute('select id,name from thread_sections'))
    finally:sql.close()
    counts=Counter(x for c,*_ in rows for x in mapping.get(c,()))
    roots={(c,s):k for k,c,s in db.execute('select root,codex,claude from relay_pair')}
    disabled={k for k, in db.execute('select root from relay_exceptions')}
    if db.execute("select 1 from sqlite_master where name='preferences'").fetchone():
        disabled.update(k for k,v in db.execute('select id,value from preferences') if json.loads(v).get('hidden'))
    files=Counter(p.stem for p in (ns.claude/'projects').glob('*/*.jsonl'))
    client=None
    try:
        for cid,title,arch,section,updated,entered,path in rows:
            if len(mapping.get(cid,()))!=1:continue
            sid=next(iter(mapping[cid]))
            key=roots.get((cid,sid),sid)
            if files[sid]!=1 or counts[sid]!=1 or not src.get(sid) or key in disabled or key in api._jobs or api._pushing:continue
            try:
                uuid.UUID(cid);uuid.UUID(sid)
                if not path or not m.Path(path).is_file():continue
                p,d=src[sid]
                cfg=data(config);a,s=groups(cfg)
                names={g['id']:g['name'] for g in s if g.get('kind')=='manual'}
                groupkey='code:'+d['sessionId']
                group=names.get(a.get(groupkey)) or names.get(a.get('code:'+(d.get('forkedFromSessionId') or '')))
                left=dict(zip(fields,(*m.source(d),group)))
                right=dict(zip(fields,(title,bool(arch),section)))
                old=db.execute('select snapshot from tri_state where cid=? and sid=?',(cid,sid)).fetchone()
                prev=json.loads(old[0]) if old else left
                intents={f:(at,json.loads(v)) for f,v,at in db.execute('select field,val,at from tri_intent where root=?',(key,))}
                want={}
                for f in fields:
                    choices=[]
                    if left[f]!=prev[f]:choices.append(((config if f=='section' else p).stat().st_mtime_ns,1,left[f]))
                    if old and right[f]!=prev[f]:choices.append((((entered if f=='section' else updated) or updated or 0)*1000000,0,right[f]))
                    if f in intents:
                        at,val=intents[f];choices.append((at,2,None if f=='section' and val=='未分组' else val))
                    want[f]=max(choices)[2] if choices else prev[f]
                if old and not intents and left==right==prev:
                    if db.execute('select 1 from tri_errors where cid=?',(cid,)).fetchone():
                        db.execute('delete from tri_errors where cid=?',(cid,));db.commit()
                    continue
                if not want['title']:continue
                if left['section']!=want['section']:
                    replace(config,cfg,lambda x:move(x,groupkey,want['section']))
                if any(left[f]!=want[f] for f in fields[:2]):
                    def edit(x):
                        if want['title']!=left['title']:x.update(title=want['title'],titleSource='user')
                        x['isArchived']=want['archived']
                    replace(p,d,edit)
                if right!=want:
                    if not client:client=m.Client(base)
                    if right['section']!=want['section']:
                        name=want['section']
                        ids=[i for i,n in sections if n==name]
                        if len(ids)>1:raise ValueError('duplicate')
                        if name and not ids:
                            ids=[client.rpc('threadSection/create',name=name)['section']['id']]
                            sections.append((ids[0],name))
                        client.rpc('thread/section/move',threadId=cid,sectionId=ids[0] if name else None)
                    if title!=want['title'] or bool(arch)!=want['archived']:
                        client.apply((cid,sid,title,bool(arch),want['title'],want['archived']))
                db.execute('insert or replace into tri_state values(?,?,?)',(cid,sid,json.dumps(want)))
                for f,(at,_) in intents.items():db.execute('delete from tri_intent where root=? and field=? and at=?',(key,f,at))
                db.execute('delete from tri_errors where cid=?',(cid,))
                db.commit()
            except Exception as e:
                db.execute('insert or replace into tri_errors values(?,?)',(cid,type(e).__name__));db.commit()
    finally:
        if client:client.close()
def worker(api,connect,stop=None):
    while True:
        if stop is None:time.sleep(4)
        elif stop.wait(4):return
        try:
            with connect() as db:reconcile(db,api)
        except Exception:time.sleep(4)

