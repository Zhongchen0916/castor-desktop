"""Live state of native sessions: running, waiting for the user, finished but unread. Reads only."""
import json,time,sqlite3,ctypes as C
from ctypes import wintypes as W
from pathlib import Path
import native_sync as ns
from bridge import base as claude,desktop
kernel=C.WinDLL('kernel32',use_last_error=True)
kernel.OpenProcess.argtypes=[W.DWORD,W.BOOL,W.DWORD];kernel.OpenProcess.restype=W.HANDLE
kernel.CloseHandle.argtypes=[W.HANDLE]
kernel.GetProcessTimes.argtypes=[W.HANDLE]+[C.POINTER(W.FILETIME)]*4
kernel.GetExitCodeProcess.argtypes=[W.HANDLE,C.POINTER(W.DWORD)]
cache={}
def cached(path,make):
    mark=ns.stat(path);old=cache.get(path)
    if old and old[0]==mark:return old[1]
    try:value=make(path)
    except (OSError,ValueError):return old[1] if old else None
    cache[path]=(mark,value)
    return value
def load(path):return json.loads(path.read_text(encoding='utf8'))
def alive(pid,born):
    """A state file outlives a crashed process, and Windows reuses process ids."""
    h=kernel.OpenProcess(0x1000,False,int(pid))
    if not h:return False
    try:
        code=W.DWORD();t=[W.FILETIME() for _ in range(4)]
        if not kernel.GetExitCodeProcess(h,C.byref(code)) or code.value!=259:return False
        if not born or not kernel.GetProcessTimes(h,*[C.byref(x) for x in t]):return True
        return abs(((t[0].dwHighDateTime<<32)|t[0].dwLowDateTime)-int(born))<20_000_000
    finally:kernel.CloseHandle(h)
def lines_back(path,limit=16_000_000):
    """Complete lines from the end of a file that may be very large."""
    with path.open('rb') as f:
        f.seek(0,2);pos=f.tell();stop=max(0,pos-limit);rest=b''
        while pos>stop:
            n=min(262144,pos-stop);pos-=n;f.seek(pos)
            parts=(f.read(n)+rest).split(b'\n');rest=parts[0]
            for x in reversed(parts[1:]):
                if x.strip():yield x
        if not stop and rest.strip():yield rest
ASKS=('AskUserQuestion','ExitPlanMode')
def claude_asks(path):
    """The last thing in the log is a question to the user that has no answer yet."""
    done=set()
    for n,line in enumerate(lines_back(path,2_000_000)):
        if n>60:break
        try:d=json.loads(line)
        except ValueError:continue
        if d.get('isSidechain') or d.get('type') not in ('user','assistant'):continue
        blocks=(d.get('message') or {}).get('content')
        if not isinstance(blocks,list):return False
        for b in blocks:
            if not isinstance(b,dict):continue
            if b.get('type')=='tool_result':done.add(b.get('tool_use_id'))
            if b.get('type')=='tool_use' and b.get('name') in ASKS:return b.get('id') not in done
        if d['type']=='assistant':return False
    return False
def codex_turn(path):
    """run, ask or '' from the newest turn marker of a rollout."""
    done=set();asks=False
    for line in lines_back(path):
        if b'"event_msg"' not in line and b'request_user_input' not in line and b'_call_output"' not in line:continue
        try:p=json.loads(line).get('payload') or {}
        except ValueError:continue
        kind=p.get('type')
        if kind in ('function_call_output','custom_tool_call_output'):done.add(p.get('call_id'))
        elif kind=='function_call' and p.get('name')=='request_user_input' and p.get('call_id') not in done:asks=True
        elif kind in ('task_complete','turn_aborted'):return ''
        elif kind=='task_started':return 'ask' if asks else 'run'
    return ''
def collect(rows):
    """{root: (state, finish token)}; the token changes whenever another turn finishes."""
    out={};by={};now=time.time()
    for f in (claude/'sessions').glob('*.json'):
        d=cached(f,load)
        if not isinstance(d,dict) or d.get('status') not in ('busy','waiting') or not d.get('pid') or not d.get('sessionId'):continue
        if alive(d['pid'],d.get('procStart')):by[d['sessionId']]='ask' if d['status']=='waiting' else 'run'
    read={}
    for f in (desktop/'claude-code-sessions').glob('*/*/local_*.json'):
        d=cached(f,load)
        if isinstance(d,dict) and d.get('cliSessionId') and d.get('lastTurnEdgeAt') and not d.get('turnOpenAt'):
            read[d['cliSessionId']]=(d['lastTurnEdgeAt'],d['lastTurnEdgeAt']>(d.get('lastFocusedAt') or 0))
    unread={}
    db=ns.cod/'state_5.sqlite'
    if db.exists():
        try:
            con=sqlite3.connect(db.as_uri()+'?mode=ro',uri=True,timeout=1)
            try:unread=dict(con.execute('select thread_id,coalesce(last_published_turn,first_unread_turn) from thread_read_receipts where first_unread_turn is not null'))
            finally:con.close()
        except sqlite3.Error:pass
    for k,r in rows.items():
        state='';token=''
        c=r.get('Claude');x=r.get('Codex')
        if c in by:
            state=by[c]
            if state=='run' and r.get('file') and cached(r['file'],claude_asks):state='ask'
        if x and r.get('roll') and state!='ask' and now-ns.stat(r['roll'])[0]/1e9<1800:
            state=cached(r['roll'],codex_turn) or state
        if not state:
            if c in read and read[c][1]:state='new';token+='c'+str(read[c][0])
            if x in unread:state='new';token+='x'+str(unread[x])
        if state:out[k]=(state,token)
    return out
