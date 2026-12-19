"""One tool operation as a string: name, title, detail, output, state. Plain strings from older turns stay valid."""
import json
SEP='\x1f'
def cut(s,n):
    s=str(s or '').replace(SEP,' ').strip()
    return s if len(s)<=n else s[:n]+'\n… 已截断，共 '+str(len(s))+' 字'
def line(s,n=160):
    s=' '.join(str(s or '').replace(SEP,' ').split())
    return s if len(s)<=n else s[:n]+'…'
def pack(name,title='',detail='',output='',state=''):
    return SEP.join((line(name,80),line(title,320),cut(detail,3000),cut(output,1500),state))
def finish(op,output,state=''):
    p=op.split(SEP)
    return op if len(p)<5 else SEP.join(p[:3]+[cut(output,1500),state])
def brief(op):
    """What other models get to see: never the full command or its output."""
    p=op.split(SEP)
    return op if len(p)<5 else (p[0]+' '+line(p[1],160)).strip()
def words(v):
    if isinstance(v,str):return v
    if isinstance(v,list):return '\n'.join(b.get('text','') if b.get('type')!='image' else '[图片]' for b in v if isinstance(b,dict))
    return ''
def claude(b):
    a=b.get('input') or {};name=b.get('name') or '工具'
    if not isinstance(a,dict):a={}
    title=a.get('description') or a.get('file_path') or a.get('notebook_path') or a.get('pattern') or a.get('query') or a.get('url') or a.get('path') or a.get('skill') or a.get('summary') or a.get('command') or a.get('action') or ''
    if not title and isinstance(a.get('actions'),list):title=str(len(a['actions']))+' 步：'+'、'.join(str((x.get('input') or {}).get('action') or x.get('name')) for x in a['actions'] if isinstance(x,dict))
    if 'command' in a:detail=a['command']
    elif 'old_string' in a:detail='\n'.join('- '+x for x in str(a['old_string']).split('\n'))+'\n'+'\n'.join('+ '+x for x in str(a.get('new_string','')).split('\n'))
    elif 'content' in a:detail=a['content']
    elif set(a)<={'file_path'}:detail=''
    else:detail=json.dumps(a,ensure_ascii=False,indent=1)
    return pack(name,title if isinstance(title,str) else json.dumps(title,ensure_ascii=False),detail)
KINDS=dict(commandexecution='命令',filechange='编辑',mcptoolcall='工具',dynamictoolcall='工具',websearch='WebSearch',extension='工具')
def codex(i):
    """Same item in the two spellings used by the rollout file and the app-server."""
    kind=str(i.get('type') or '').lower()
    if kind not in KINDS:return None
    name=KINDS[kind];title=detail=output=''
    if kind=='commandexecution':
        c=i.get('command');parsed=[x.get('cmd') for x in i.get('parsed_cmd') or [] if isinstance(x,dict) and x.get('cmd')]
        detail='\n'.join(parsed) or (c[-1] if isinstance(c,list) and c else c or '');title=detail
        output=i.get('aggregated_output') or i.get('aggregatedOutput') or ''
    elif kind=='filechange':
        ch=i.get('changes') or {}
        ch=list(ch.items()) if isinstance(ch,dict) else [(x.get('path'),x) for x in ch]
        title='、'.join(str(p) for p,_ in ch);detail='\n\n'.join(str(p)+'\n'+str(x.get('unified_diff') or x.get('diff') or x.get('content') or '') for p,x in ch)
        output=i.get('stderr') or ''
    elif kind in ('websearch','extension'):
        act=i.get('action') if isinstance(i.get('action'),dict) else {}
        if kind=='extension':name='WebSearch' if 'search' in str(i.get('kind')) else str(i.get('kind') or name)
        title=i.get('query') or act.get('query') or act.get('url') or '';detail='\n'.join(act.get('queries') or []) or title
    else:
        name=i.get('tool') or name;a=i.get('arguments')
        title=(a.get('description') or a.get('query') or a.get('path') or a.get('title') or '') if isinstance(a,dict) else ''
        detail=json.dumps(a,ensure_ascii=False,indent=1) if a else ''
        if not title:title=i.get('server') or ''
        r=i.get('result')
        output=words(r.get('content')) if isinstance(r,dict) else ''
        e=i.get('error')
        if e:output=e.get('message','') if isinstance(e,dict) else str(e)
    code=i.get('exit_code',i.get('exitCode'))
    bad=str(i.get('status')).lower() in ('failed','declined') or code not in (None,0)
    return pack(name,title,detail,output,'失败' if bad else '')
