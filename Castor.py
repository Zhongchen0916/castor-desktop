import sys
if __name__ == '__main__':
    import os
    if os.getenv('CASTOR_ENABLE_NATIVE_SYNC') != '1':
        import ctypes
        ctypes.windll.user32.MessageBoxW(None,
            'Castor can rewrite native chat files and share history across accounts. '
            'Read README.md and use a disposable profile before enabling sync.',
            'Castor | Experimental preview', 48)
        sys.exit(2)
if __name__=='__main__' and getattr(sys,'frozen',False) and sys.argv[1:2] not in (['--sync'],['--window']):
    import tray
    tray.run()
    sys.exit()
if __name__=='__main__' and sys.argv[1:2]==['--sync']:
    import resident
    resident.background()
    sys.exit()
import native_sync as ns
import alignment
import handoff
import publish
import shell
import sys,os,sqlite3,time,uuid,html,traceback
from engine import *
from bridge import catalog,messages,data
import webview
for stream in (sys.stdout,sys.stderr):
    if stream and hasattr(stream,'reconfigure'):stream.reconfigure(errors='replace')
from markdown_it import MarkdownIt
from pygments import highlight
from pygments.lexers import get_lexer_by_name
from pygments.formatters import HtmlFormatter
root=Path(__file__).resolve().parent
base=HOME/'.codex'
dbpath=base/'shared-chat.sqlite'
space=HOME/'Documents/Codex/Relay'
pictures=base/'castor-images'
def connect():
    return sqlite3.connect(dbpath,timeout=10)
def color(code,lang,*args):
    try:return highlight(code,get_lexer_by_name(lang),HtmlFormatter(nowrap=True,noclasses=True,style='monokai')) if lang and len(code)<30000 else ''
    except Exception:return ''
md=MarkdownIt('commonmark',{'html':False,'highlight':color}).enable(['table','strikethrough'])
md.renderer.rules['image']=lambda t,i,*_:html.escape(t[i].content)
md.renderer.rules['link_open']=lambda *args:'<span class="link">'
md.renderer.rules['link_close']=lambda *args:'</span>'
def render(s):return md.render(s)
EFFORTS=('','low','medium','high','xhigh','max','ultra','persistent')
class Note(str):
    """A progress update: shown, but not part of the conversation that is passed on."""
def weave(hist,doing,side,notes):
    """Put progress updates between the operations they were written between."""
    held={}
    for n in notes:held.setdefault(id(n[2]),[]).append(n)
    def split(tools):
        start=0;out=[]
        for at,text,_,n,_ in held.pop(id(tools),[]):
            out.append((at,side,False,Note(text),tools[start:n]));start=max(start,n)
        return out,tools[start:]
    res=[]
    for e in hist:
        if not e[2] and id(e[4]) in held:
            more,rest=split(e[4]);res+=more;e=e[:4]+(rest,)
        res.append(e)
    tail,rest=split(doing[1])
    # Turns run from here carry their own list of operations; their updates go in by time.
    loose=[(n[0],side,False,Note(n[1]),[]) for v in held.values() for n in v]
    res=sorted(res+tail+loose,key=lambda e:e[0])
    return res,(doing[0],rest)
class Api:
    def billing_status(self):
        import billing
        return billing.path.exists()
    def configure_billing(self,value):
        import billing
        if self._jobs:return {'error':'还有任务在执行，请等它们结束。'}
        try:
            if value is not None:
                try:value=billing.normalize(value)
                except ValueError as e:return {'error':str(e)}
                auth=billing.probe(value)
                if not auth.get('ok'):return {'error':'未保存 · '+auth.get('error','验证失败')}
            with self._lock:return {'enabled':billing.save(value)}
        except OSError as e:return {'error':'无法写入本地配置，请检查目录权限。错误码 '+str(e.winerror)}
        except Exception:return {'error':'Windows 加密存储校验失败，请重试。'}
    def test_billing(self):
        import billing
        try:return billing.probe()
        except Exception:return {'error':'无法测试已保存的密钥，请重新保存。'}
    def format_reply(self,s):
        return render(s)
    def _plan_identity(self,provider):
        f=base/'auth.json' if provider=='Codex' else HOME/'.claude/.credentials.json'
        try:return str(f.stat().st_mtime_ns)
        except OSError:return ''
    def recent_plans(self):
        plans={}
        try:
            with connect() as db:
                for provider,identity,raw in db.execute('select provider,identity,info from recent_plans'):
                    if not identity or identity!=self._plan_identity(provider):continue
                    d=json.loads(raw)
                    if 0<=time.time()*1000-d['checked']<900000:plans[provider]=d
        except (sqlite3.Error,ValueError,TypeError,KeyError):pass
        return plans
    def usage(self,provider):
        if provider not in ('Claude','Codex'):return {}
        result=self._query_plan(provider)
        if result.get('windows') and not result.get('issue'):result['checked']=int(time.time()*1000)
        try:
            with connect() as db:
                db.execute('create table if not exists recent_plans(provider text primary key,identity text,info text)')
                if result.get('signedOut'):db.execute('delete from recent_plans where provider=?',(provider,))
                elif result.get('windows') and not result.get('issue'):
                    db.execute('insert or replace into recent_plans values(?,?,?)',(provider,self._plan_identity(provider),json.dumps(result)))
        except sqlite3.Error:pass
        return result
    def _query_plan(self,provider):
        from quota import query
        if provider not in ('Codex','Claude'):return {}
        if provider=='Codex':
            for attempt in range(2):
                try:
                    result=query(provider)
                    if result.get('signedOut'):self._quota=None
                    else:
                        result['checked']=int(time.time()*1000)
                        self._quota=result
                    return result
                except RuntimeError as e:reason=str(e)[:90]
                except Exception as e:reason=type(e).__name__+' '+str(getattr(e,'winerror',''))
                if not attempt:time.sleep(1)
            return dict(self._quota or {'windows':[]},issue=reason)
        try:result=query(provider)
        except Exception:result=dict(plan=None,windows=[],error=True)
        if not result.get('plan') and not result.get('windows'):
            try:
                args=['auth','status','--json'] if provider=='Claude' else ['login','status']
                check=subprocess.run([executable(provider)]+args,capture_output=True,timeout=10,creationflags=HIDE,env=claude_env(),cwd=space)
                if provider=='Claude':result['signedOut']=json.loads(check.stdout).get('loggedIn') is False
                else:result['signedOut']=b'not logged in' in (check.stdout+check.stderr).lower()
            except Exception:pass
        return result
    def __init__(self):
        if getattr(sys,'frozen',False):
            import ctypes
            ctypes.windll.kernel32.SetDllDirectoryW(None)
        self._quota=None
        self._picked=set()
        self._signature=""
        base.mkdir(parents=True,exist_ok=True)
        space.mkdir(parents=True,exist_ok=True)
        with connect() as db:
            ns.ensure(db)
            handoff.ensure(db)
            publish.ensure(db)
            db.execute('create table if not exists seen(root text primary key,token text)')
            db.execute('create table if not exists attachments(root text,question text,paths text,at real)')
            db.execute("create table if not exists chat(id text,question text,provider text,answer text,at integer default (strftime('%s','now')))")
            db.execute("create table if not exists detail(turn integer primary key,tools text,folder text)")
            db.execute("create table if not exists preferences(id text primary key, value text)")
            db.execute("create table if not exists missing_titles(id text primary key)")
            db.execute("create table if not exists branches(id text primary key, parent text,title text,section text,stamp integer,snapshot blob,folder text)")
        self._folders={str(space)}
        self._rows={}
        self._jobs={}
        self._listing=threading.RLock()
        self._warmed=False
        self._focus=''
        self._done={}
        self._live={}
        self._lock=threading.Lock()
        self._pushing=None
        threading.Thread(target=handoff.worker,args=(self,connect),daemon=True).start()
    def sidebar(self):
        with self._listing:return self._sidebar()
    def _sidebar(self):
        version=ns.signature()
        rows={r['id']:r for r in catalog() if not r['scheduled'] and r['id']!=r['title']}
        with connect() as db:
            for k,parent,title,section,stamp,folder in db.execute('select id,parent,title,section,stamp,folder from branches'):
                rows[k]=dict(id=k,title=title,parent=parent,group=(990,section),file=None,time=stamp,folder=folder)
                if folder:self._folders.add(folder)
            ns.index(rows,db)
            for r in rows.values():
                r['claudeManaged']=r.get('kind')=='Code' and bool(r.get('Claude'))
                if r.get('folder'):self._folders.add(r['folder'])
            for k,q,at,cwd in db.execute('select id,question,at,folder from chat left join detail on chat.rowid=detail.turn order by chat.rowid'):
                r=rows.setdefault(k,dict(id=k,title=q[:50],group=(990,'最近对话'),file=None,time=0))
                if r.get('title')=='Claude 会话':r['title']=q[:50]
                r['activity']=max(r.get('activity') or 0,int(at)*1000)
                if cwd and Path(cwd).is_dir():
                    r['folder']=cwd;self._folders.add(cwd)
            for k,job in list(self._jobs.items()):
                # A first turn is not linked yet: show one row under our own id, not a second one under the native id.
                if k in rows:continue
                if job.native and job.native in rows:rows.pop(job.native)
                rows[k]=dict(id=k,title=job.title or '新对话',group=(990,'最近对话'),file=None,time=job.started,activity=int(job.started*1000),folder=job.folder)
            import tri_sync
            tri_sync.ensure(db)
            for k,v in db.execute('select id,value from preferences'):
                meta=json.loads(v)
                if meta.get('hidden'):
                    rows.pop(k,None)
                    # Claude can recreate an empty desktop index after the transcript is gone.
                    for sid, in db.execute("select sid from native_links where root=? and side='Claude'",(k,)):
                        if sid in rows and not rows[sid].get('file') and not rows[sid].get('roll'):rows.pop(sid)
                elif k in rows:
                    if rows[k].get('claudeManaged') and rows[k].get('Codex'):
                        for field in tri_sync.fields:meta.pop(field,None)
                        for field,val in db.execute('select field,val from tri_intent where root=?',(k,)):meta[field]=json.loads(val)
                    rows[k].update(meta)
            for (k,) in db.execute("select id from missing_titles where id not in (select id from chat) and id not in (select id from branches)"):
                if k in rows and not rows[k].get('file') and not any(r.get('parent')==k for r in rows.values()):rows.pop(k)
        for r in rows.values():
            if r.get('section'):r['group']=(980,r['section'])
            r['routeGroup']=r['group'][1]
            if r.get('archived'):r['group']=(1100,'已归档')
            if r.get('parent') not in rows:r['parent']=None
        with connect() as db:handoff.defaults(db,rows)
        self._rows=rows
        self._signature=version
        if not self._warmed:
            self._warmed=True
            threading.Thread(target=lambda:(time.sleep(2),ns.warm(list(rows.values())),ns.tidy()),daemon=True).start()
        models=[x['slug'] for x in data(base/'models_cache.json').get('models',[]) if x.get('visibility')=='list']
        from bridge import desktop
        seen={data(f).get('model') for f in (desktop/'claude-code-sessions').glob('*/*/local_*.json')}
        previous=sorted(v for v in seen if isinstance(v,str) and re.fullmatch(r'claude-[\w.-]+(?:\[1m\])?',v))
        return dict(previous=previous,models=models,folder=str(space),rows=[dict(id=r['id'],title=r['title'],group=r['group'][1],routeGroup=r['routeGroup'],folder=r.get('folder'),revision=ns.revision(r),native=[x for x in ('Claude','Codex') if r.get(x)],missing=not r['file'] and not r.get('roll') and bool(r.get('kind')),**{k:r.get(k) for k in ('parent','pinned','unread','archived','position','claudeManaged')}) for r in sorted(rows.values(),key=lambda r:(r['group'],-(r.get('activity') or r['time']*1000)))])
    def manage(self,key,action,value=None):
        import zlib
        if key not in self._rows:raise ValueError('会话不存在，请刷新')
        if action=='delete' and key in self._jobs:raise ValueError('任务还在执行，请先停止再删除')
        r=self._rows[key]
        with connect() as db:
            def update(k,values):
                old=db.execute('select value from preferences where id=?',(k,)).fetchone()
                meta=json.loads(old[0]) if old else {}
                meta.update(values)
                db.execute('insert or replace into preferences values(?,?)',(k,json.dumps(meta)))
            if (action in ('title','archived','section') and r.get('Claude') and r.get('Codex')) or (action=='section' and key in self._jobs):
                import tri_sync
                if action=='archived':value=bool(value)
                else:
                    value=value.strip()[:60 if action=='section' else 150]
                    if not value:return key
                tri_sync.queue(db,key,action,value)
            if action=='fork':
                history=[(u,n,s,t) for _,n,u,s,t in self._shown(key)]
                if not history:raise ValueError('没有可分叉的聊天内容')
                if isinstance(value,int):history=history[:value]
                # The cut counts what is on screen; updates and waiting questions are not copied, their operations are.
                kept=[];carry=[]
                for u,n,s,t in history:
                    if isinstance(s,Note) or not s:carry+=t;continue
                    if u and t and isinstance(t[0],dict) and t[0].get('queued'):continue
                    if not u:t=carry+t;carry=[]
                    kept.append((u,n,s,t))
                history=kept
                new=str(uuid.uuid4())
                db.execute('insert into branches values(?,?,?,?,?,?,?)',(new,key,r['title'][:80]+' · 分支',r['group'][1],int(time.time()),zlib.compress(json.dumps(history,ensure_ascii=False).encode()),r.get('folder')))
                return new
            elif action in ('unread','pinned','archived'):update(key,{action:bool(value)})
            elif action in ('title','section') and isinstance(value,str) and value.strip():
                if action=='section':update(key,dict(section=value.strip()[:60],parent=None,archived=False,pinned=False,position=None))
                else:update(key,dict(title=value.strip()[:150]))
            elif action=='order':
                for i,k in enumerate(value):
                    if k in self._rows:update(k,dict(position=i))
            elif action=='delete':
                if os.getenv('CASTOR_LINKED_DELETE')!='1':raise ValueError('跨端删除默认关闭，详见 README')
                if value!='confirmed-linked':raise ValueError('请单独确认删除')
                import deletion_sync
                pair=db.execute('select claude,codex from relay_pair where root=?',(key,)).fetchone()
                deletion_sync.queue(db,key,*(pair or (r.get('Claude'),r.get('Codex'))),'Castor')
                db.execute('delete from tri_intent where root=?',(key,))
                db.execute('delete from detail where turn in (select rowid from chat where id=?)',(key,))
                db.execute('delete from chat where id=?',(key,))
                db.execute('delete from branches where id=?',(key,))
                db.execute('delete from publish_jobs where root=?',(key,))
                for (names,) in db.execute('select paths from attachments where root=?',(key,)).fetchall():
                    for n in json.loads(names):(pictures/n).unlink(missing_ok=True)
                db.execute('delete from attachments where root=?',(key,))
                update(key,dict(hidden=True))
            elif action=='folder':os.startfile(r.get('folder') or str(space))
        return key
    def aliases(self):
        try:
            cmd=[executable('Claude'),'-p','--input-format','stream-json','--output-format','stream-json','--verbose','--no-session-persistence']
            req=dict(type='control_request',request_id='catalog',request={'subtype':'initialize'})
            result=subprocess.run(cmd,input=json.dumps(req)+'\n',capture_output=True,encoding='utf8',timeout=18,creationflags=HIDE,cwd=space,env=env())
            for line in result.stdout.splitlines():
                d=json.loads(line)
                if d.get('type')=='control_response' and d['response'].get('request_id')=='catalog':
                    return [i['value'] for i in d['response']['response']['models'] if i.get('value')!='default']
        except Exception:pass
        return []
    def changed(self,key,rev):
        return (key in self._rows and ns.revision(self._rows[key])!=rev) or ns.signature()!=self._signature
    def _events(self,key,cancel=None):
        import zlib
        r=self._rows.get(key,{})
        native,stats=ns.logs(r,cancel=cancel)
        saved=[];extra=[]
        with connect() as db:
            snap=db.execute('select snapshot from branches where id=?',(key,)).fetchone()
            if snap:saved=[(0,n or '分支',u,s,t) for u,n,s,t in json.loads(zlib.decompress(snap[0]))]
            for q,p,a,t,at in db.execute('select question,provider,answer,tools,at from chat left join detail on chat.rowid=detail.turn where id=? order by chat.rowid',(key,)):
                tools=json.loads(t or '[]')
                meta=next((x for x in tools if isinstance(x,dict)),{})
                side=meta.get('side')
                start=meta.get('started',at)
                # Correlate only the local echo of this turn, never equal messages from different turns.
                pos=next((i for i,e in enumerate(native) if side and e[1]==side and e[2] and e[3]==q.strip() and start-5<=e[0]<=at+10),None)
                if pos is None:extra.append((start,side or '本地',True,q,[]))
                ans=[]
                if pos is not None:
                    for j in range(pos+1,len(native)):
                        e=native[j]
                        if e[1]!=side:continue
                        if e[2] or e[0]>at+10:break
                        ans.append(j)
                if ans:
                    idx=ans[-1]
                    # The native log has every operation beside its own message; the saved copy only fills a gap.
                    own=any(native[j][4] for j in ans)
                    native[idx]=native[idx][:4]+((native[idx][4]+[x for x in tools if isinstance(x,dict)]) if own else tools or native[idx][4],)
                else:extra.append((at,side or p,False,a,tools))
        return saved+sorted(native+extra,key=lambda x:x[0]),stats
    def _history(self,key):
        for at,n,u,s,t in self._events(key)[0]:
            yield u,n,s,t
    def _shown(self,key,cancel=None):
        # The running turn is already in the native log, but the page draws it live.
        hist,stats=self._events(key,cancel);job=self._jobs.get(key)
        tail=[];now=[]
        for side,meta in stats.items():
            doing=meta.get('doing',(0,[]))
            notes=[n for n in meta.get('notes',[]) if n[0]>meta.get('baseline',0)]
            if notes:hist,doing=weave(hist,doing,side,notes)
            now.append((side,meta,doing))
        if job:return [e for e in hist if e[0]<job.started]
        for side,meta,(at,tools) in now:
            # Work since the last message, and questions still waiting for their turn.
            if tools and (not hist or at>=hist[-1][0]):tail.append((at,side,False,'',list(tools)))
            tail+=[(x[0],side,True,x[1].strip(),[dict(queued=True)]) for x in meta.get('queued',[]) if time.time()-x[0]<1800]
        return hist+tail
    def fresh(self,key,rev):
        """Cheap check of the one conversation on screen."""
        if key not in self._rows:return ''
        now=ns.revision(self._rows[key])
        return now if now!=rev else ''
    def history(self,key,count,opened=True):
        import base64
        # Only the conversation on screen is worth reading at full speed.
        if opened:self._focus=key
        try:hist=self._shown(key,(lambda:self._focus!=key) if opened else None)
        except ns.Abandoned:return dict(total=0,items=[],abandoned=True)
        with connect() as db:sent=list(db.execute('select question,paths,at from attachments where root=?',(key,)))
        def extra(at,s,t):
            for x in sent:
                if x[0]==s.strip() and x[2]-10<=at<=x[2]+180:
                    sent.remove(x);out=[]
                    for n in json.loads(x[1]):
                        f=pictures/n
                        if f.is_file():out.append('data:image/'+('png' if f.suffix=='.png' else 'jpeg')+';base64,'+base64.b64encode(f.read_bytes()).decode())
                    return [dict(images=out)]
            return []
        return dict(total=len(hist),items=[[u,n,html.escape(s) if u else render(s),(t if t and isinstance(t[0],dict) and t[0].get('queued') else extra(at,s,t)) if u else t] for at,n,u,s,t in hist[-count:]])
    def outline(self,key):
        hist=[(u,n,s,t) for _,n,u,s,t in self._shown(key)]
        out=[]
        for i,(u,n,s,t) in enumerate(hist):
            if not u:continue
            reply=next((x[2] for x in hist[i+1:i+2] if not x[0]),'')
            out.append([i,' '.join(s[:400].split())[:140],' '.join(reply[:500].split())[:180]])
        return out
    def set_window(self,key,provider,lim):
        if key in self._jobs or (key and key not in self._rows) or provider not in ('Claude','ClaudeAPI','Codex') or lim not in (0,100000,200000,300000,400000,500000,1000000):return False
        with connect() as db:db.execute('insert or replace into windows values(?,?,?)',(key,provider,lim))
        return True
    def _state(self,key,provider,model):
        side='Codex' if provider=='Codex' else 'Claude'
        r=self._rows.get(key,{})
        events,stats=self._events(key)
        meta=stats.get(side,{})
        with connect() as db:
            row=db.execute("select lim from windows where root in (?, '') and side=? order by length(root) desc limit 1",(key,provider)).fetchone()
        requested=row[0] if row else 0
        profile=alignment.resolve(r,provider,model)
        cap=1000000
        if side=='Codex':
            cap=profile['nativeCap'] or meta.get('limit') or 272000
        automatic=min(profile['nativeAuto'] or (400000 if side=='Claude' else cap),cap)
        limit=min(requested or automatic,cap)
        mark=r.get('checkpoints',{}).get(side,meta.get('baseline',-1))
        pending=[e for e in events if (not r.get(side) or e[1]!=side or not e[0]) and (e[0]>mark or (not e[0] and mark<0))]
        count=sum(ns.estimate(e[3]) for e in pending)
        return dict(side=side,limit=limit,cap=cap,requested=requested,used=meta.get('usage',0),incoming=count,automatic=automatic,**profile,
            compact=meta.get('compact'),active=meta.get('active'),total=len(events),resume=bool(r.get(side)),
            sources=[x for x in ('Claude','Codex') if r.get(x)],unavailable=r.get('unavailable',[])),pending
    def context_info(self,key,provider,model,cwd=None):
        state=self._state(key,provider,model)[0]
        state['instructions']=alignment.project_files(cwd,state['side']) if cwd in self._folders else []
        with connect() as db:pair=handoff.enabled(db,key,self._rows.get(key,{}));published=publish.state(db,key)
        state.update(published=published,pair=bool(pair),pairState='正在同步…' if self._pushing==key else pair[1] if pair else '',hook=handoff.hook_ready())
        if state['side']=='Codex' and state['pair']:
            import compact_guard as cg
            with connect() as db:
                note=cg.status(db,self._rows.get(key,{}).get('Codex'))
            if note:
                previous=state.get('pairState','') or ''
                state['pairState']=(previous+' · ' if previous.startswith(('待重试','已暂停')) else '')+note
        return state
    def set_pair(self,key,value):
        r=self._rows.get(key,{})
        with self._lock,connect() as db:
            if key in self._jobs or self._pushing or not key or not r.get('Claude') or not r.get('Codex'):return False
            db.execute('delete from relay_pair where root=?',(key,))
            if value is True:
                db.execute('delete from relay_exceptions where root=?',(key,))
                db.execute('insert into relay_pair(root,claude,codex,stamp,state) values(?,?,?,?,?)',(key,r['Claude'],r['Codex'],0,'已开启 · 等待新消息'))
            else:db.execute('insert or ignore into relay_exceptions values(?)',(key,))
            return True
    def claude_hook(self,enable):
        try:return handoff.hook_setup(enable is True)
        except Exception:return False
    def search_local(self,key,query,start):
        from history_tools import query as lookup
        if not key or key not in self._rows:return []
        return lookup(self._events(key)[0],dict(query=str(query)[:160],start=int(start),limit=8))['records']
    def choose(self,folder):
        res=window.create_file_dialog(webview.FileDialog.FOLDER if folder else webview.FileDialog.OPEN,allow_multiple=not folder)
        if res and folder:self._folders.add(res[0])
        if not folder:self._picked.update(res or [])
        return list(res or [])
    def load_image(self,path):
        import base64
        f=Path(path);kind={'.png':'png','.jpg':'jpeg','.jpeg':'jpeg','.webp':'webp','.gif':'gif','.bmp':'bmp'}.get(f.suffix.lower())
        if path not in self._picked or not kind or f.stat().st_size>40e6:return ''
        return 'data:image/'+kind+';base64,'+base64.b64encode(f.read_bytes()).decode()
    def load_clip(self,uri):
        # Pictures inside text copied from Word or PowerPoint. Office keeps them in its own clipboard folder.
        import urllib.request,urllib.parse,tempfile
        try:
            f=Path(urllib.request.url2pathname(urllib.parse.urlparse(uri).path)).resolve()
            if not f.is_relative_to(Path(tempfile.gettempdir()).resolve()) or not re.search(r'[\\/]msohtmlclip\d*[\\/]',str(f)) or not re.fullmatch(r'clip_image\d+\.(png|jpe?g|gif)',f.name,re.I):return ''
            self._picked.add(str(f))
            return self.load_image(str(f))
        except (OSError,ValueError):return ''
    def save_image(self,uri):
        import base64
        m=re.fullmatch(r'data:image/(png|jpeg);base64,([A-Za-z0-9+/=]+)',uri)
        if not m or len(m[2])>7000000:return ''
        raw=base64.b64decode(m[2])
        if not raw.startswith(b'\x89PNG' if m[1]=='png' else b'\xff\xd8'):return ''
        pictures.mkdir(exist_ok=True)
        f=pictures/(uuid.uuid4().hex+('.png' if m[1]=='png' else '.jpg'));f.write_bytes(raw)
        return f.name
    def login(self,name):
        if name not in ('Claude','Codex'):return
        subprocess.Popen([executable(name)]+(['auth','login','--claudeai'] if name=='Claude' else ['login']),creationflags=subprocess.CREATE_NEW_CONSOLE,cwd=space,env=claude_env() if name=='Claude' else env())
    def credit(self,interactive=False):
        import official_credit
        return official_credit.query(interactive is True)
    def open_credit(self):
        os.startfile('https://platform.claude.com/spending/billing')
    def model_settings(self):
        with connect() as db:
            db.execute('create table if not exists model_choices(channel text primary key,model text)')
            return dict(db.execute('select channel,model from model_choices'))
    def efforts(self):
        models={}
        for x in data(base/'models_cache.json').get('models',[]):
            levels=[v.get('effort') for v in x.get('supported_reasoning_levels') or [] if isinstance(v,dict) and v.get('effort')]
            if levels:models[x.get('slug')]=dict(levels=levels,default=x.get('default_reasoning_level') or '')
        config={}
        try:
            for line in (base/'config.toml').read_text(encoding='utf8').splitlines():
                if line.strip().startswith('['):break
                m=re.match(r'\s*(model|model_reasoning_effort)\s*=\s*"([^"]*)"',line)
                if m:config[m[1]]=m[2]
        except OSError:pass
        with connect() as db:
            db.execute('create table if not exists effort_choices(channel text primary key,effort text)')
            saved=dict(db.execute('select channel,effort from effort_choices'))
        return dict(saved=saved,codex=models,model=config.get('model',''),effort=config.get('model_reasoning_effort',''))
    def remember_effort(self,channel,effort):
        if channel not in ('ClaudeAPI','Claude','Codex') or effort not in EFFORTS:return False
        with connect() as db:
            db.execute('create table if not exists effort_choices(channel text primary key,effort text)')
            db.execute('insert or replace into effort_choices values(?,?)',(channel,effort))
        return True
    def live(self):
        """State shown beside each conversation: run, ask or new."""
        import states
        found=states.collect(dict(self._rows))
        for k,token in list(self._done.items()):
            if k not in found or found[k][0]=='new':found[k]=('new',found.get(k,('',''))[1]+token)
        for key,job in list(self._jobs.items()):found[key]=('ask' if job.waiting else 'run','')
        self._live=found
        with connect() as db:seen=dict(db.execute('select root,token from seen'))
        return {k:s for k,(s,token) in found.items() if s!='new' or seen.get(k)!=token}
    def mark_seen(self,key):
        state,token=self._live.get(key,('',''))
        if state!='new':return False
        with connect() as db:db.execute('insert or replace into seen values(?,?)',(key,token))
        return True
    def remember_model(self,channel,model):
        if channel not in ('ClaudeAPI','Claude','Codex') or not re.fullmatch(r'[a-zA-Z0-9._:/-]{0,110}(?:\[1m\])?',model) or model.startswith('-'):return False
        with connect() as db:
            db.execute('create table if not exists model_choices(channel text primary key,model text)')
            db.execute('insert or replace into model_choices values(?,?)',(channel,model))
        return True
    def send(self,key,provider,model,cwd,edit,q,images=None,effort='',group='',confirmed=''):
        def guard(row):
            if provider!='Codex':return
            actual=row.get('routeGroup') or row.get('section') or (row.get('group') or (0,''))[1]
            for name in (group,actual):
                if name in ('Daily','Travel') and name!=confirmed:
                    raise ValueError('私人会话尚未确认使用公司 Codex，消息未发送。请重新选择模型。')
        guard(self._rows.get(key,{}))
        if effort not in EFFORTS:raise ValueError('思考强度无效')
        attach=[pictures/n for n in (images or [])[:10] if re.fullmatch(r'[0-9a-f]{32}\.(png|jpg)',n)]
        if any(not f.is_file() for f in attach):raise ValueError('图片文件已不存在，请重新粘贴')
        if cwd not in self._folders or provider not in ('Claude','Codex','ClaudeAPI') or not re.fullmatch(r'[a-zA-Z0-9._:/-]{0,110}(?:\[1m\])?',model) or model.startswith('-'):raise ValueError('请检查模型名称和工作目录')
        with self._lock:
            if key and key not in self._rows:uuid.UUID(key)
            key=key or str(uuid.uuid4())
            if key in self._jobs:raise ValueError('这个会话已有任务在执行')
            if len(self._jobs)>=8:raise ValueError('同时执行的任务已达 8 个，请等其中一个结束')
            job=Run();job.effort=effort;job.folder=cwd;job.title=self._rows.get(key,{}).get('title') or q.splitlines()[0][:64]
            self._jobs[key]=job
        def work():
            try:
                wait=time.time()+45
                while key==self._pushing and time.time()<wait and not job.stopped:time.sleep(.1)
                if key==self._pushing:raise RuntimeError('正在写入 Codex 上下文，请稍后重试')
                if job.stopped:raise RuntimeError('已停止')
                started_at=time.time()
                if key in self._rows and ns.signature()!=self._signature:
                    self.sidebar()
                    if key not in self._rows:raise RuntimeError('原生记录已变化，请刷新列表。')
                r=self._rows.get(key,{})
                guard(r)
                if provider=='Codex' and r.get('Claude') and r.get('Codex') and r.get('roll'):
                    import compact_guard as cg
                    with connect() as db:
                        setting=db.execute("select lim from windows where root in (?, '') and side='Codex' order by length(root) desc limit 1",(key,)).fetchone()
                    cap=min((setting and setting[0]) or 272000,272000)
                    result=cg.checkpoint(r['roll'],r['Codex'],r.get('file'),r['Claude'],cap)
                    with connect() as db:cg.record(db,key,r['Codex'],result)
                    if result['status'] in ('locked','busy'):
                        raise RuntimeError('原会话正被占用，已保留草稿。请完全退出 Codex，让双子星在原会话内压缩后再发送。')
                    if result['status']=='compacted':job.emit('tool','已在原会话内压缩上下文，完整记录仍保留')
                state,delta=self._state(key,provider,model)
                side=state['side']
                if side in state['unavailable']:raise RuntimeError('原生会话暂不可读，请刷新后再发送。')
                if state['active'] and r.get('roll') and time.time()-r['roll'].stat().st_mtime<180:raise RuntimeError('Codex 正在处理此会话，请等本轮结束。')
                job.resume=r.get(side)
                if not job.effort:job.effort=state['effort']
                job.attach=attach
                if attach:
                    with connect() as db:db.execute('insert into attachments values(?,?,?,?)',(key,q.strip(),json.dumps([f.name for f in attach]),started_at))
                job.history=self._events(key)[0]
                job.title=r.get('title') or q.splitlines()[0][:64]
                job.window=state['limit'] if state['requested'] or side=='Claude' and state['nativeAuto'] else 0
                if job.resume:uuid.UUID(job.resume)
                margin=max(12000,int(state['limit']*.12))
                available=max(4000,state['limit']-margin-state['used']-ns.estimate(q))
                with connect() as db:
                    past=db.execute('select through from excerpts where root=? and side=?',(key,side)).fetchone()
                if past:
                    found=ns.retrieve(self._events(key)[0],q,past[0],side)
                    if found:
                        job.emit('tool','从已压缩历史找回 '+str(len(found))+' 条相关原文片段')
                        delta=found+delta
                prompt,short=ns.transfer(delta,min(available,12000),q)
                if delta:job.emit('tool',('自动摘录' if short else '接续')+' · '+str(len(delta))+' 条跨端消息，完整历史保留在本地')
                try:
                    import carry_images
                    carried=carry_images.collect(r,side,job.history,pictures/'carried') if key in self._rows else []
                    if carried:
                        job.attach=[f for f,_ in carried]+attach
                        prompt=carry_images.annotate(prompt,q,carried)
                        job.emit('tool','带上之前的 '+str(len(carried))+' 张图片')
                except Exception as e:job.emit('tool','之前的图片未能带上：'+str(e)[:80])
                job.emit('tool',side+(' · 恢复原生会话' if job.resume else ' · 创建持久会话'))
                started=time.monotonic()
                ans=job.start(provider,model,cwd,prompt,edit)
                if job.stopped or not ans:raise RuntimeError('未返回文本')
                if job.native and job.resume and job.native!=job.resume:
                    raise RuntimeError('原生客户端另建了会话。原记录仍保留，请刷新查看新分支。')
                with connect() as db:
                    if job.native:
                        ns.link(db,key,side,job.native,started_at)
                        if short:db.execute('insert or replace into excerpts values(?,?,?)',(key,side,started_at))
                        if side=='Claude' and not r.get('Claude') and not r.get('Codex'):publish.enqueue(db,key,job.native,cwd,job.title)
                    label='Claude API' if job.route=='API' else ('Codex 套餐' if provider=='Codex' else 'Claude 套餐')
                    row=db.execute('insert into chat(id,question,provider,answer) values(?,?,?,?)',(key,q,label+(' · '+model if model else ''),ans)).lastrowid
                    info=dict(side=side,native=job.native,started=started_at,seconds=round(time.monotonic()-started),images=job.images,route=job.route)
                    db.execute('insert into detail values(?,?,?)',(row,json.dumps(job.tools+[info]),cwd))
                self._done[key]='t'+str(int(time.time()))
                job.emit('done',key)
            except Exception as e:
                try:self._keep(key,job,cwd)
                except Exception:pass
                job.emit('error','已停止，已执行的文件操作仍会保留。' if job.stopped else str(e)[:1500])
        threading.Thread(target=work,daemon=True).start()
        return key
    def _keep(self,key,job,cwd):
        # An interrupted first turn already exists natively. Link it so the conversation can continue.
        r=self._rows.get(key,{})
        if not job.stopped or not job.native or r.get(job.side):return
        if job.side=='Claude':found=next((ns.claude/'projects').glob('*/'+job.native+'.jsonl'),None)
        else:found=next((ns.cod/'sessions').rglob('rollout*'+job.native+'.jsonl'),None)
        if not found:return
        with connect() as db:
            ns.link(db,key,job.side,job.native,time.time())
            if job.side=='Claude' and not r.get('Codex'):publish.enqueue(db,key,job.native,cwd,job.title)
    def poll(self):
        out={}
        for key,job in list(self._jobs.items()):
            got=[]
            while not job.events.empty():
                k,v=job.events.get();got.append([k,v])
                if k in ('done','error'):self._jobs.pop(key,None);break
            if got:out[key]=got
        return out
    def approve(self,key,n,ok):
        job=self._jobs.get(key)
        return bool(job and job.decide(n,ok is True))
    def respond(self,key,n,value):
        job=self._jobs.get(key)
        return bool(job and isinstance(value,str) and job.decide(n,value[:8000]))
    def slim_window(self):return shell.active
    def window_command(self,name):shell.command(window,name)
    def stop(self,key=None,hard=False):
        # Without a key: everything, when the window closes.
        for k,job in list(self._jobs.items()):
            if key is None or k==key:job.stop(hard is True)
if __name__=='__main__':
    try:
        api=Api()
        try:shell.patch()
        except Exception:pass
        window=webview.create_window('双子星 · Castor',html=(root/'ui.html').read_text(encoding='utf8'),js_api=api,width=1290,height=850,min_size=(860,590),background_color='#181818')
        window.events.closed+=lambda:api.stop(None,True)
        if sys.argv[1:2]==['--window']:
            import resident
            resident.manage(window,api)
        def dark():
            from webview.platforms.winforms import DwmSetWindowAttribute
            hwnd=window.native.Handle.ToInt32()
            for attr,val in [(20,1),(34,0x2c2c2c),(35,0x1f1f1f),(36,0xE7EDEF)]:
                DwmSetWindowAttribute(hwnd,attr,val)
        def slim():
            # The flag lives on CoreWebView2, which is created asynchronously.
            for _ in range(40):
                try:
                    if shell.slim(window):return
                except Exception:pass
                time.sleep(.1)
        window.events.shown+=dark
        window.events.loaded+=slim
        webview.start(gui='edgechromium',private_mode=True,icon=str(root/'relay.ico'))
    except Exception:
        (base/'relay-startup.log').write_text(traceback.format_exc(),encoding='utf8')

