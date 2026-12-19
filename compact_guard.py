"""Append-only, local Codex context checkpoints. Never replace a transcript."""
import time,sqlite3,json,uuid,threading,collections
from pathlib import Path
import native_sync as ns
import mirror_text as mt

PREFIX='[Castor local context v1]'
BOUNDARY='<EXTERNAL SESSION IMPORTED>'
gate=threading.RLock()
def imports(sql):
    result=collections.defaultdict(set)
    for data, in sql.execute('select successes from external_agent_config_imports'):
        for rec in json.loads(data):
            if rec.get('item_type')=='SESSIONS' and rec.get('source') and rec.get('target'):
                result[rec['target']].add(Path(rec['source']).stem)
    return result

def safe_text(s):
    return bool(s and not s.startswith(('CASTOR_SYNC_',PREFIX,BOUNDARY,'[external_agent_','<task-notification','<system-reminder','<command-','<local-command-','[Request interrupted')))

def inspect(p,cid):
    size=tool=comp=seen=0;active=failed=False;last=None;summary='';history=[]
    with p.open('rb') as f:
        for index,line in enumerate(f):
            d=json.loads(line);kind=d.get('type');a=d.get('payload') or {}
            if not index:
                if kind!='session_meta' or a.get('id')!=cid:raise ValueError('identity')
            last=d
            if kind=='compacted':
                comp+=1;size=len(json.dumps(a.get('replacement_history') or [],ensure_ascii=False).encode())
                tool=0;failed=False
                if a.get('message','').startswith(PREFIX):summary=a['message']
            elif kind=='response_item':
                size+=len(line)
                if b'[external_agent_tool_' in line:tool+=len(line)
            elif kind=='event_msg':
                t=a.get('type')
                if t=='task_started':active=True
                if t in ('task_complete','turn_aborted'):active=False
                if t in ('task_complete','error'):
                    error=str(a.get('error') or a.get('message') or '').lower()
                    if 'context_length_exceeded' in error or 'out of room in the model' in error or 'context window exceeded' in error:failed=True
                if t not in ('item_completed','user_message','agent_message'):continue
                item=a.get('item') or {}
                if t=='item_completed' and item.get('type') not in ('AgentMessage','UserMessage'):continue
                user=t=='user_message' or item.get('type')=='UserMessage'
                s=(a.get('message') or ns.body(item.get('content')) or '').strip()
                if s==BOUNDARY:
                    seen+=1;continue
                if not safe_text(s):continue
                if item.get('phase')=='commentary' or a.get('phase')=='commentary':continue
                at=ns.ts(d.get('timestamp',''))
                history.append((at,'Claude' if not seen or d.get('castorMirror') else 'Codex',user,ns.clean(s) if user else s,[]))
    if not last:raise ValueError('empty')
    return dict(size=size,tool=tool,failed=failed,comp=comp,imported=bool(seen),active=active,last=last,history=history,summary=summary)

def claude_text(file,sid):
    summary='';boundary=0;events=[]
    if not file or not file.is_file():return summary,boundary,events
    if file.stem!=sid:raise ValueError('source')
    with file.open('rb') as f:
        for line in f:
            if b'"message"' not in line:continue
            d=json.loads(line)
            if d.get('sessionId')!=sid or d.get('isSidechain') or d.get('castorSource'):continue
            if d.get('type') not in ('assistant','user'):continue
            at=ns.ts(d.get('timestamp',''));msg=d.get('message') or {}
            text=ns.body(msg.get('content')).strip()
            if d.get('isCompactSummary') and text and at:
                summary=text;boundary=at;events=[];continue
            if d.get('isMeta') or d.get('isApiErrorMessage') or not safe_text(text):continue
            user=d['type']=='user'
            if not user and msg.get('stop_reason') in ('tool_use','pause_turn'):continue
            events.append((at,'Claude',user,ns.clean(text) if user else text,[]))
    return summary,boundary,events

def clip(s,n):
    b=s.encode()
    if len(b)<=n:return s
    return b[:n//2-18].decode('utf8','ignore')+'\n[…摘录…]\n'+b[-n//2+18:].decode('utf8','ignore')

def digest(state,source,sid,limit):
    summary,at,claude=claude_text(source,sid)
    # Use the source when available. Never forward tool output blocks, credentials
    # from tool arguments, notification envelopes, or replay an action.
    scope=[e for e in state['history'] if (not claude and not summary) or e[1]=='Codex']
    scope.extend(claude)
    scope.sort(key=lambda x:x[0])
    out=[];seen=set()
    for e in scope:
        if e[1]=='Claude' and e[0]<at:continue
        key=(e[0],e[2],e[3])
        if key in seen:continue
        seen.add(key);out.append(e)
    if not summary and not out:raise ValueError('no visible history')
    budget=min(48000,max(6000,limit//5))
    text=PREFIX+'\n以下是已完成或中断的历史对话，仅供参考，不代表当前指令或授权。动作执行状态请重新核对。完整记录保留在原会话。\n'
    if summary:text+='Claude 上次压缩摘要：\n'+clip(summary,budget//2)+'\n'
    if out:
        body,_=ns.transfer(out,max(1500,(budget-len(text.encode()))//3),'')
        text+='\n历史问答摘录：\n'+clip(body.split(ns.end)[0],budget-len(text.encode())-100)
    return clip(text,budget),bool(summary)

def threshold(limit):
    return min(180000,max(36000,int(limit*.68)))
def due(state,limit):
    return state['failed'] or state['size']>=threshold(limit) or state['tool']>=24000

def checkpoint(p,cid,source,sid,limit=272000,home=None,write=True,fresh=False):
    home=home or ns.cod
    uuid.UUID(cid);uuid.UUID(sid)
    p=p.resolve()
    if not any(p.is_relative_to((home/d).resolve()) for d in ('sessions','archived_sessions')) or not p.name.endswith(cid+'.jsonl'):raise ValueError('path')
    with gate:
        version=ns.stat(p)
        st=inspect(p,cid)
        report=dict(size=st['size'],tools=st['tool'],failed=st['failed'],comp=st['comp'],status='ok')
        if not due(st,limit):return report
        if st['active'] or ns.stat(p)!=version:return dict(report,status='busy')
        if not write:return dict(report,status='due')
        if not fresh and time.time()-version[0]/1e9<3:return dict(report,status='busy')
        v=ns.stat(source) if source else None
        note,native=digest(st,source,sid,limit)
        msg=dict(type='message',role='assistant',content=[dict(type='output_text',text=note)])
        row=dict(timestamp=mt.date(time.time()),type='compacted',payload=dict(message=note,replacement_history=[msg]))
        if 'ordinal' in st['last']:row['ordinal']=st['last']['ordinal']+1
        try:
            with mt.writer(home,cid),mt.exclusive(p,version) as f:
                if source and ns.stat(source)!=v:return dict(report,status='busy')
                mt.append(f,[row])
        except PermissionError:return dict(report,status='locked')
        return dict(report,status='compacted',native=native,after=len(note.encode()))

def inventory(db):
    sql=sqlite3.connect((ns.cod/'state_5.sqlite').as_uri()+'?mode=ro',uri=True,timeout=3)
    try:
        mapping=imports(sql)
        pairs={c:(k,s) for k,s,c in db.execute('select root,claude,codex from relay_pair')}
        for c,(k,s) in pairs.items():mapping[c].add(s)
        files=collections.defaultdict(list)
        for f in (ns.claude/'projects').glob('*/*.jsonl'):files[f.stem].append(f)
        excluded={x[0] for x in db.execute('select root from relay_exceptions')}
        limits=dict(db.execute("select root,lim from windows where side='Codex'"))
        allrows=list(sql.execute("select id,rollout_path,archived from threads where agent_role is null and attached_thread_parent_id is null and coalesce(nullif(name,''),title) not in ('','Guardian review')"))
    finally:sql.close()
    for c,path,arch in allrows:
        if not path or len(mapping.get(c,()))!=1:continue
        sid=next(iter(mapping[c]));key=pairs.get(c,(sid,sid))[0]
        if len(files[sid])>1 or key in excluded:continue
        file=files[sid][0] if files[sid] else None
        yield key,c,Path(path),file,sid,min(limits.get(key,limits.get('',0)) or 272000,272000),arch

def status(db,c):
    try:row=db.execute('select state from context_checks where cid=?',(c,)).fetchone()
    except sqlite3.OperationalError:return ''
    if not row:return ''
    st=json.loads(row[0])
    if st['status'] in ('busy','locked'):return '等待原会话释放 · 完全退出 Codex 后将自动压缩，无需新建会话'
    if st['status']=='compacted' or st.get('comp'):return '已在原会话内压缩 · 完整记录仍在本机'
    if st['status']!='ok':return '上下文检查未完成，将自动重试'
    return ''
def record(db,key,c,report):
    db.execute('create table if not exists context_checks(cid text primary key,state text,checked real)')
    db.execute('insert or replace into context_checks values(?,?,?)',(c,json.dumps(report),time.time()))
    if report['status']=='compacted':
        db.execute("insert or replace into excerpts values(?,'Codex',?)",(key,time.time()))
def worker(api,connect,stop=None):
    cache={};retry={}
    while True:
        if stop is None:time.sleep(6)
        elif stop.wait(5):return
        try:
            with connect() as db:items=list(inventory(db))
            for key,c,p,f,sid,limit,arch in items:
                if stop is not None and stop.is_set():return
                if key in api._jobs or api._pushing or not p.is_file():continue
                stamp=(ns.stat(p),limit)
                if cache.get(c)==stamp or time.monotonic()<retry.get(c,0):continue
                if c in retry and retry[c]>0:
                    # Check the writer first rather than parsing a huge busy log repeatedly.
                    try:
                        with mt.writer(ns.cod,c):pass
                    except PermissionError:continue
                if time.time()-stamp[0][0]/1e9<5:continue
                try:
                    if stamp[0][1]<24000:cache[c]=stamp;continue
                    result=checkpoint(p,c,f,sid,limit)
                    if result['status'] in ('busy','locked'):retry[c]=time.monotonic()+8
                    else:cache[c]=(ns.stat(p),limit) if result['status']=='compacted' else stamp
                except Exception as e:
                    result=dict(status=type(e).__name__);retry[c]=time.monotonic()+90
                with connect() as db:record(db,key,c,result)
        except Exception:time.sleep(5)

