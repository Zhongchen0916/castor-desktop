import ctypes as C,re,os
import time,sqlite3,math,datetime,hashlib
from pathlib import Path
path=Path.home()/'.codex/castor-api.dpapi'
def stamp():
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else ''
def ledger():
    db=sqlite3.connect(path.parent/'shared-chat.sqlite',timeout=5)
    db.execute('create table if not exists ultra_credit(id integer primary key, token text, balance real, checked real, expiry real, spend real, unknown integer)')
    return db
def reconcile(amount,expiry,source='手动核对'):
    n=float(amount)
    end=datetime.datetime.fromisoformat(expiry).timestamp()
    if not 0<=n<=200 or end<=time.time() or not path.exists():return False
    with ledger() as db:
        db.execute('create table if not exists credit_snapshots(token text,amount real,checked real,expiry real,source text)')
        db.execute('insert into credit_snapshots values(?,?,?,?,?)',(stamp(),n,time.time(),end,source))
    return True
def debit(cost):
    # CLI session estimates do not measure a Console grant balance.
    return None
def credit():
    with ledger() as db:
        db.execute('create table if not exists credit_snapshots(token text,amount real,checked real,expiry real,source text)')
        row=db.execute('select amount,checked,expiry,source from credit_snapshots where token=? order by rowid desc limit 1',(stamp(),)).fetchone()
        if not row:row=db.execute("select balance,checked,expiry,'上次核对' from ultra_credit where id=1 and token=?",(stamp(),)).fetchone()
    if not row:return {}
    balance,checked,end,source=row
    return dict(remaining=balance,checked=checked,expiry=end,source=source,expired=time.time()>=end)
class Blob(C.Structure):
    _fields_=[('size',C.c_uint32),('addr',C.c_void_p)]
def protect(raw,encrypt):
    b=C.create_string_buffer(raw)
    src=Blob(len(raw),C.addressof(b))
    dst=Blob()
    dll=C.windll.crypt32
    func=dll.CryptProtectData if encrypt else dll.CryptUnprotectData
    if not func(C.byref(src),None,None,None,None,1,C.byref(dst)):raise RuntimeError('无法访问 Windows 加密存储')
    try:return C.string_at(dst.addr,dst.size)
    finally:C.windll.kernel32.LocalFree(C.c_void_p(dst.addr))
def normalize(value):
    value=value.strip()
    value=re.sub(r'^(?:export\s+)?(?:\$env:)?ANTHROPIC_API_KEY\s*=\s*','',value,flags=re.I)
    value=value.strip().strip('"\'').strip()
    if not value:raise ValueError('请先粘贴 Claude Console 密钥。')
    if any(s in value for s in ['…','...','*','•']):raise ValueError('这是打码或截断的密钥。请从创建密钥时的窗口复制完整值。')
    if value.startswith(('sk-ant-oat','sk-ant-admin')):raise ValueError('这里需要普通 API Key，不能使用登录令牌或管理密钥。')
    if value.startswith(('sk-proj-','sk-svcacct-','ghp_','github_pat_','https://','http://')):raise ValueError('请确认复制的是 Claude Console 生成的完整 API Key。')
    if not re.fullmatch(r'[!-~]{24,2048}',value):raise ValueError('密钥过短或包含空格、非英文符号，请检查粘贴内容。')
    return value

def save(key):
    if key is None:
        path.unlink(missing_ok=True)
    else:
        key=normalize(key)
        temp=path.with_suffix('.tmp')
        try:
            temp.write_bytes(protect(key.encode(),True))
            if protect(temp.read_bytes(),False)!=key.encode():raise RuntimeError('加密校验未通过')
            os.replace(temp,path)
        finally:temp.unlink(missing_ok=True)
    return path.exists()
def key():
    return protect(path.read_bytes(),False).decode() if path.exists() else None

def probe(candidate=None):
    import http.client,json,ssl
    secret=candidate or key()
    if not secret:return {'error':'请先保存 API Key。'}
    conn=http.client.HTTPSConnection('api.anthropic.com',timeout=15)
    try:
        body=json.dumps(dict(model='claude-opus-5-5',max_tokens=16,messages=[dict(role='user',content='Reply only OK')]))
        headers={'x-api-key':secret,'anthropic-version':'2023-06-01','Content-Type':'application/json'}
        if candidate:conn.request('GET','/v1/models?limit=1',headers=headers)
        else:conn.request('POST','/v1/messages',body,headers)
        res=conn.getresponse()
        data=json.loads(res.read(65536))
        if candidate and res.status==200 and isinstance(data.get('data'),list):return {'ok':True}
        if res.status==200 and data.get('type')=='message':
            try:debit(None)
            except Exception:pass
            return {'ok':True,'model':data.get('model'),'output':any(t.get('text','').strip() for t in data.get('content',[]))}
        msg=str(data.get('error',{}).get('message','')).lower()
        reason={401:'密钥无效或已撤销',403:'无访问权限',404:'此账号无法使用 Opus 5.5',429:'请求受限，请稍后再试',529:'服务繁忙'}.get(res.status,'请求失败')
        if 'credit balance' in msg:reason='API 余额不足'
        return {'error':f'{reason}（HTTP {res.status}）'}
    except ssl.SSLError:return {'error':'证书验证失败，请检查网络。'}
    except (OSError,ValueError,http.client.HTTPException):return {'error':'无法连接 Claude API，请检查网络后重试。'}
    finally:conn.close()
