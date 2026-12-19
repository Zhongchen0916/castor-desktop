import argparse, json, sys, datetime
from collections import deque, Counter
from pathlib import Path

base = Path.home()/'.claude'
desktop = Path.home()/'AppData/Local/Claude-Data/claude_pzs8sxrjxfjjc'

cache={}
def data(f):
    # Called for every session on each refresh; nearly all files are unchanged.
    try:s=f.stat();mark=(s.st_mtime_ns,s.st_size)
    except OSError:return read_data(f)
    old=cache.get(f)
    if old and old[0]==mark:return old[1]
    value=read_data(f)
    if value:cache[f]=(mark,value)
    return value
def read_data(f):
    try:
        return json.loads(f.read_bytes())
    except (OSError, ValueError):
        print('窗口信息暂不可读', f.name, file=sys.stderr)
        return {}

def catalog():
    prefs=data(desktop/'claude_desktop_config.json').get('preferences',{}).get('epitaxyPrefs',{})
    groups={}
    for scope,conf in prefs.get('dframe-group-scopes',{}).items():
        sections=prefs.get('dframe-code-sections',{}).get(scope,{}).get('sections',[])
        names={s['id']:(s['order'],s['name']) for s in sections if s.get('kind')=='manual'}
        for key,g in conf.get('assignments',{}).items():
            if g in names:groups[key]=names[g]
    files = {f.stem:f for f in (base/'projects').glob('*/*.jsonl')}
    names = {}
    for f in (base/'sessions').glob('*.json'):
        d=data(f)
        if d.get('name'): names[d.get('sessionId')]=d['name']
    rows=[]
    used=set()
    def add(kind,key,f,d):
        stamp=d.get('lastFocusedAt') or d.get('lastActivityAt') or 0
        if not isinstance(stamp,(int,float)): stamp=0
        if stamp>1e11: stamp/=1000
        modified=f.stat().st_mtime if f else 0
        rows.append(dict(id=key,kind=kind,title=d.get('title') or names.get(key) or key,
            time=stamp or modified,modified=modified,file=f,archived=bool(d.get('isArchived')),
            cwd=d.get('cwd',''),group=groups.get('code:'+d.get('sessionId',''),(999,'未分组')),
            activity=d.get('lastActivityAt') or 0,local=d.get('sessionId'),fork=d.get('forkedFromSessionId'),scheduled=bool(d.get('scheduledTaskId'))))
    for folder,kind in [('claude-code-sessions','Code'),('local-agent-mode-sessions','Cowork')]:
        for m in (desktop/folder).glob('*/*/local_*.json'):
            d=data(m)
            key=d.get('cliSessionId') or m.stem
            f=files.get(key)
            if kind=='Cowork':
                audit=m.with_suffix('')/'audit.jsonl'
                if audit.is_file(): f=audit
            add(kind,key,f,d)
            used.add(key)
    for key,f in files.items():
        if key not in used: add('CLI',key,f,{})
    parents={r['local']:r for r in rows if r['local']}
    for r in rows:
        parent=parents.get(r['fork'])
        if parent and parent!=r:
            r['parent']=parent['id']
            r['group']=parent['group']
    return sorted(rows,key=lambda r:(r['archived'],-r['time']))

def label(r):
    date=datetime.datetime.fromtimestamp(r['time']).strftime('%Y-%m-%d %H:%M') if r['time'] else '未知时间'
    return '  '.join([date,r['kind'],r['id'][:10],('归档 ' if r['archived'] else '')+
        ('' if r['file'] else '[仅标题] '),' '.join(r['title'].split())[:100]])

def messages(f):
    with f.open('rb') as stream:
        for line in stream:
            try: d=json.loads(line)
            except ValueError: continue
            role=d.get('type')
            if role not in ('assistant','user') or d.get('isMeta'): continue
            body=(d.get('message') or {}).get('content',[])
            if isinstance(body,list):
                body='\n'.join(b.get('text','') for b in body if isinstance(b,dict) and b.get('type')=='text')
            if isinstance(body,str) and body.strip():
                yield role,body.strip()

if __name__=='__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    p=argparse.ArgumentParser()
    p.add_argument('query',nargs='?',default='')
    p.add_argument('--read',action='store_true')
    p.add_argument('--stats',action='store_true')
    p.add_argument('--limit',type=int,default=15)
    p.add_argument('--skip',type=int,default=0)
    p.add_argument('--chars',type=int,default=1800)
    p.add_argument('--updated',action='store_true')
    a=p.parse_args()
    rows=catalog()
    if a.stats:
        print(Counter((r['kind'],bool(r['file']),r['archived']) for r in rows))
        print('unique',len(set(r['id'] for r in rows)))
        sys.exit()
    if a.updated: rows.sort(key=lambda r:-r['modified'])
    hits=[r for r in rows if r['id'].startswith(a.query)] or [r for r in rows if a.query.casefold() in r['title'].casefold()]
    if not a.read or len(hits)!=1 or not a.query:
        print(len(hits),'窗口')
        for r in hits[a.skip:a.skip+a.limit]: print(label(r))
        sys.exit()
    r=hits[0]
    print(label(r),r['cwd'])
    if not r['file']: sys.exit('无对应本地聊天文件')
    turns=list(deque(messages(r['file']),maxlen=a.limit+a.skip))
    for role,s in turns[:max(0,len(turns)-a.skip)]:
        print(role,s if len(s)<=a.chars else s[:a.chars//2]+'…[截断]…'+s[-a.chars//2:])
