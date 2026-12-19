"""Read only the visible Ultra credit row in a separate WebView2 profile.
No app bridge, cookies, API keys, invoice fields or payment details are exchanged.
"""
import os,threading,time,json,re
from pathlib import Path
from urllib.parse import urlsplit
URL='https://platform.claude.com/spending/billing'
lock=threading.Lock()
SCRIPT=r"""(()=>{
 if(location.origin!=='https://platform.claude.com'||!/^\/(spending|settings)\/billing\/?$/.test(location.pathname))return null
 const rows=[]
 for(const table of document.querySelectorAll('table,[role="table"]')){
  const header=table.querySelector('thead,tr,[role="row"]')?.innerText||''
  if(!/Remaining balance/i.test(header)||!/Expires on/i.test(header))continue
  for(const row of table.querySelectorAll('tr,[role="row"]')){
   if(!row.getClientRects().length)continue
   const c=[...row.querySelectorAll('td,th,[role="cell"],[role="rowheader"]')].map(x=>x.innerText.trim())
   if(c.length>=4&&/^API credit\s*\(Ultra\)$/i.test(c[0]))rows.push([c[1],c[3]])
  }
 }
 if(rows.length)return {rows}
 if(document.querySelector('input[type=email]')||/Sign in to Claude|Log in to Claude/i.test(document.body.innerText))return {login:true}
 return null
})()"""
def parse(rows):
    if not isinstance(rows,list) or len(rows)!=1:return {'status':'ambiguous'}
    value,expiry=rows[0]
    m=re.fullmatch(r'\s*\$([\d,]+(?:\.\d{1,2})?)\s+of\s+\$([\d,]+(?:\.\d{1,2})?)\s*',value,re.I)
    if not m:return {'status':'format'}
    left,total=(round(float(x.replace(',',''))*100) for x in m.groups())
    if not 0<=left<=total or total<=0:return {'status':'format'}
    return dict(status='ok',remaining=left/100,total=total/100,expires=' '.join(expiry.split())[:72],checked=int(time.time()*1000))
def query(interactive=False):
    if not lock.acquire(False):return {'status':'busy'}
    try:
        from webview.platforms.edgechromium import WinForms as F, WebView2, CoreWebView2CreationProperties
        from System.Threading import Thread,ThreadStart,ApartmentState
        from System import Uri
        output={'status':'unavailable'}
        def work():
            try:
                form=F.Form();form.Text='双子星 · Claude Console 官方账单';form.Width=1020;form.Height=780
                form.StartPosition=F.FormStartPosition.CenterScreen
                view=WebView2();props=CoreWebView2CreationProperties()
                props.UserDataFolder=str(Path(os.environ['LOCALAPPDATA'])/'Castor'/'OfficialBilling')
                view.CreationProperties=props;view.Dock=F.DockStyle.Fill;form.Controls.Add(view)
                timer=F.Timer();timer.Interval=400
                start=time.monotonic();pending=None;last='';since=start;returned=False
                def finish(result):
                    output.update(result);timer.Stop();F.Application.ExitThread()
                def ready(s,e):
                    if not e.IsSuccess:return
                    core=view.CoreWebView2
                    core.Settings.AreHostObjectsAllowed=False
                    core.Settings.IsWebMessageEnabled=False
                    core.Settings.AreDevToolsEnabled=False
                    core.Navigate(URL)
                def tick(*_):
                    nonlocal pending,last,since,returned
                    now=time.monotonic()
                    if now-start>(300 if interactive else 35):return finish({'status':'timeout'})
                    core=view.CoreWebView2
                    if not core:return
                    url=str(core.Source or '')
                    if url!=last:
                        last=url;since=now;pending=None
                        if interactive:form.Text='双子星 · '+(urlsplit(url).hostname or 'Claude Console')
                    if not url.startswith('https://'):return
                    u=urlsplit(url)
                    if u.hostname!='platform.claude.com' or u.path.rstrip('/') not in ('/spending/billing','/settings/billing'):
                        if not interactive and now-since>2:return finish({'status':'login'})
                        if interactive and not returned and u.hostname=='platform.claude.com' and u.path in ('/dashboard','/spending','/','/workspace') and now-since>2:
                            returned=True;core.Navigate(URL)
                        return
                    if pending is None:pending=core.ExecuteScriptAsync(SCRIPT);return
                    if not pending.IsCompleted:return
                    task=pending;pending=None
                    if task.IsFaulted or task.IsCanceled:return
                    d=json.loads(str(task.Result))
                    if not d:return
                    if d.get('login'):
                        if not interactive:finish({'status':'login'})
                        return
                    if d.get('rows'):finish(parse(d['rows']))
                def guarded(*args):
                    try:tick()
                    except Exception:finish({'status':'unavailable'})
                form.FormClosed+=lambda *_:finish({'status':'closed'})
                view.CoreWebView2InitializationCompleted+=ready
                if interactive:form.Show()
                else:
                    form.Opacity=0;form.ShowInTaskbar=False;form.Enabled=False
                    form.StartPosition=F.FormStartPosition.Manual;form.Left=-15000
                    form.Show()
                view.EnsureCoreWebView2Async(None)
                timer.Tick+=guarded;timer.Start()
                try:F.Application.Run()
                finally:
                    timer.Stop();timer.Dispose();view.Dispose();form.Dispose()
            except Exception as e:output.update(status='unavailable',reason=type(e).__name__)
        t=Thread(ThreadStart(work));t.IsBackground=True;t.SetApartmentState(ApartmentState.STA);t.Start()
        if not t.Join(310000 if interactive else 42000):return {'status':'timeout'}
        return output
    except Exception as e:return dict(status='unavailable',reason=type(e).__name__)
    finally:lock.release()
