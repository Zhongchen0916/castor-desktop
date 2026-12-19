import json,time,subprocess,os,shutil,threading,queue,re,base64,sys
from pathlib import Path
HOME=Path.home()
HIDE=subprocess.CREATE_NO_WINDOW
class OutOfCredit(Exception):pass
def claude_env(secret=None):
    d=env()
    for k in ('ANTHROPIC_AUTH_TOKEN','ANTHROPIC_API_KEY','ANTHROPIC_BASE_URL','CLAUDE_CODE_USE_BEDROCK',
              'CLAUDE_CODE_USE_VERTEX','CLAUDE_CODE_USE_FOUNDRY','CLAUDE_CODE_OAUTH_TOKEN','CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR','CLAUDE_CODE_API_KEY_FILE_DESCRIPTOR'):
        d.pop(k,None)
    if secret:d.update(ANTHROPIC_API_KEY=secret,ANTHROPIC_BASE_URL='https://api.anthropic.com')
    return d

def claude_failure(err,api):
    if api and re.search(r'credit balance (?:is )?too low|insufficient credits',err,re.I):
        raise OutOfCredit()
    if re.search(r'OAuth session expired|failed to authenticate|not logged in|please run /login|invalid x-api-key|authentication_error',err,re.I):
        if not api:return 'Claude 套餐需要重新登录。请在「账号与用量」登录 Claude Code 后重发。'
        if 'oauth' in err.lower():return 'Claude API 收到 OAuth 错误，请检查 Claude Code 登录配置。未确认 Key 失效。'
        return 'Claude API 认证失败，请在「账号与用量」测试密钥。'
    return err
import functools
@functools.lru_cache(maxsize=1)
def desktop_codex():
    base=Path(os.environ.get('SystemRoot',r'C:\Windows'))/'System32/WindowsPowerShell/v1.0/powershell.exe'
    for name in ['OpenAI.Codex']:
        try:
            cmd="[Console]::OutputEncoding=[Text.UTF8Encoding]::new(); Get-AppxPackage -Name '"+name+"' | Where-Object Name -eq 'OpenAI.Codex' | Select-Object -ExpandProperty InstallLocation"
            loc=subprocess.check_output([str(base),'-NoProfile','-NonInteractive','-Command',cmd],creationflags=HIDE,timeout=5,stderr=subprocess.DEVNULL,encoding='utf8').strip()
            if loc and Path(loc).is_absolute():
                f=Path(loc)/'app/resources/codex.exe'
                if f.is_file():return str(f)
        except (OSError,subprocess.SubprocessError):pass
    return None
def executable(name):
    if name=='Claude':
        f=HOME/'.local/bin/claude.exe'
        if f.is_file():return str(f)
    if name=='Codex':
        preferred=desktop_codex()
        if preferred and not Path(preferred).is_file():
            desktop_codex.cache_clear()
            preferred=desktop_codex()
        if preferred:return preferred
    f=shutil.which(name.lower()+'.exe',path=os.environ.get('PATH',''))
    if f:return f
    raise RuntimeError('未找到 '+name+' CLI')
def env():
    d=os.environ.copy()
    if d.get('PATH_ORIG'):d['PATH']=d['PATH_ORIG']
    return d
def browser_config(edit):
    if not edit:return None
    root=Path(sys.executable).parent if getattr(sys,'frozen',False) else Path(__file__).resolve().parent
    cli=root/'browser/node_modules/@playwright/mcp/cli.js'
    node=Path(shutil.which('node.exe') or '')
    if not cli.is_file() or not node.is_file():return None
    return dict(command=str(node),args=[str(cli),'--browser','chrome','--isolated','--sandbox','--no-webmcp','--codegen','none'])

class Run:
    def __init__(self):
        self.events=queue.Queue()
        self.stopped=False
        self.p=None
        self.decision=queue.Queue()
        self.waiting=False
        self.asking=0
        self.gate=threading.Lock()
        self.started=time.time()
        self.tools=[]
        self.effort=''
        self.images=[]
        self.has_text=False
        self.route=''
        self.resume=None
        self.native=None
        self.window=0
        self.usage=0
        self.title=''
        self.history=[]
        self.history_url=None;self.desktop_url=None
        self.turn=None
        self.attach=[]
        self.side=''
        self.pipe=threading.Lock()
    def picture(self,b):
        src=b.get('source') or {}
        mime=src.get('media_type','')
        raw=src.get('data','')
        if mime in ('image/png','image/jpeg','image/webp') and 0<len(raw)<3000000 and len(self.images)<6 and re.fullmatch('[a-zA-Z0-9+/=]+',raw):
            self.images.append('data:'+mime+';base64,'+raw)
            self.emit('picture',self.images[-1])
    def stop(self,hard=False):
        self.stopped=True
        self.decision.put(False)
        # Ask the native client to interrupt first, so its transcript closes cleanly and can be resumed.
        if not hard and self.p and self.p.poll() is None and (self.side=='Claude' and self.native or self.turn):
            try:
                if self.side=='Claude':self.write({'type':'control_request','request_id':'castor_stop','request':{'subtype':'interrupt'}})
                else:self.write(dict(id=5,method='turn/interrupt',params=dict(threadId=self.native,turnId=self.turn)))
                timer=threading.Timer(5,self.kill);timer.daemon=True;timer.start()
                return
            except (OSError,ValueError):pass
        self.kill()
    def kill(self):
        if self.p and self.p.poll() is None:
            subprocess.run(['taskkill.exe','/PID',str(self.p.pid),'/T','/F'],creationflags=HIDE,capture_output=True)
    def emit(self,k,v):self.events.put([k,v])
    def ask(self,desc,kind='ask'):
        if self.stopped:return False
        with self.gate:
            while not self.decision.empty():self.decision.get()
            if self.stopped:return False
            self.asking+=1;n=self.asking;self.waiting=True
        self.emit(kind,dict(n=n,body=desc))
        # The conversation may be in the background: wait for the user, not for a clock.
        try:return self.decision.get(timeout=86400)
        except queue.Empty:return False
        finally:self.waiting=False;self.emit('asked',n)
    def decide(self,n,value):
        """One answer per request. A second click must never approve the next request unseen."""
        with self.gate:
            if not self.waiting or n!=self.asking:return False
            self.waiting=False;self.decision.put(value)
            return True
    def finish(self,n,op):
        self.emit('toolend',[self.tools[n],op]);self.tools[n]=op
    def tool(self,t):
        t=t[:600] if '\x1f' not in t else t
        self.tools.append(t)
        self.emit('tool',t)
    def write(self,d):
        with self.pipe:
            self.p.stdin.write(json.dumps(d,ensure_ascii=False)+'\n')
            self.p.stdin.flush()
    def start(self,provider,model,cwd,prompt,edit):
        import history_tools
        server=None
        if self.history:
            try:server,self.history_url=history_tools.serve(self.history,self.tool)
            except OSError:self.emit('tool','本地原文检索暂不可用')
        desktop=None
        self.desktop_url=None
        try:
            import window_tools
            desktop,self.desktop_url=history_tools.serve([],self.tool,window_tools.WindowTools(self.ask,edit))
            return self._start(provider,model,cwd,prompt,edit)
        finally:
            for srv in (server,desktop):
                if srv:srv.shutdown();srv.server_close()
    def _start(self,provider,model,cwd,prompt,edit):
        if provider=='ClaudeAPI':
            import billing
            provider='Claude'
            secret=billing.key()
            if not secret:raise RuntimeError('请先配置 Claude API 密钥')
            if secret:
                try:return self.attempt(provider,model,cwd,prompt,edit,secret)
                except OutOfCredit:
                    if self.tools or self.has_text or self.stopped:raise RuntimeError('API 余额不足，本轮已开始执行，请核实进度后再继续。')
                    if self.native:self.resume=self.native
                    self.emit('tool','API 余额不足，切换到订阅套餐')
                    try:return self.attempt(provider,model,cwd,prompt,edit,None)
                    except Exception as exc:raise RuntimeError('Claude API 本次余额不足，已转套餐。'+str(exc)) from exc
        return self.attempt(provider,model,cwd,prompt,edit,None)
    def attempt(self,provider,model,cwd,prompt,edit,secret):
        cmd=[executable(provider)]
        self.side=provider;self.turn=None
        environment=env()
        environment['CASTOR_MANAGED_TURN']='1'
        self.route='API' if secret else '订阅'
        self.emit('route',self.route)
        browser=browser_config(edit)
        if provider=='Codex':
            cmd+=['app-server','-c','windows.sandbox="mxc"']
            if browser:
                for field,value in browser.items():
                    cmd+=['-c','mcp_servers.castor_browser.'+field+'='+json.dumps(value,ensure_ascii=False)]
                cmd+=['-c','mcp_servers.castor_browser.enabled_tools='+json.dumps(['browser_'+s for s in 'navigate snapshot click type press_key take_screenshot wait_for select_option hover scroll_into_view navigate_back tabs close fill_form'.split()])]
            if self.history_url:cmd+=['-c','mcp_servers.castor_history.url='+json.dumps(self.history_url)]
            if self.desktop_url:cmd+=['-c','mcp_servers.castor_windows.url='+json.dumps(self.desktop_url)]
        else:
            environment=claude_env(secret)
            environment['CASTOR_MANAGED_TURN']='1'
            cmd+=['-p','--input-format','stream-json','--output-format','stream-json','--verbose','--permission-mode','manual' if edit else 'plan','--permission-prompts','host','--autocompact',str(self.window or 'auto')]
            if edit:cmd+=['--permission-prompt-tool','stdio','--chrome']
            else:cmd+=['--no-chrome']
            if self.resume:cmd+=['--resume',self.resume]
            elif self.title:cmd+=['--name',self.title[:90]]
            if model:cmd+=['--model',model]
            if self.effort in ('low','medium','high','xhigh','max'):cmd+=['--effort',self.effort]
            servers={}
            if self.desktop_url:
                servers['castor_windows']={'type':'http','url':self.desktop_url}
                cmd+=['--append-system-prompt','For Windows desktop or existing signed-in Chrome use castor_windows window_action on a specified open window. Isolated Chrome does not share sign-in. Never read passwords.' if edit else 'For private read-only app checks use castor_windows navigation only.','--allowedTools','mcp__castor_windows__window_action']
            if browser:
                servers['castor_browser']=browser
                cmd+=['--append-system-prompt','When the native Chrome tools are missing, use castor_browser for browser requests. It is isolated Chrome without existing logins. Ask before consequential actions.']
            if self.history_url:
                servers['castor_history']={'type':'http','url':self.history_url}
                cmd+=['--allowedTools','mcp__castor_history__conversation_history']
            if servers:cmd+=['--mcp-config',json.dumps({'mcpServers':servers})]
        self.p=subprocess.Popen(cmd,cwd=cwd,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,encoding='utf8',errors='replace',creationflags=HIDE,env=environment)
        try:
            if self.stopped:raise RuntimeError('已停止')
            if provider=='Codex':return self.codex(model,cwd,prompt,edit)
            return self.claude(prompt,edit,secret)
        finally:
            self.p.stdin.close() if self.p.poll() is None else None
            try:self.p.wait(timeout=2)
            except subprocess.TimeoutExpired:self.p.terminate()
    def codex(self,model,cwd,prompt,edit):
        begun={}
        def rpc(i,m,**kw):
            d={'method':m,'params':kw}
            if i:d['id']=i
            self.write(d)
        rpc(1,'initialize',clientInfo={'name':'relay_desktop','version':'1.0'},capabilities={'experimentalApi':True})
        parts=[]
        for line in self.p.stdout:
            d=json.loads(line)
            if 'error' in d:
                if d.get('id')==4:
                    self.emit('tool','Codex 未更新标题')
                    continue
                raise RuntimeError(d['error']['message'])
            m=d.get('method','');p=d.get('params',{});i=d.get('id')
            if m and i is not None:
                if m in ('item/commandExecution/requestApproval','item/fileChange/requestApproval'):
                    ok=edit and self.ask(p.get('command') or json.dumps(p,ensure_ascii=False))
                    self.write(dict(id=i,result={'decision':'accept' if ok else 'decline'}))
                elif m=='item/permissions/requestApproval':
                    ok=edit and self.ask(json.dumps(p,ensure_ascii=False))
                    self.write(dict(id=i,result={'permissions':p['permissions'] if ok else {},'scope':'turn'}))
                elif m=='item/tool/requestUserInput':
                    answers={}
                    for question in p['questions']:
                        result=False if question.get('isSecret') else self.ask(question,'question')
                        answers[question['id']]={'answers':[result] if isinstance(result,str) and result else []}
                    self.write(dict(id=i,result={'answers':answers}))
                elif m=='mcpServer/elicitation/request':
                    result={'action':'decline'}
                    meta=p.get('_meta') or {}
                    server=p.get('serverName')
                    if ((edit or server=='castor_windows') and p.get('threadId')==self.native and p.get('turnId') in (None,self.turn)
                        and server in ('castor_browser','cua_repl','castor_windows') and p.get('mode')=='form'
                        and isinstance(meta,dict) and meta.get('codex_approval_kind')=='mcp_tool_call'
                        and p.get('requestedSchema')=={'type':'object','properties':{}}
                        and isinstance(meta.get('tool_params'),dict) and meta.get('tool_name')):
                        desc='mcp__'+server+'__'+meta['tool_name']+'\n'+json.dumps(meta['tool_params'],ensure_ascii=False,indent=2)
                        if (server=='castor_windows' and self.desktop_url and meta['tool_name']=='window_action') or self.ask(desc):result={'action':'accept','content':{}}
                    else:self.emit('tool','MCP 请求额外授权，请在原生客户端处理')
                    self.write(dict(id=i,result=result))
                else:
                    self.emit('tool','请在原生客户端处理：'+m)
                    self.write(dict(id=i,error={'code':-32601,'message':'Unsupported interactive request'}))
            elif not m and i==1:
                rpc(None,'initialized')
                opts=dict(cwd=cwd,model=model or None,approvalPolicy='on-request',approvalsReviewer='user',sandbox='workspace-write' if edit else 'read-only')
                if self.window:opts['config']={'model_auto_compact_token_limit':self.window}
                if self.resume:rpc(2,'thread/resume',threadId=self.resume,excludeTurns=True,**opts)
                else:rpc(2,'thread/start',ephemeral=False,**opts)
            elif not m and i==2:
                self.native=d['result']['thread']['id']
                if self.resume and self.native!=self.resume:raise RuntimeError('原生会话 ID 不匹配，已暂停')
                if not self.resume and self.title:rpc(4,'thread/name/set',threadId=self.native,name=self.title[:90])
                rpc(3,'turn/start',threadId=self.native,input=[{'type':'text','text':prompt}]+[{'type':'localImage','path':str(f)} for f in self.attach],**(dict(effort=self.effort) if self.effort else {}))
            elif m=='turn/started':self.turn=p['turn']['id']
            elif m=='thread/tokenUsage/updated':
                self.usage=p.get('tokenUsage',{}).get('last',{}).get('totalTokens',0)
                self.emit('usage',self.usage)
            elif m=='thread/compacted':self.emit('tool','Codex 已压缩上下文')
            elif m=='item/agentMessage/delta':self.emit('text',p['delta'])
            elif m in ('item/started','item/completed'):
                item=p['item'];k=item['type']
                if m=='item/completed' and k=='agentMessage':parts.append(item['text'])
                if m=='item/completed' and k in ('commandExecution','fileChange','mcpToolCall','webSearch','dynamicToolCall'):
                    import ops
                    op=ops.codex(item)
                    if item.get('id') in begun:
                        self.finish(begun.pop(item['id']),op)
                    else:self.tool(op)
                    for block in (item.get('result') or {}).get('content',[]) if isinstance(item.get('result'),dict) else []:
                        if block.get('type')=='image':self.picture({'source':{'data':block.get('data',''),'media_type':block.get('mimeType','')}})
                if m=='item/started' and k in ('commandExecution','fileChange','mcpToolCall','webSearch','dynamicToolCall'):
                    import ops
                    begun[item.get('id')]=len(self.tools);self.tool(ops.codex(item))
            elif m=='turn/completed':
                t=p['turn']
                if t['status']!='completed':raise RuntimeError((t.get('error') or {}).get('message',t['status']))
                return '\n\n'.join(parts)
        raise RuntimeError('Codex 已退出，请检查登录状态及模型权限')
    def claude(self,prompt,edit,secret):
        begun={}
        content=prompt
        if self.attach:
            content=[{'type':'image','source':{'type':'base64','media_type':{'.png':'image/png','.webp':'image/webp','.gif':'image/gif'}.get(f.suffix,'image/jpeg'),'data':base64.b64encode(f.read_bytes()).decode()}} for f in self.attach]+[{'type':'text','text':prompt}]
        self.write({'type':'user','message':{'role':'user','content':content}})
        for line in self.p.stdout:
            d=json.loads(line.replace(secret,'[已隐藏]') if secret else line);k=d.get('type')
            if k=='system' and d.get('subtype')=='init':
                self.native=d.get('session_id')
                if self.resume and self.native and self.resume!=self.native:
                    self.emit('tool','Claude 返回了新的会话 ID，请检查原会话是否正在使用')
                source=d.get('apiKeySource')
                if (secret and source in ('none','subscription','claude.ai')) or (not secret and source in ('ANTHROPIC_API_KEY','apiKeyHelper')):
                    self.p.terminate()
                    raise RuntimeError('Claude 实际认证方式与所选计费方式不符，请检查 Claude Code 配置。')
            if k=='system' and d.get('subtype')=='compact_boundary':self.emit('tool','Claude 已压缩上下文')
            if k=='user':
                for part in d.get('message',{}).get('content',[]):
                    if isinstance(part,dict) and part.get('type')=='tool_result':
                        if part.get('tool_use_id') in begun:
                            import ops
                            n=begun.pop(part['tool_use_id']);self.finish(n,ops.finish(self.tools[n],ops.words(part.get('content')),'失败' if part.get('is_error') else ''))
                        for b in part.get('content') or []:
                            if isinstance(b,dict) and b.get('type')=='image':self.picture(b)
            if k=='control_request':
                r=d['request']
                if r.get('subtype')=='can_use_tool' and r.get('tool_name')=='AskUserQuestion':
                    form=r.get('input') or {};answers={}
                    for question in form.get('questions',[]):
                        if not question.get('question') or question.get('isSecret'):continue
                        answer=self.ask(question,'question')
                        if answer:answers[question['question']]=answer
                    res={'behavior':'allow','updatedInput':dict(form,answers=answers)} if answers else {'behavior':'deny','message':'已跳过'}
                    self.write({'type':'control_response','response':{'subtype':'success','request_id':d['request_id'],'response':res}})
                    continue
                ok=r.get('subtype')=='can_use_tool' and (r.get('tool_name')=='mcp__castor_history__conversation_history' and bool(self.history_url) or r.get('tool_name')=='mcp__castor_windows__window_action' and bool(self.desktop_url) or edit and self.ask(r['tool_name']+'\n'+json.dumps(r['input'],ensure_ascii=False,indent=2)))
                res={'behavior':'allow','updatedInput':r['input']} if ok else {'behavior':'deny','message':'未授权'}
                self.write({'type':'control_response','response':{'subtype':'success','request_id':d['request_id'],'response':res}})
            if k=='assistant':
                u=d.get('message',{}).get('usage') or {}
                if u:
                    self.usage=sum(u.get(x,0) or 0 for x in ('input_tokens','cache_read_input_tokens','cache_creation_input_tokens','output_tokens'))
                    self.emit('usage',self.usage)
                if d.get('isApiErrorMessage') or d.get('error'):continue
                for b in d['message']['content']:
                    if b['type']=='tool_use':
                        import ops
                        begun[b.get('id')]=len(self.tools);self.tool(ops.claude(b))
                    if b['type']=='text':
                        self.has_text=True
                        self.emit('text',b['text'])
            if k=='result':
                self.native=d.get('session_id') or self.native
                if secret:
                    import billing
                    try:billing.debit(d.get('total_cost_usd'))
                    except Exception:pass
                if d.get('is_error'):
                    err=d.get('result') or str(d.get('errors'))
                    raise RuntimeError(claude_failure(err,bool(secret)))
                return d.get('result','')
        raise RuntimeError('Claude 已退出，请检查登录状态及模型权限')
