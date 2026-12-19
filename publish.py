"""Publish one completed Castor conversation through the native CLI interfaces."""
from pathlib import Path
import json,sqlite3,threading,subprocess,time,uuid
from engine import executable,env,HIDE
import native_sync as ns
from bridge import desktop
def desktop_entry(sid):
    for f in (desktop/'claude-code-sessions').glob('*/*/local_*.json'):
        try:
            d=json.loads(f.read_bytes())
            if d.get('cliSessionId')==sid:return d
        except (ValueError,OSError):pass
def open_claude(sid,cwd):
    uuid.UUID(sid)
    if desktop_entry(sid):return True
    f=subprocess.STARTUPINFO()
    f.dwFlags|=subprocess.STARTF_USESHOWWINDOW
    f.wShowWindow=0
    e=env()
    for name in ('ANTHROPIC_API_KEY','ANTHROPIC_BASE_URL','ANTHROPIC_AUTH_TOKEN','CASTOR_MANAGED_TURN'):e.pop(name,None)
    p=subprocess.run([executable('Claude'),'--desktop','--resume',sid],cwd=cwd,env=e,creationflags=subprocess.CREATE_NEW_CONSOLE,startupinfo=f,timeout=18)
    if p.returncode:return False
    for _ in range(16):
        if desktop_entry(sid):return True
        time.sleep(.4)
    return False

def imported(sid):
    state=ns.cod/'state_5.sqlite'
    if not state.exists():return None
    c=sqlite3.connect(state.as_uri()+'?mode=ro',uri=True)
    try:
        for a, in c.execute('select successes from external_agent_config_imports order by completed_at_ms desc'):
            for x in json.loads(a):
                if x.get('item_type')=='SESSIONS' and Path(x.get('source') or '').stem==sid:
                    target=x['target']
                    if c.execute('select 1 from threads where id=? and archived=0',(target,)).fetchone():return target
                    raise RuntimeError('此会话已在 Codex 归档')
    finally:c.close()
def one(sid,cwd,title):
    uuid.UUID(sid)
    path=next((ns.claude/'projects').glob('*/'+sid+'.jsonl')).resolve()
    if not path.is_relative_to((ns.claude/'projects').resolve()) or path.stem!=sid:raise ValueError()
    existing=imported(sid)
    if existing:return existing
    p=subprocess.Popen([executable('Codex'),'app-server'],cwd=cwd,env=env(),creationflags=HIDE,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,encoding='utf8',errors='replace')
    timer=threading.Timer(28,p.kill);timer.start()
    def rpc(i,method,**params):
        d=dict(method=method,params=params)
        if i:d['id']=i
        p.stdin.write(json.dumps(d)+'\n');p.stdin.flush()
    try:
        rpc(1,'initialize',clientInfo=dict(name='castor_import',version='1'),capabilities=dict(experimentalApi=True))
        for line in p.stdout:
            d=json.loads(line)
            if d.get('error'):raise RuntimeError('Codex 请求失败 '+str(d['error'].get('code')))
            if d.get('id')==1:
                rpc(None,'initialized')
                item=dict(itemType='SESSIONS',description='Castor single conversation',cwd=None,details=dict(sessions=[dict(path=str(path),cwd=str(cwd),title=title[:80])]))
                rpc(2,'externalAgentConfig/import',migrationItems=[item],source='claude-code')
            if d.get('method')=='externalAgentConfig/import/completed':
                for _ in range(20):
                    target=imported(sid)
                    if target:return target
                    time.sleep(.1)
                raise RuntimeError('Codex 未返回会话')
        raise RuntimeError('Codex 导入超时')
    finally:
        timer.cancel()
        try:p.stdin.close();p.wait(timeout=2)
        except (OSError,subprocess.TimeoutExpired):p.kill()

def ensure(db):
    db.execute('create table if not exists publish_jobs(root text primary key,sid text,cwd text,title text,codex integer default 0,claude integer default 0,tries integer default 0,due real default 0,state text)')
def enqueue(db,root,sid,cwd,title):
    uuid.UUID(sid)
    db.execute("insert or ignore into publish_jobs(root,sid,cwd,title,state) values(?,?,?,?,'正在登记到两端')",(root,sid,str(cwd),title[:80]))
def state(db,root):
    row=db.execute('select state from publish_jobs where root=?',(root,)).fetchone()
    return row[0] if row else ''
def step(api,connect):
    """Register one new conversation with both native apps while Castor is idle."""
    with connect() as db:
        row=db.execute('select root,sid,cwd,title,codex,claude,tries from publish_jobs where (codex=0 or claude=0) and tries<3 and due<? order by rowid limit 1',(time.time(),)).fetchone()
    if not row:return False
    root,sid,cwd,title,codex,claude,tries=row
    path=next((ns.claude/'projects').glob('*/'+sid+'.jsonl'),None)
    if path and time.time()-path.stat().st_mtime<2:return False
    with api._lock:
        if root in api._jobs or api._pushing:return False
        api._pushing=root
    errors=[]
    try:
        if not codex:
            try:
                if not path:raise RuntimeError('原生记录不存在')
                events=ns.read(path,'Claude',ns.stat(path))[0]
                with connect() as db:known=db.execute("select sid from native_links where root=? and side='Codex'",(root,)).fetchone()
                if not known:
                    target=one(sid,cwd,title)
                    # Reduce the model input immediately after import, before the next UI refresh.
                    import compact_guard as cg
                    reader=sqlite3.connect((ns.cod/'state_5.sqlite').as_uri()+'?mode=ro',uri=True,timeout=2)
                    try:roll=reader.execute('select rollout_path from threads where id=?',(target,)).fetchone()
                    finally:reader.close()
                    if roll and roll[0]:
                        try:report=cg.checkpoint(Path(roll[0]),target,path,sid,fresh=True)
                        except Exception as exc:report=dict(status=type(exc).__name__)
                        with connect() as db:cg.record(db,root,target,report)
                    with connect() as db:ns.link(db,root,'Codex',target,max([e[0] for e in events] or [time.time()]))
                codex=1
            except Exception as e:errors.append('Codex 登记失败：'+str(e)[:80])
    finally:api._pushing=None
    if not claude:
        try:
            if not open_claude(sid,cwd):raise RuntimeError('桌面端未响应')
            claude=1
        except Exception as e:errors.append('Claude 登记失败：'+str(e)[:80])
    tries+=bool(errors)
    note='；'.join(errors)+('，稍后重试' if tries<3 else '') if errors else '已登记到 Claude Code 和 Codex'
    with connect() as db:db.execute('update publish_jobs set codex=?,claude=?,tries=?,due=?,state=? where root=?',(codex,claude,tries,time.time()+120 if errors else 0,note,root))
    return True
