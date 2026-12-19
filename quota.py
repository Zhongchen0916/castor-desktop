from engine import *
import time
def query(provider):
    cmd=[executable(provider)]
    if provider=='Claude':
        cmd+=['-p','--input-format','stream-json','--output-format','stream-json','--verbose','--no-session-persistence','--strict-mcp-config','--tools','']
        req=[dict(type='control_request',request_id=t,request={'subtype':t}) for t in ('initialize','get_usage')]
    else:
        cmd+=['app-server']
        req=[dict(method='initialize',id=1,params=dict(clientInfo=dict(name='relay_desktop',version='1'))),dict(method='initialized',params={}),dict(method='account/rateLimits/read',id=2,params={'excludeResetCreditDetails':True})]
    proc=subprocess.Popen(cmd,cwd=HOME/'Documents/Codex/Relay',stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,encoding='utf8',errors='replace',creationflags=HIDE,env=claude_env() if provider=='Claude' else env())
    expired=threading.Event()
    def timeout():
        expired.set()
        proc.kill()
    timer=threading.Timer(15 if provider=='Codex' else 40,timeout)
    timer.start()
    try:
        for r in req:
            proc.stdin.write(json.dumps(r)+'\n')
            proc.stdin.flush()
            if provider=='Codex' and r.get('id')==1:
                for line in proc.stdout:
                    if json.loads(line).get('id')==1:break
        if provider=='Claude':proc.stdin.close()
        for line in proc.stdout:
            d=json.loads(line)
            if provider=='Codex' and d.get('id')==2:
                if d.get('error'):
                    msg=str(d['error'].get('message','')).lower()
                    if any(s in msg for s in ['401','unauthorized','not logged','authentication required','token expired']):return dict(signedOut=True,windows=[])
                    if '403' in msg:raise RuntimeError('访问被拒绝 (403)')
                    if '429' in msg:raise RuntimeError('查询过于频繁 (429)')
                    raise RuntimeError('用量接口错误 '+str(d['error'].get('code','')))
                info=d['result']
                primary=info['rateLimits']
                windows=[]
                pools=info.get('rateLimitsByLimitId') or {'codex':primary}
                for name,pool in pools.items():
                    for k in ['primary','secondary']:
                        w=pool.get(k)
                        if not w:continue
                        m=w.get('windowDurationMins')
                        label={300:'当前时段 · 5 小时',10080:'每周限额',1440:'每日限额'}.get(m,str(m)+' 分钟' if m else '套餐限额')
                        if name!='codex':label=(pool.get('limitName') or name)+' · '+label
                        windows.append([label,w['usedPercent'],w.get('resetsAt')])
                if not windows:raise RuntimeError('当前账号没有返回额度窗口')
                return dict(plan=primary.get('planType'),windows=windows)
            if provider=='Claude' and d.get('response',{}).get('request_id')=='get_usage':
                info=d['response'].get('response',{})
                windows=[]
                limits=info.get('rate_limits') or {}
                if isinstance(limits,dict):
                    for item in limits.get('limits') or []:
                        used=item.get('percent')
                        if not isinstance(used,(int,float)):continue
                        scope=item.get('scope') or {}
                        model=(scope.get('model') or {}).get('display_name') or item.get('scope_key')
                        group=item.get('group')
                        if group=='weekly':label='每周限额 · '+(model or '所有模型')
                        elif group=='session' or item.get('kind')=='five_hour':label='当前时段 · 5 小时'
                        else:label=model or item.get('kind','套餐限额')
                        windows.append([label,used,item.get('resets_at')])
                    for k,w in limits.items():
                        if not isinstance(w,dict):continue
                        used=w.get('used_percentage',w.get('usedPercent',w.get('utilization')))
                        if not isinstance(used,(int,float)):continue
                        label={'five_hour':'当前时段 · 5 小时','seven_day':'每周限额 · 所有模型','seven_day_sonnet':'每周限额 · Sonnet','seven_day_opus':'每周限额 · Opus'}.get(k,k.replace('_',' '))
                        if not any(row[0]==label for row in windows):
                            windows.append([label,used,w.get('resets_at',w.get('resetsAt'))])
                return dict(plan=info.get('subscription_type'),windows=windows)
    finally:
        timer.cancel()
        if proc.poll() is None:proc.terminate()
    raise RuntimeError('查询超时' if expired.is_set() else '服务未返回数据')
