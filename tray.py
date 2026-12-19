import sys,os,ctypes as c,subprocess,time
from pathlib import Path
from resident import k,signaled
k.CreateEventW.restype=c.c_void_p
k.CreateEventW.argtypes=[c.c_void_p,c.c_int,c.c_int,c.c_wchar_p]
k.ResetEvent.argtypes=[c.c_void_p]
def run():
    k.SetDllDirectoryW(None)
    def make(s):return k.CreateEventW(None,0,0,'Local\\CastorDesktopV2'+s)
    op=make('Open')
    if k.GetLastError()==183:
        if '--background' not in sys.argv:k.SetEvent(op)
        return
    show,quit,veto,stop=map(make,['Show','Quit','Stay','Stop'])
    import clr
    clr.AddReference('System.Windows.Forms')
    clr.AddReference('System.Drawing')
    from System.Windows.Forms import NotifyIcon,ContextMenuStrip,Application,Timer,MouseButtons,ToolTipIcon,MessageBox
    from System.Drawing import Icon
    Application.EnableVisualStyles()
    icon=NotifyIcon();icon.Icon=Icon(str(Path(__file__).with_name('relay.ico')))
    menu=ContextMenuStrip()
    child=None;ui=want=leaving=False;failures=0;born=0
    def start(window):
        nonlocal child,ui,want,born
        for h in [show,quit,veto,stop]:k.ResetEvent(h)
        ui=window;want=False;born=time.monotonic()
        icon.Text='双子星 · 点击打开' if ui else '双子星 · 后台同步'
        child=subprocess.Popen([sys.executable,'--window' if ui else '--sync',str(os.getpid())],cwd=Path(sys.executable).parent,creationflags=subprocess.CREATE_NO_WINDOW)
    def launch(*args):
        nonlocal want,leaving
        leaving=False
        if ui and child.poll() is None:k.SetEvent(show)
        else:
            want=True;k.SetEvent(stop);icon.Text='双子星 · 正在打开'
    def leave(*args):
        nonlocal leaving,want
        leaving=True;want=False;k.SetEvent(quit if ui else stop)
    def tick(*args):
        nonlocal leaving,failures
        if signaled(op):launch()
        if signaled(veto):
            leaving=False;icon.ShowBalloonTip(4000,'双子星','还有草稿或任务，请处理后再退出。',ToolTipIcon.Info)
        if child.poll() is None:return
        if leaving:Application.ExitThread();return
        failures=failures+1 if child.returncode and time.monotonic()-born<4 else 0
        if failures>=3:
            timer.Stop();MessageBox.Show('双子星启动失败，请检查安装。');Application.ExitThread();return
        start(want)
    menu.Items.Add('打开双子星').Click+=launch
    menu.Items.Add('完全退出').Click+=leave
    icon.ContextMenuStrip=menu
    icon.MouseClick+=lambda s,e:launch() if e.Button==MouseButtons.Left else None
    icon.Visible=True
    timer=Timer();timer.Interval=250;timer.Tick+=tick
    try:
        start('--background' not in sys.argv)
        timer.Start();Application.Run()
    finally:
        timer.Stop();icon.Visible=False;icon.Dispose()
