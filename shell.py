"""Slim window chrome: drop the system caption, keep native borders, snapping and shadow."""
import ctypes as C
from ctypes import wintypes as W
user=C.WinDLL('user32',use_last_error=True);com=C.WinDLL('comctl32')
PROC=C.WINFUNCTYPE(C.c_ssize_t,W.HWND,W.UINT,C.c_size_t,C.c_ssize_t,C.c_size_t,C.c_size_t)
com.SetWindowSubclass.argtypes=[W.HWND,PROC,C.c_size_t,C.c_size_t]
com.DefSubclassProc.argtypes=[W.HWND,W.UINT,C.c_size_t,C.c_ssize_t];com.DefSubclassProc.restype=C.c_ssize_t
user.PostMessageW.argtypes=[W.HWND,W.UINT,C.c_size_t,C.c_ssize_t]
user.IsZoomed.argtypes=[W.HWND]
user.SetWindowPos.argtypes=[W.HWND,W.HWND,C.c_int,C.c_int,C.c_int,C.c_int,W.UINT]
active=False
def patch():
    """Let the page mark its own drag regions. Must run before the window is created."""
    from webview.platforms import edgechromium as edge
    original=edge.EdgeChrome.load_html
    def load(self,content,base):
        try:self.webview.CoreWebView2.Settings.IsNonClientRegionSupportEnabled=True
        except Exception:pass
        try:menus(self.webview.CoreWebView2)
        except Exception:pass
        return original(self,content,base)
    edge.EdgeChrome.load_html=load
ALLOWED={'undo','redo','cut','copy','paste','pasteAndMatchStyle','selectAll','copyImage','saveImageAs'}
shown=[]
def menus(core):
    """Native right-click menu, limited to editing commands. Reload or navigation would discard the page."""
    def requested(sender,args):
        items=args.MenuItems
        for i in range(items.Count-1,-1,-1):
            if items[i].Name not in ALLOWED:items.RemoveAt(i)
        shown[:]=[items[i].Name for i in range(items.Count)]
        if not items.Count:args.Handled=True
    core.ContextMenuRequested+=requested
    core.Settings.AreDefaultContextMenusEnabled=True
    try:
        from Microsoft.Web.WebView2.Core import CoreWebView2PreferredColorScheme as Scheme
        core.Profile.PreferredColorScheme=Scheme.Dark
    except Exception:pass
def frame(hwnd):
    try:
        dpi=user.GetDpiForWindow(hwnd)
        return user.GetSystemMetricsForDpi(33,dpi)+user.GetSystemMetricsForDpi(92,dpi)
    except AttributeError:return 8
user.CreateWindowExW.argtypes=[W.DWORD,W.LPCWSTR,W.LPCWSTR,W.DWORD]+[C.c_int]*4+[W.HWND,W.HMENU,W.HINSTANCE,W.LPVOID];user.CreateWindowExW.restype=W.HWND
user.GetClientRect.argtypes=user.GetWindowRect.argtypes=[W.HWND,C.POINTER(W.RECT)]
user.SetLayeredWindowAttributes.argtypes=[W.HWND,W.DWORD,C.c_ubyte,W.DWORD]
edge_strip=None
def place(hwnd):
    if not edge_strip:return
    r=W.RECT();user.GetClientRect(hwnd,C.byref(r));zoomed=user.IsZoomed(hwnd)
    try:high=max(4,5*user.GetDpiForWindow(hwnd)//96)
    except AttributeError:high=5
    user.SetWindowPos(edge_strip,None,0,0,r.right,high,0x10|(0x80 if zoomed else 0x40))
def strip(hwnd,msg,wp,lp,ident,parent):
    """Invisible strip over the page. It only reports and forwards the top resize edge."""
    if msg==0x84:
        r=W.RECT();user.GetWindowRect(hwnd,C.byref(r));x=C.c_short(lp&0xffff).value
        return 13 if x<r.left+12 else 14 if x>=r.right-12 else 12
    if msg in (0xA1,0xA3):
        user.ReleaseCapture();user.PostMessageW(parent,msg,wp,lp)
        return 0
    return com.DefSubclassProc(hwnd,msg,wp,lp)
keep_strip=PROC(strip)
def add_strip(hwnd):
    global edge_strip
    # A layered child at minimum opacity stays above the browser surface and still receives the mouse.
    h=user.CreateWindowExW(0x80000,'Static','',0x50000000|0x4000000,0,0,10,5,hwnd,None,None,None)
    if not h:return
    user.SetLayeredWindowAttributes(h,0,1,2)
    if com.SetWindowSubclass(h,keep_strip,2,hwnd):edge_strip=h;place(hwnd)
def proc(hwnd,msg,wp,lp,ident,ref):
    if msg==5:
        result=com.DefSubclassProc(hwnd,msg,wp,lp);place(hwnd)
        return result
    if msg==0x83 and wp:
        rect=C.cast(lp,C.POINTER(W.RECT));top=rect[0].top
        com.DefSubclassProc(hwnd,msg,wp,lp)
        rect[0].top=top+(frame(hwnd) if user.IsZoomed(hwnd) else 0)
        return 0
    return com.DefSubclassProc(hwnd,msg,wp,lp)
keep=PROC(proc)
def slim(window):
    """Runs on the UI thread. Any failure leaves the ordinary title bar in place."""
    global active
    from System import Action
    form=window.native
    def apply():
        global active
        if not form.webview.CoreWebView2.Settings.IsNonClientRegionSupportEnabled:return
        hwnd=form.Handle.ToInt32();size=form.Size
        if com.SetWindowSubclass(hwnd,keep,1,0):
            active=True
            user.SetWindowPos(hwnd,None,0,0,size.Width,size.Height,0x36)
            add_strip(hwnd)
    form.Invoke(Action(apply))
    return active
def command(window,name):
    hwnd=window.native.Handle.ToInt32()
    code={'min':0xF020,'max':0xF120 if user.IsZoomed(hwnd) else 0xF030,'close':0xF060}.get(name)
    if code:user.PostMessageW(hwnd,0x112,code,0)
