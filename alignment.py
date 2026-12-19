"""Resolve the provider's native preferences without reading message bodies."""
import re,sqlite3
from pathlib import Path
from bridge import desktop,data
home=Path.home()
claude_levels=('low','medium','high','xhigh','max')
def codex_config():
    out={}
    try:
        for line in (home/'.codex/config.toml').read_text('utf-8-sig').splitlines():
            if line.lstrip().startswith('['):break
            m=re.match(r"""^\s*(model|model_reasoning_effort|model_context_window|model_auto_compact_token_limit)\s*=\s*["']?([\w.-]+)""",line)
            if m:out[m[1]]=m[2]
    except OSError:pass
    return out
def number(v):
    try:return int(v) if 0<int(v)<=10000000 else 0
    except (TypeError,ValueError):return 0
def resolve(row,provider,model):
    source='引擎默认';effort='';window=0;memory='';auto=0
    if provider=='Codex':
        cfg=codex_config();model=model or cfg.get('model')
        m=next((v for v in data(home/'.codex/models_cache.json').get('models',[]) if v.get('slug')==model),{})
        levels=[v.get('effort') for v in m.get('supported_reasoning_levels',[])] or ['low','medium','high','xhigh']
        window=number(m.get('context_window'))
        if model==cfg.get('model'):
            window=number(cfg.get('model_context_window')) or window
            auto=number(cfg.get('model_auto_compact_token_limit'))
        if row.get('Codex'):
            try:
                db=sqlite3.connect((home/'.codex/state_5.sqlite').as_uri()+'?mode=ro',uri=True,timeout=.5)
                try:x=db.execute('select model,reasoning_effort,memory_mode from threads where id=?',(row['Codex'],)).fetchone()
                finally:db.close()
                if x:
                    memory=x[2]
                    if x[0]==model and x[1] in levels:effort=x[1];source='Codex 会话'
            except sqlite3.Error:pass
        if not effort and cfg.get('model_reasoning_effort') in levels:effort=cfg['model_reasoning_effort'];source='Codex 配置'
    else:
        settings=data(home/'.claude/settings.json')
        default=settings.get('effortLevel')
        if default in claude_levels:effort=default;source='Claude Code 设置'
        pool=[]
        for f in (desktop/'claude-code-sessions').glob('*/*/local_*.json'):
            d=data(f)
            if d.get('model')!=model or d.get('scheduledTaskId') or d.get('isArchived'):continue
            if row.get('Claude') and row['Claude']==d.get('cliSessionId'):
                if d.get('effort') in claude_levels:effort=d['effort'];source='Claude 会话'
                auto=number(d.get('autoCompactWindow'))
                break
            if d.get('effort') in claude_levels:
                pool.append((number_epoch(d),d['effort']))
        if not effort and pool:effort=max(pool)[1];source='同型号最近设置'
    return dict(effort=effort,effortSource=source,nativeCap=window,nativeAuto=auto,memoryMode=memory)
def number_epoch(d):
    v=d.get('lastFocusedAt') or d.get('lastActivityAt')
    return v if isinstance(v,(float,int)) else 0
def project_files(cwd,side):
    if not cwd:return []
    folder=Path(cwd)
    names=('AGENTS.override.md','AGENTS.md') if side=='Codex' else ('CLAUDE.md','.claude/CLAUDE.md','CLAUDE.local.md')
    found=[]
    for p in (folder,*folder.parents):
        for name in names:
            if (p/name).is_file():
                found.append(str(p/name))
                if side=='Codex':break
        if (p/'.git').exists():break
    return found
