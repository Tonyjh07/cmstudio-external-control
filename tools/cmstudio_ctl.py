#!/usr/bin/env python3
"""CMStudio external controller (no API, uses Win32 WM_COMMAND).

Verifiable facts:
  * CMStudio.exe has no scripting/COM/network API. Serial API exists only for
    the physical Dais experiment box.
  * Menu commands are dispatched as WM_COMMAND to the main window
    (class "Dais-CMStudio"). Command IDs were recovered by static DFM parsing
    plus runtime GetMenuItemID; see 08-CMStudio外部控制方案.md.
  * Register values are exposed as child-window captions (TPanel texts).
  * Assembler/runtime messages are written into the "信息" TListBox and can be
    read across processes with LB_GETTEXT (Windows marshals the local buffer).
  * Pop-up error boxes are enumerated as top-level windows of the same PID;
    their text is read with WM_GETTEXT. Shell file-dialog errors have no
    readable text, so a PrintWindow screenshot is provided as a fallback.

Usage:
  python cmstudio_ctl.py status
  python cmstudio_ctl.py open --file "E:/.../abc.ASM"   # 后台打开，无需前台
  python cmstudio_ctl.py load-is --is-path "E:/.../kc16.IS"
  python cmstudio_ctl.py load
  python cmstudio_ctl.py reset
  python cmstudio_ctl.py ustep [count]
  python cmstudio_ctl.py tick [count]
  python cmstudio_ctl.py pstep [count]
  python cmstudio_ctl.py mstep [count]
  python cmstudio_ctl.py run
  python cmstudio_ctl.py pause
  python cmstudio_ctl.py trace --steps 40 --cmd ustep --out trace.csv
  python cmstudio_ctl.py messages          # 信息面板全部输出 + 错误行
  python cmstudio_ctl.py feedback          # 信息面板 + 弹窗，统一反馈
  python cmstudio_ctl.py dismiss           # 只关闭报错弹窗（不动主窗口）
  python cmstudio_ctl.py shot --target main --out shot.png
  python cmstudio_ctl.py shot --target error --out err.png
  python cmstudio_ctl.py mode                      # 读工作方式/通信方式
  python cmstudio_ctl.py setmode --set "方式字=微程序控制"
  python cmstudio_ctl.py offline                   # 软件脱机模拟
  python cmstudio_ctl.py ensure-mode               # 微控+在线+脱机
  python cmstudio_ctl.py serve --port 8765
"""
import argparse, ctypes, csv, json, os, re, struct, sys, time, zlib
from ctypes import wintypes

u = ctypes.windll.user32
gdi = ctypes.windll.gdi32
try:  # keep window rectangles in physical pixels for screenshots
    u.SetProcessDPIAware()
except Exception:
    pass

# ---- Command IDs (verified 2026-11-30 against running CMStudio) ----
CMD = {
    'open':       0x0003,  # 文件→打开 / FOpenClick（会弹出模态对话框）
    'load':       0x001E,  # 汇编并装载 / AAsmDebugClick
    'load_is':    0x0008,  # 调入指令系统/微程序 / FLoadIMPClick
    'reset':      0x0032,  # 复位 / RResetClick
    'run':        0x0023,  # 全速运行 / RRunClick
    'pause':      0x0031,  # 暂停 / RPauseClick
    'tick':       0x0027,  # 单拍运行微指令 / RSTimeClick
    'ustep':      0x0028,  # 单步运行微指令 / RUStepClick
    'pstep':      0x0029,  # 单步运行机器指令 / RPStepClick
    'mstep':      0x002A,  # 宏单步运行机器指令 / RMStepClick
    'astime':     0x002C,  # 自动单拍
    'austep':     0x002D,  # 自动微单步
    'apstep':     0x002E,  # 自动机器单步
    'amstep':     0x002F,  # 自动宏单步
    'interrupt':  0x0034,  # 中断输入
    'config':     0x0036,  # 设置工作方式（会弹窗，仅用于探测）
    'comm':       0x0037,  # 搜索通信端口（会弹窗）
    'reconnect':  0x003C,  # 重新联机
}
WATCH = ['uPC', 'PC', 'IR', 'uM', 'AX', 'BX', 'CX', 'DX', 'SP',
         'AR', 'ROM', 'DBUS', 'FUN', 'IO', 'IMA', 'XIO']

WM_SETTEXT = 0x000C
WM_GETTEXT = 0x000D
WM_GETTEXTLENGTH = 0x000E
WM_CLOSE = 0x0010
WM_COMMAND = 0x0111
LB_GETTEXT = 0x0189
LB_GETTEXTLEN = 0x018A
LB_GETCOUNT = 0x018B
ERROR_KEYWORDS = ('错误', '失败', '异常', '警告', 'error', 'fail',
                  'warning', 'exception', 'undefined', 'invalid')
# Never send WM_CLOSE to these: closing TApplication terminates CMStudio.
PROTECTED_CLASSES = {'Dais-CMStudio', 'TApplication', 'THintWindow'}

# ---- Win32 helpers ----
def find_window(classname=None, pid=None, visible=True):
    out = []
    CB = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(h, _):
        if visible and not u.IsWindowVisible(h): return True
        p = wintypes.DWORD(); u.GetWindowThreadProcessId(h, ctypes.byref(p))
        if pid is not None and p.value != pid: return True
        c = ctypes.create_string_buffer(256)
        u.GetClassNameA(h, c, 256)
        cn = c.value.decode('latin1')
        if classname and cn != classname: return True
        out.append((h, cn, window_text(h)))
        return True
    u.EnumWindows(CB(cb), 0)
    return out

def window_text(h):
    n = u.GetWindowTextLengthA(h)
    b = ctypes.create_string_buffer(n+1)
    u.GetWindowTextA(h, b, n+1)
    return b.value.decode('gbk', errors='replace')

def control_text(h):
    """WM_GETTEXT works across processes (user32 marshals the local buffer)."""
    try:
        n = u.SendMessageW(h, WM_GETTEXTLENGTH, 0, 0)
        if n <= 0 or n > 65535: return ''
        b = ctypes.create_unicode_buffer(n + 1)
        got = u.SendMessageW(h, WM_GETTEXT, n + 1, b)
        return b.value if got else ''
    except Exception:
        return ''

def class_of(h):
    b = ctypes.create_string_buffer(256)
    u.GetClassNameA(h, b, 256)
    return b.value.decode('latin1', 'replace')

def find_main(restore=True):
    wins = find_window('Dais-CMStudio')
    if wins:
        return wins[0][0]
    if restore:
        # 主窗体可能被隐藏（关闭最后一个对话框后偶发）；显示出来再返回。
        for h, cls, txt in find_window('Dais-CMStudio', visible=False):
            u.ShowWindow(h, 5)   # SW_SHOW
            time.sleep(0.2)
            if u.IsWindowVisible(h):
                return h
    raise RuntimeError('CMStudio main window not found; start CMStudio first')

def status(hwnd=None):
    hwnd = hwnd or find_main()
    out = {}
    CB = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(x, _):
        t = window_text(x)
        if '=' in t and len(t) < 48:
            k, v = t.split('=', 1)
            k = k.strip()
            if k and len(k) <= 12 and not k[0].isdigit():
                out[k] = v.strip()
        return True
    u.EnumChildWindows(hwnd, CB(cb), 0)
    return {k: out.get(k) for k in WATCH if k in out}

def send(cmd, hwnd=None, timeout_ms=3000):
    hwnd = hwnd or find_main()
    if isinstance(cmd, str):
        if cmd not in CMD: raise KeyError(f'unknown command {cmd}; know: {list(CMD)}')
        cmd = CMD[cmd]
    r = wintypes.DWORD()
    ok = u.SendMessageTimeoutW(hwnd, WM_COMMAND, cmd & 0xffff, 0, 0x0002,
                               timeout_ms, ctypes.byref(r))
    if not ok:
        # A modal error box is the usual cause; surface what it says.
        fb = feedback(hwnd)
        bits = fb['errors'] + [d['detail'] for d in fb['error_dialogs']]
        extra = f"; feedback: {' | '.join(bits)}" if bits else ''
        raise RuntimeError(f'WM_COMMAND 0x{cmd:04X} timed out{extra}')
    return r.value

# ---- 工作方式 / 通信方式（脱机模拟 vs 微控）----
# 「设置工作方式」是 Delphi 窗体 TdlgConfigBox（不是标准 #32770），
# 单选钮类是 TGroupButton，**不响应 BM_CLICK**，必须发鼠标按下/抬起消息。
CONFIG_FORM = 'TdlgConfigBox'
COMM_FORM = 'TdlgCommBox'

def _form(classname, hwnd=None, timeout=6.0):
    """等待指定类名的可见顶层窗体（对话框）。"""
    hwnd = hwnd or find_main()
    pid = _pid_of(hwnd)
    deadline = time.time() + timeout
    while time.time() < deadline:
        for h, cls, txt in find_window(pid=pid):
            if cls == classname:
                return h
        time.sleep(0.1)
    return 0

def _children(parent):
    out = []
    CB = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(x, _):
        out.append((x, class_of(x), control_text(x)))
        return True
    u.EnumChildWindows(parent, CB(cb), 0)
    return out

def click_control(h, settle=0.15):
    """点击 Delphi 自绘按钮/单选钮：BM_CLICK 无效，改发鼠标消息。"""
    r = wintypes.RECT()
    u.GetClientRect(h, ctypes.byref(r))
    x, y = (r.right - r.left) // 2, (r.bottom - r.top) // 2
    lp = ((y & 0xFFFF) << 16) | (x & 0xFFFF)
    u.SendMessageW(h, 0x0201, 1, lp)      # WM_LBUTTONDOWN
    time.sleep(0.05)
    u.SendMessageW(h, 0x0202, 0, lp)      # WM_LBUTTONUP
    time.sleep(settle)

def _checked(h):
    return bool(u.SendMessageW(h, 0x00F2, 0, 0))  # BM_GETCHECK

def _close_form(h, timeout=6.0):
    """Delphi 对话框关闭只是隐藏，句柄仍有效——必须按可见性判断。"""
    if not h or not u.IsWindowVisible(h): return True
    u.PostMessageW(h, WM_CLOSE, 0, 0)
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not u.IsWindowVisible(h): return True
        time.sleep(0.1)
    return not u.IsWindowVisible(h)

def _open_form(cmd, classname, hwnd=None, timeout=8.0):
    """模态窗体必须用 PostMessage 打开，否则 SendMessageTimeout 会超时。"""
    hwnd = hwnd or find_main()
    old = _form(classname, hwnd, 0.3)
    if old: _close_form(old)
    u.PostMessageW(hwnd, WM_COMMAND, CMD[cmd], 0)
    h = _form(classname, hwnd, timeout)
    if not h:
        raise RuntimeError(f'{classname} did not appear')
    return h

def read_config(hwnd=None):
    """读取「设置工作方式」当前选择：{分组名: {选项: 是否选中}}。"""
    h = _open_form('config', CONFIG_FORM, hwnd)
    try:
        items = _children(h)
        groups = {}
        cur = None
        for x, cls, txt in items:
            if cls == 'TRadioGroup':
                cur = txt
                groups[cur] = {}
            elif cls == 'TGroupButton' and cur:
                groups[cur][txt] = _checked(x)
        return groups
    finally:
        _close_form(h)

def set_config(options, apply=True, hwnd=None):
    """按 {分组名: 选项文本} 切换「设置工作方式」；apply=False 只预览不保存。

    返回 {'applied':..., 'changed':{分组:(旧,新)}, 'groups':...}
    """
    h = _open_form('config', CONFIG_FORM, hwnd)
    try:
        items = _children(h)
        groups, cur = {}, None
        for x, cls, txt in items:
            if cls == 'TRadioGroup':
                cur = txt
                groups.setdefault(cur, {})
            elif cls == 'TGroupButton' and cur:
                groups[cur][txt] = (x, _checked(x))
        changed = {}
        for group, want in options.items():
            if group not in groups:
                raise KeyError(f'no group {group!r}; have {list(groups)}')
            if want not in groups[group]:
                raise KeyError(f'no option {want!r} in {group!r}; '
                               f'have {list(groups[group])}')
            old = next((k for k, (_, ck) in groups[group].items() if ck), None)
            click_control(groups[group][want][0])
            if not _checked(groups[group][want][0]):
                raise RuntimeError(f'click on {want!r} did not take effect')
            if old != want:
                changed[group] = [old, want]
        if apply:
            ok_btn = next((x for x, cls, txt in _children(h)
                           if txt.startswith('确定')), 0)
            if not ok_btn:
                raise RuntimeError('确定 button not found')
            click_control(ok_btn, settle=0.4)
            deadline = time.time() + 10
            while time.time() < deadline and u.IsWindowVisible(h):
                time.sleep(0.1)
            if u.IsWindowVisible(h):
                _close_form(h)
                raise RuntimeError('设置工作方式 did not close after 确定')
        else:
            _close_form(h)
        return {'applied': apply, 'changed': changed,
                'groups': {g: {k: v[1] for k, v in d.items()}
                           for g, d in groups.items()}}
    finally:
        if h and u.IsWindowVisible(h):
            _close_form(h)

def read_comm(hwnd=None):
    """读取「搜索通信端口」：当前模拟/联机状态与复位方式。"""
    h = _open_form('comm', COMM_FORM, hwnd)
    try:
        out = {'options': {}, 'status': ''}
        cur = None
        for x, cls, txt in _children(h):
            if cls == 'TRadioGroup':
                cur = txt
                out['options'].setdefault(cur, {})
            elif cls == 'TGroupButton' and cur:
                out['options'][cur][txt] = _checked(x)
            elif cls == 'TPanel' and txt:
                out['status'] = txt
        return out
    finally:
        _close_form(h)

def set_offline(hwnd=None):
    """切换为「软件脱机模拟」（无硬件也能跑）。"""
    h = _open_form('comm', COMM_FORM, hwnd)
    try:
        radio = next((x for x, cls, txt in _children(h)
                      if '软件脱机模拟' in txt), 0)
        if not radio:
            raise RuntimeError('软件脱机模拟 radio not found')
        if not _checked(radio):
            click_control(radio)
        ok_btn = next((x for x, cls, txt in _children(h)
                       if txt.startswith('确定')), 0)
        if not ok_btn:
            raise RuntimeError('确定 button not found')
        click_control(ok_btn, settle=0.4)
        deadline = time.time() + 10
        while time.time() < deadline and u.IsWindowVisible(h):
            time.sleep(0.1)
        return {'ok': not u.IsWindowVisible(h), 'mode': '软件脱机模拟'}
    finally:
        if h and u.IsWindowVisible(h):
            _close_form(h)

# ---- 寄存器面板 / I/O 输入开关写值 ----
# 主窗口里的 "XX=XXXX" TPanel 都可点击，弹出 TdlgInputBox：
#   IO=      -> 标题 "I/O准双向口"（唯一可写的输入口，供 IN R0,IOL 读取）
#   AX/PC/AR -> 标题 "AX运算累加器" / "PC程序计数器" / "AR地址寄存器" ...
#   TEdit = 当前值（16 进制文本）；TRadioGroup 数制选择；TButton 确定(&O)/取消(&C)
# 用 PostMessage 发鼠标消息点开/确认，避免 SendMessage 被模态框阻塞。
REG_PANEL_CLASS = 'TPanel'
INPUT_DIALOG_CLASS = 'TdlgInputBox'

def _find_reg_panel(hwnd, name):
    """找到 caption 形如 NAME=XXXX 的面板句柄（name 大小写不敏感）。"""
    prefix = name.upper() + '='
    found = []
    CB = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(x, _):
        t = control_text(x)
        if t.upper().startswith(prefix) and class_of(x) == REG_PANEL_CLASS:
            found.append(x)
        return True
    u.EnumChildWindows(hwnd, CB(cb), 0)
    return found[0] if found else 0

# 保留旧名，兼容既有调用
_find_io_panel = lambda hwnd: _find_reg_panel(hwnd, 'IO')
IO_DIALOG_CLASS = INPUT_DIALOG_CLASS

def _post_click(h, settle=0.12):
    """对 Delphi 自绘按钮发鼠标按下/抬起（异步，避免模态框阻塞 SendMessage）。"""
    r = wintypes.RECT()
    u.GetClientRect(h, ctypes.byref(r))
    x, y = (r.right - r.left) // 2, (r.bottom - r.top) // 2
    lp = ((y & 0xFFFF) << 16) | (x & 0xFFFF)
    u.PostMessageW(h, 0x0201, 1, lp)   # WM_LBUTTONDOWN
    time.sleep(0.06)
    u.PostMessageW(h, 0x0202, 0, lp)   # WM_LBUTTONUP
    time.sleep(settle)

def setreg(name, value, hwnd=None, base=16, timeout=8.0):
    """点击任意寄存器面板并写入值（经 TdlgInputBox 弹框）。

    name: 面板名，如 IO / AX / BX / CX / DX / SP / PC / AR / IR / uPC / ...
    value: 整数或字符串；按 base 解释（默认 16 进制，也接受 93h / 0x93）。
    注意：CPU 运行时寄存器会被指令覆盖；写寄存器请先 pause/reset。
    返回 {'ok': bool, 'name', 'value', 'readback', 'match', 'title'}。
    """
    hwnd = hwnd or find_main()
    if isinstance(value, str):
        s = value.strip().lower()
        if s.endswith('h'):
            n = int(s[:-1], 16)
        elif s.startswith('0x'):
            n = int(s, 16)
        else:
            n = int(s, base)
    else:
        n = int(value)
    if not (0 <= n <= 0xFFFF):
        raise ValueError(f'{name} value out of 16-bit range: {n}')
    text = '%04X' % n

    pid = _pid_of(hwnd)
    for h, cls, txt in find_window(pid=pid):
        if cls == INPUT_DIALOG_CLASS and u.IsWindowVisible(h):
            _close_form(h)

    panel = _find_reg_panel(hwnd, name)
    if not panel:
        raise RuntimeError('%s=XXXX panel not found' % name)
    _post_click(panel, settle=0.25)

    dlg = 0
    deadline = time.time() + timeout
    while time.time() < deadline:
        for h, cls, txt in find_window(pid=pid):
            if cls == INPUT_DIALOG_CLASS and u.IsWindowVisible(h):
                dlg = h
                break
        if dlg:
            break
        time.sleep(0.1)
    if not dlg:
        raise RuntimeError('%s dialog (TdlgInputBox) did not appear' % name)

    import ctypes as _ct
    dlg_title_buf = _ct.create_unicode_buffer(256)
    u.GetWindowTextW(dlg, dlg_title_buf, 255)
    title = dlg_title_buf.value
    try:
        kids = _children(dlg)
        edit = next((x for x, cls, txt in kids if cls == 'TEdit'), 0)
        okbtn = next((x for x, cls, txt in kids
                      if cls == 'TButton' and txt.startswith('确定')), 0)
        if not edit or not okbtn:
            raise RuntimeError('%s dialog controls not found' % name)
        u.SendMessageW(edit, WM_SETTEXT, 0, text)
        _post_click(okbtn, settle=0.2)
        deadline = time.time() + timeout
        while time.time() < deadline and u.IsWindowVisible(dlg):
            time.sleep(0.08)
    finally:
        if u.IsWindow(dlg) and u.IsWindowVisible(dlg):
            _close_form(dlg)
    time.sleep(0.12)
    readback = status(hwnd).get(name.upper())
    return {'ok': True, 'name': name, 'value': text, 'readback': readback,
            'match': (readback or '').upper() == text, 'title': title}

def setio(value, hwnd=None, base=16, timeout=8.0):
    """运行时把值写入 I/O 输入开关（IOL），供 IN R0,IOL 指令读取。"""
    return setreg('IO', value, hwnd=hwnd, base=base, timeout=timeout)

def ensure_mode(micro=True, hwnd=None, verbose=False):
    """确保处于课程设计所需模式：微程序控制(微控) + 在线 + 软件脱机模拟。

    只在不匹配时才点选，返回实际改动；已符合时 changed 为空。
    """
    want = {}
    if micro:
        want['方式字'] = '微程序控制'
        want['连接方式'] = '在线'
    out = {'config': None, 'comm': None, 'changed': {}}
    cur = read_config(hwnd)
    if any(next((k for k, v in cur.get(g, {}).items() if v), None) != v
           for g, v in want.items()):
        res = set_config(want, apply=True, hwnd=hwnd)
        out['config'] = 'changed'
        out['changed'].update(res['changed'])
        time.sleep(0.5)
    else:
        out['config'] = 'already'
    comm = read_comm(hwnd)
    if '脱机' not in comm.get('status', ''):
        out['comm'] = 'changed'
        out['changed']['通信端口'] = ['?', '软件脱机模拟']
        set_offline(hwnd)
    else:
        out['comm'] = 'already'
    return out

# ---- Feedback: 信息面板 + 弹窗 ----
def find_info_list(hwnd=None):
    hwnd = hwnd or find_main()
    found = []
    CB = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(x, _):
        if class_of(x) == 'TListBox': found.append(x)
        return True
    u.EnumChildWindows(hwnd, CB(cb), 0)
    return found[0] if found else 0

def messages(hwnd=None):
    """All lines of CMStudio's 信息 panel (assembler/runtime feedback)."""
    h = find_info_list(hwnd or find_main())
    if not h: return []
    n = u.SendMessageW(h, LB_GETCOUNT, 0, 0)
    if n <= 0 or n > 10000: return []
    out = []
    for i in range(n):
        length = u.SendMessageW(h, LB_GETTEXTLEN, i, 0)
        if length < 0 or length > 8192: continue
        b = ctypes.create_unicode_buffer(length + 2)
        got = u.SendMessageW(h, LB_GETTEXT, i, b)
        if got >= 0: out.append(b.value)
    return out

def is_error_line(s):
    low = str(s).lower()
    if not any(k in low for k in ERROR_KEYWORDS): return False
    # "语法错误: 0" is a success counter, not an error.
    m = re.search(r'(?:错误|errors?)\s*[:：]\s*(\d+)', low)
    if m and int(m.group(1)) == 0: return False
    return True

def error_lines(msgs):
    """Summary counter plus the 行号 detail lines that explain the error."""
    out = [m for m in msgs if is_error_line(m)]
    if any(re.search(r'(?:错误|errors?)\s*[:：]\s*[1-9]', str(m).lower())
           for m in out):
        for m in msgs:
            low = str(m).lower()
            if (re.match(r'\s*行号\s*\d+', str(m))
                    or any(k in low for k in ('未找到', '未定义',
                                              'unrecognized', 'misalligned'))):
                if m not in out: out.append(m)
    return out

def dialogs(pid=None, hwnd=None):
    """Visible top-level windows of the same process except the main window."""
    if hwnd is None:
        hwnd = find_main()
    if pid is None:
        pid = _pid_of(hwnd)
    out = []
    for h, cls, title in find_window(pid=pid):
        if h == hwnd or cls in PROTECTED_CLASSES:
            continue
        texts = []
        CB = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def cb(x, _):
            t = control_text(x)
            if t: texts.append(t)
            return True
        u.EnumChildWindows(h, CB(cb), 0)
        detail = ' | '.join(t for t in [title] + texts if t)
        out.append({'hwnd': hex(h), 'class': cls, 'title': title,
                    'texts': texts, 'detail': detail[:800]})
    return out

def looks_like_error(d):
    low = d.get('detail', '').lower()
    if any(k in low for k in ERROR_KEYWORDS): return True
    # Windows shell file-open error: title "打开", only an "确定" button.
    if (d.get('class') == '#32770' and len(d.get('texts', [])) <= 3
            and not any(t.startswith('文件名') for t in d.get('texts', []))):
        return True
    return False

def dismiss_dialogs(items=None, hwnd=None, errors_only=False):
    """Close pop-ups only; protected windows are never touched."""
    items = items if items is not None else dialogs(hwnd=hwnd)
    closed = []
    for d in items:
        h = int(d['hwnd'], 16)
        if errors_only and not looks_like_error(d): continue
        if not u.IsWindow(h) or class_of(h) in PROTECTED_CLASSES: continue
        u.PostMessageW(h, WM_CLOSE, 0, 0)
        closed.append(d['hwnd'])
    return closed

def feedback(hwnd=None, dismiss=False, shot_path=''):
    hwnd = hwnd or find_main()
    msgs = messages(hwnd)
    ds = dialogs(hwnd=hwnd)
    errs = error_lines(msgs)
    errds = [d for d in ds if looks_like_error(d)]
    out = {'messages': msgs, 'errors': errs, 'dialogs': ds,
           'error_dialogs': errds}
    if errds and shot_path:
        try:
            out['screenshot'] = capture_window(int(errds[0]['hwnd'], 16), shot_path)['file']
        except Exception as ex:
            out['screenshot_error'] = str(ex)
    if dismiss:
        out['dismissed'] = dismiss_dialogs(ds, errors_only=True)
    return out

# ---- Screenshot: PrintWindow -> PNG, no third-party dependency ----
class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [('biSize', wintypes.DWORD), ('biWidth', wintypes.LONG),
                ('biHeight', wintypes.LONG), ('biPlanes', wintypes.WORD),
                ('biBitCount', wintypes.WORD), ('biCompression', wintypes.DWORD),
                ('biSizeImage', wintypes.DWORD),
                ('biXPelsPerMeter', wintypes.LONG),
                ('biYPelsPerMeter', wintypes.LONG),
                ('biClrUsed', wintypes.DWORD), ('biClrImportant', wintypes.DWORD)]

def _png_chunk(tag, data):
    return (struct.pack('>I', len(data)) + tag + data
            + struct.pack('>I', zlib.crc32(tag + data) & 0xffffffff))

def _png_bytes(w, h, raw):
    return (b'\x89PNG\r\n\x1a\n'
            + _png_chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0))
            + _png_chunk(b'IDAT', zlib.compress(raw, 6))
            + _png_chunk(b'IEND', b''))

def render_scale(hwnd):
    """PrintWindow 对 DPI-unaware 窗口只按 96dpi 逻辑像素作画。

    CMStudio 是 DPI-unaware 程序：在 125% 缩放下，窗口的物理矩形是 1024x731，
    但它内部 GDI 表面只有 819x585（=1024/1.25），DWM 再把它拉伸显示。
    PrintWindow 抓到的永远是这层 819x585 的表面，若按物理矩形开缓冲区，
    右侧与底部就留下大片黑边（内容锚定在左上角）。
    这里返回该窗口需要缩放的比例（1.0 表示按物理像素渲染，无需折算）。
    """
    try:
        win_dpi = u.GetDpiForWindow(int(hwnd))
    except Exception:
        win_dpi = 96
    if win_dpi and win_dpi != 96:      # 窗口自身 DPI 感知，按物理像素渲染
        return 1.0
    dc = u.GetDC(0)
    try:
        sys_dpi = gdi.GetDeviceCaps(dc, 88) or 96   # LOGPIXELSX
    finally:
        u.ReleaseDC(0, dc)
    return max(1.0, sys_dpi / 96.0)

def _trim_padding(w, h, raw):
    """去掉右侧/底部纯黑补边（PrintWindow 内容不足缓冲区时的保险）。"""
    stride = w * 3 + 1

    def row_black(y):
        return raw[y * stride + 1:(y + 1) * stride].count(0) == w * 3

    def col_black(x):
        for y in range(0, h, 4):
            i = y * stride + 1 + x * 3
            if raw[i] or raw[i + 1] or raw[i + 2]:
                return False
        return True

    nh, nw = h, w
    while nh > 1 and row_black(nh - 1):
        nh -= 1
    while nw > 1 and col_black(nw - 1):
        nw -= 1
    if (nw, nh) == (w, h) or w - nw < 4 or h - nh < 4:
        return w, h, raw
    out = bytearray()
    for y in range(nh):
        out += raw[y * stride:(y * stride) + 1 + nw * 3]
    return nw, nh, bytes(out)

def _grab(hwnd, box, flags, size=None):
    l, t, r, b = box
    w, h = r - l, b - t
    if size:
        w, h = int(size[0]), int(size[1])
    screen = u.GetDC(0)
    mem = gdi.CreateCompatibleDC(screen)
    if not mem:
        u.ReleaseDC(0, screen)
        raise RuntimeError('CreateCompatibleDC failed')
    bi = BITMAPINFOHEADER()
    bi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bi.biWidth, bi.biHeight = w, -h  # top-down DIB
    bi.biPlanes, bi.biBitCount, bi.biCompression = 1, 32, 0
    bits = ctypes.c_void_p()
    hbm = gdi.CreateDIBSection(mem, ctypes.byref(bi), 0,
                               ctypes.byref(bits), None, 0)
    if not hbm:
        u.DeleteDC(mem); u.ReleaseDC(0, screen)
        raise RuntimeError('CreateDIBSection failed')
    old = gdi.SelectObject(mem, hbm)
    try:
        ok = u.PrintWindow(hwnd, mem, flags)
        if not ok:  # last resort: screen blit (needs the window unobstructed)
            gdi.BitBlt(mem, 0, 0, min(w, r - l), min(h, b - t), screen, l, t, 0x00CC0020)
        stride = ((w * 4 + 3) // 4) * 4
        rows = []
        for y in range(h):
            src = ctypes.string_at(bits.value + y * stride, w * 4)
            line = bytearray(w * 3)
            line[0::3] = src[2::4]  # BGRA -> RGB
            line[1::3] = src[1::4]
            line[2::3] = src[0::4]
            rows.append(b'\x00' + bytes(line))
        return b''.join(rows)
    finally:
        gdi.SelectObject(mem, old)
        gdi.DeleteObject(hbm)
        gdi.DeleteDC(mem)
        u.ReleaseDC(0, screen)

def capture_window(hwnd, out='', flags=2):
    """Capture a window even when covered by others; return file info."""
    hwnd = int(hwnd)
    if not u.IsWindow(hwnd):
        raise RuntimeError(f'invalid window handle 0x{hwnd:x}')
    rect = wintypes.RECT()
    u.GetWindowRect(hwnd, ctypes.byref(rect))
    box = (rect.left, rect.top, rect.right, rect.bottom)
    w, h = box[2] - box[0], box[3] - box[1]
    if w <= 0 or h <= 0:
        raise RuntimeError('window is minimized or has zero size')
    # DPI-unaware window: its GDI surface is smaller than the physical rect.
    scale = render_scale(hwnd)
    size = (max(1, int(round(w / scale))), max(1, int(round(h / scale))))
    raw = _grab(hwnd, box, flags, size)
    if not any(raw) and flags:  # PW_RENDERFULLCONTENT unsupported -> retry
        raw = _grab(hwnd, box, 0, size)
    size = (size[0], size[1], raw)
    nw, nh, raw = _trim_padding(*size)
    png = _png_bytes(nw, nh, raw)
    if out:
        out = os.path.abspath(str(out))
        parent = os.path.dirname(out)
        if parent: os.makedirs(parent, exist_ok=True)
        with open(out, 'wb') as f: f.write(png)
    return {'file': out, 'width': nw, 'height': nh, 'bytes': len(png),
            'window_size': f'{w}x{h}', 'scale': scale,
            'blank': not any(raw), 'png': png}

def shot(target='main', out='', hwnd=None, pid=None):
    hwnd = hwnd or find_main()
    pid = pid or _pid_of(hwnd)
    ds = dialogs(hwnd=hwnd, pid=pid)
    handles = []
    if target == 'main':
        handles = [hwnd]
    elif target == 'dialog':
        handles = [int(d['hwnd'], 16) for d in ds]
    elif target == 'error':
        handles = [int(d['hwnd'], 16) for d in ds if looks_like_error(d)] or [hwnd]
    elif target == 'all':
        handles = [hwnd] + [int(d['hwnd'], 16) for d in ds]
    else:
        try:
            handles = [int(target, 16)]
        except ValueError:
            raise ValueError(f'unknown shot target {target!r}')
    stamp = time.strftime('%Y%m%d-%H%M%S')
    results = []
    for i, h in enumerate(handles):
        if not u.IsWindow(h): continue
        path = out or f'cmstudio-{target}-{stamp}.png'
        if len(handles) > 1:
            root, ext = os.path.splitext(path)
            path = f'{root}-{i+1}{ext or ".png"}'
        info = capture_window(h, path)
        info['hwnd'] = hex(h)
        info['class'] = class_of(h)
        results.append(info)
    return results

def _pid_of(hwnd):
    p = wintypes.DWORD()
    u.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
    return p.value

def _find_child(parent, cls, text=None):
    return u.FindWindowExA(parent, 0, cls.encode('latin1'),
                           text.encode('gbk') if text else None)

def _select_file_via_dialog(cmd_name, path, hwnd=None, timeout=10.0,
                            shot_on_error='', label='Open'):
    """后台打开 CMStudio 的原生文件选择器并自动填入 path。

    同时服务于「文件→打开」(CMD['open']) 和
    「文件→调入指令系统/微程序」(CMD['load_is'])。两者实测都是
    标准 #32770 打开对话框，文件名控件为 ComboBoxEx32/ComboBox/Edit，
    确认按钮为「打开(&O)」。
    """
    hwnd = hwnd or find_main()
    pid = _pid_of(hwnd)
    # CMStudio 的文件对话框拒绝正斜杠（会报“文件名无效”）。
    path = os.path.abspath(str(path)).replace('/', '\\')
    if not os.path.isfile(path):
        raise FileNotFoundError(path)
    # 记录既有对话框，避免误抓到上一次遗留的窗口。
    before = {h for h, _, _ in find_window('#32770', pid)}
    # PostMessage，不用 SendMessageTimeout：模态对话框有自己的消息循环，
    # 同步发送会超时。
    u.PostMessageW(hwnd, WM_COMMAND, CMD[cmd_name], 0)
    dlg = 0
    deadline = time.time() + timeout
    while time.time() < deadline:
        for h, cls, txt in find_window('#32770', pid):
            if h not in before and '打开' in txt:
                dlg = h
                break
        if dlg:
            break
        time.sleep(0.1)
    if not dlg:
        raise RuntimeError(f'{label} dialog did not appear')

    combo_ex = _find_child(dlg, 'ComboBoxEx32')
    combo = _find_child(combo_ex, 'ComboBox') if combo_ex else 0
    edit = _find_child(combo, 'Edit') if combo else 0
    if not edit:
        raise RuntimeError(f'{label} dialog filename Edit not found')
    if not u.SendMessageW(edit, WM_SETTEXT, 0, ctypes.c_wchar_p(path)):
        raise RuntimeError(f'WM_SETTEXT to {label} filename Edit failed')

    btn = _find_child(dlg, 'Button', '打开(&O)')
    if not btn:
        # fallback: first Button whose text starts with 打开
        CB = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        found = []
        def cb(x, _):
            if window_text(x).startswith('打开'):
                found.append(x)
            return True
        u.EnumChildWindows(dlg, CB(cb), 0)
        btn = found[0] if found else 0
    if not btn:
        raise RuntimeError(f'{label} Open button not found')
    u.SendMessageW(dlg, WM_COMMAND, 1, btn)

    deadline = time.time() + timeout
    while time.time() < deadline:
        if not u.IsWindow(dlg):
            return path
        # Detect a nested message/error box (e.g. 文件名无效) and surface it.
        for h, cls, txt in find_window('#32770', pid):
            if h == dlg or h in before:
                continue
            d = next((x for x in dialogs(hwnd=hwnd)
                      if int(x['hwnd'], 16) == h), None)
            detail = d['detail'] if d else txt
            if shot_on_error:
                try:
                    capture_window(h, shot_on_error)
                except Exception as ex:
                    detail += f' [screenshot failed: {ex}]'
            u.PostMessageW(h, WM_CLOSE, 0, 0)   # close error box
            u.PostMessageW(dlg, WM_CLOSE, 0, 0) # cancel file dialog
            raise RuntimeError(f'{label} failed: {detail or txt}')
        time.sleep(0.1)
    raise RuntimeError(f'{label} dialog did not close after clicking Open')

def open_file(path, hwnd=None, timeout=10.0, shot_on_error=''):
    """Open an ASM file fully in the background (no keyboard, no foreground)."""
    return _select_file_via_dialog('open', path, hwnd, timeout,
                                   shot_on_error, label='Open')

def load_is(path, hwnd=None, timeout=10.0, shot_on_error=''):
    """后台执行「文件→调入指令系统/微程序」，指定 .IS 文件。

    注意：汇编器在「汇编并装载」时仍会处理源程序里的 #LOAD，可能覆盖这里
    装入的 IS。需要强制覆盖时请用 prepare_asm_with_is() 生成临时副本。
    """
    return _select_file_via_dialog('load_is', path, hwnd, timeout,
                                   shot_on_error, label='Load IS')

_LOAD_DIRECTIVE_RE = re.compile(rb'(?im)^[ \t]*#LOAD\b[^\r\n]*')

def prepare_asm_with_is(asm_path, is_path):
    """生成临时 ASM：放在 IS 同目录，并把 #LOAD 指向该 IS。

    CMStudio 的汇编器在 load 阶段才处理 #LOAD；实测即使之前用菜单调入过 IS，
    源程序里的 #LOAD 仍会在汇编时覆盖它。无 #LOAD 时汇编器又会在 ASM 所在
    目录找默认 IS。因此强制指定 IS 时，最稳妥的是把 ASM 临时复制到 IS 目录，
    并改写/补上 #LOAD 为该 IS 的文件名。其他内容（含注释和 #SET）保持不变。
    """
    asm_path = os.path.abspath(str(asm_path))
    is_path = os.path.abspath(str(is_path))
    if not os.path.isfile(asm_path):
        raise FileNotFoundError(asm_path)
    if not os.path.isfile(is_path):
        raise FileNotFoundError(is_path)
    with open(asm_path, 'rb') as f:
        data = f.read()
    nl = b'\r\n' if b'\r\n' in data else b'\n'
    directive = b'#LOAD "' + os.path.basename(is_path).encode('gbk') + b'"'
    if _LOAD_DIRECTIVE_RE.search(data):
        data = _LOAD_DIRECTIVE_RE.sub(directive, data)
    else:
        data = directive + nl + data
    import tempfile
    stem, ext = os.path.splitext(os.path.basename(asm_path))
    fd, out = tempfile.mkstemp(prefix=f'.{stem}.is_', suffix=ext,
                               dir=os.path.dirname(is_path))
    os.close(fd)
    with open(out, 'wb') as f:
        f.write(data)
    return out

def _discard_prepared_asm(path):
    if not path:
        return
    try:
        os.remove(path)
    except OSError:
        pass  # CMStudio 可能仍持有句柄；留着不影响已装载的程序

def run_with_inputs(values, asm_path='', max_steps=200, hwnd=None,
                    in_ir='2020', delay=0.03, is_path=''):
    """装载程序并在运行时把 values 依次经 I/O 开关送入每条 IN R0,IOL。

    时序（实测）：IN 在取指拍 uPC=0001 把 IR 置成 IN 操作码，下一拍 uPC=0640
    才采样 IOL。必须在「取指拍（IR==in_ir, uPC==0001）」写入，再 ustep 进入执行拍。
    values: 十六进制字符串/整数列表，按程序中 IN 指令出现顺序对应。
    is_path: 可选 .IS 路径；先经「调入指令系统/微程序」装入，并把 ASM 临时复制到
             IS 目录、改写 #LOAD 指向该 IS，避免汇编阶段被源程序原有 #LOAD 覆盖。
    返回 {'ok','inputs','result','final','trace'}。
    """
    hwnd = hwnd or find_main()
    prepared = ''
    try:
        if is_path:
            load_is(is_path, hwnd)
            time.sleep(0.4)
            if asm_path:
                prepared = prepare_asm_with_is(asm_path, is_path)
                asm_path = prepared
        if asm_path:
            open_file(asm_path, hwnd)
            time.sleep(0.4)
            send('load', hwnd)
            time.sleep(0.4)
            fb = feedback(hwnd)
            if fb['errors']:
                return {'ok': False, 'stage': 'assemble', 'errors': fb['errors']}
        send('reset', hwnd)
        time.sleep(0.2)

        inputs = [('%04X' % (v if isinstance(v, int) else int(str(v).lower().rstrip('h'), 16)))
                  for v in values]
        idx = 0
        trace = []
        prev = status(hwnd)
        for step in range(max_steps):
            s = prev
            trace.append(dict(s))
            # 取指拍且当前 IR 是 IN 操作码 → 在下一拍采样前写入第 idx 个值
            if (s.get('IR') or '').upper() == in_ir.upper() and s.get('uPC') == '0001' \
                    and idx < len(inputs):
                setio(inputs[idx], hwnd)
                trace.append({'event': 'setio', 'index': idx, 'value': inputs[idx]})
                idx += 1
            # 停机：取指拍且 JMP 自环（IR=A0A0 且 PC 不变）或达到指令末尾
            send('ustep', hwnd)
            if delay: time.sleep(delay)
            prev = status(hwnd)
            if step > 4 and prev.get('uPC') == '0001' and prev.get('IR') == in_ir \
                    and idx >= len(inputs) and step > 10:
                # 输入已全部送完且再次回到 IN 取指，视为程序循环/结束
                pass
        final = status(hwnd)
        io = final.get('IO') or ''
        return {'ok': True, 'inputs': inputs, 'injected': idx,
                'result': {'IO': io, 'IOH': io[:2] if len(io) == 4 else io},
                'final': final, 'trace': trace}
    finally:
        _discard_prepared_asm(prepared)

def do_steps(name, count, delay=0.0, hwnd=None, check_errors=False,
             feedback_out=None):
    hwnd = hwnd or find_main()
    rows = []
    for _ in range(count):
        send(name, hwnd)
        if delay: time.sleep(delay)
        rows.append(status(hwnd))
        if check_errors:
            fb = feedback(hwnd)
            if feedback_out is not None:
                feedback_out.clear(); feedback_out.update(fb)
            if fb['errors'] or fb['error_dialogs']:
                break
    return rows

def print_rows(rows):
    keys = list(rows[0]) if rows else []
    print(' | '.join(f'{k:>5}' for k in keys))
    for r in rows:
        print(' | '.join(f'{str(r.get(k,"")):>5}' for k in keys))

def dump_feedback(fb):
    print(json.dumps(fb, ensure_ascii=False, indent=2))

# ---- HTTP bridge ----
def serve(port):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from urllib.parse import urlparse, parse_qs
    hwnd = find_main()
    class H(BaseHTTPRequestHandler):
        def _json(self, obj, code=200):
            body = json.dumps(obj, ensure_ascii=False).encode('utf-8')
            self.send_response(code)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        def _png(self, data):
            self.send_response(200)
            self.send_header('Content-Type', 'image/png')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        def do_GET(self):
            q = parse_qs(urlparse(self.path).query)
            path = urlparse(self.path).path
            try:
                if path == '/status':
                    self._json({'ok': True, 'registers': status(hwnd),
                                'dialogs': [d['detail'] for d in dialogs(hwnd=hwnd)]})
                elif path == '/messages':
                    msgs = messages(hwnd)
                    self._json({'ok': True, 'messages': msgs,
                                'errors': error_lines(msgs)})
                elif path == '/feedback':
                    self._json({'ok': True,
                                'feedback': feedback(hwnd,
                                    dismiss=q.get('dismiss', ['0'])[0] == '1')})
                elif path == '/dismiss':
                    self._json({'ok': True,
                                'closed': dismiss_dialogs(hwnd=hwnd,
                                    errors_only=q.get('errors_only', ['1'])[0] == '1')})
                elif path in ('/shot', '/shot.png'):
                    results = shot(q.get('target', ['main'])[0],
                                   q.get('path', [''])[0], hwnd=hwnd)
                    if path == '/shot.png' or not q.get('path'):
                        self._png(results[0]['png'])
                    else:
                        self._json({'ok': True, 'shots':
                            [{k: v for k, v in s.items() if k != 'png'}
                             for s in results]})
                elif path == '/open':
                    target = q.get('path', [''])[0]
                    if not target:
                        raise ValueError('missing path')
                    opened = open_file(target, hwnd,
                        shot_on_error=q.get('shot_on_error', [''])[0])
                    self._json({'ok': True, 'opened': opened,
                                'feedback': feedback(hwnd)})
                elif path in ('/load-is', '/load_is'):
                    target = q.get('path', [''])[0]
                    if not target:
                        raise ValueError('missing path')
                    loaded = load_is(target, hwnd,
                        shot_on_error=q.get('shot_on_error', [''])[0])
                    self._json({'ok': True, 'loaded': loaded,
                                'feedback': feedback(hwnd)})
                elif path in ('/setio', '/setreg'):
                    val = q.get('value', [''])[0]
                    if not val:
                        raise ValueError('missing value')
                    base = int(q.get('base', ['16'])[0])
                    if path == '/setreg':
                        name = q.get('name', ['IO'])[0]
                        self._json({'ok': True,
                                    'setreg': setreg(name, val, hwnd=hwnd, base=base)})
                    else:
                        self._json({'ok': True,
                                    'setio': setio(val, hwnd=hwnd, base=base)})
                elif path.startswith('/cmd/'):
                    name = path[5:]
                    n = int(q.get('n', ['1'])[0])
                    delay = float(q.get('delay', ['0'])[0])
                    check = q.get('check_errors', ['0'])[0] == '1'
                    fb = {}
                    rows = do_steps(name, n, delay, hwnd, check, fb)
                    self._json({'ok': True, 'command': name, 'steps': rows,
                                'feedback': fb if check else
                                    {'errors': [], 'error_dialogs': []}})
                elif path == '/trace':
                    name = q.get('cmd', ['ustep'])[0]
                    n = int(q.get('n', ['40'])[0])
                    delay = float(q.get('delay', ['0.05'])[0])
                    check = q.get('check_errors', ['0'])[0] == '1'
                    fb = {}
                    rows = do_steps(name, n, delay, hwnd, check, fb)
                    self._json({'ok': True, 'trace': rows, 'feedback': fb})
                elif path == '/commands':
                    self._json({'ok': True, 'commands': CMD})
                else:
                    self._json({'ok': False, 'error': 'not found'}, 404)
            except Exception as ex:
                self._json({'ok': False, 'error': str(ex)}, 500)
        def log_message(self, *a): pass
    srv = ThreadingHTTPServer(('127.0.0.1', port), H)
    print(f'CMStudio HTTP bridge on http://127.0.0.1:{port} (Ctrl+C to stop)')
    print('GET /status | /messages | /feedback | /dismiss | /shot.png?target=main')
    print('GET /open?path=... | /load-is?path=... | /cmd/ustep?n=1 | /trace?cmd=ustep&n=40&delay=0.05')
    srv.serve_forever()

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('action', choices=list(CMD) + ['status', 'trace', 'serve',
                    'messages', 'feedback', 'dismiss', 'shot',
                    'mode', 'setmode', 'offline', 'ensure-mode',
                    'locate-ram', 'setmem', 'setio', 'setreg', 'run-io',
                    'load-is'])
    ap.add_argument('count', nargs='?', type=int, default=1)
    ap.add_argument('--anchor', default='0x18',
                    help='setmem: logical addr used as probe anchor (default 0x18)')
    ap.add_argument('--write', action='append', default=[], metavar='ADDR=VALUE',
                    help='setmem: memory cell to write, repeatable, e.g. 18=9300')
    ap.add_argument('--ram-base', default='',
                    help='setmem: physical anchor addr from locate-ram (hex)')
    ap.add_argument('--after-file', default='',
                    help='setmem: reload this ASM after probing, then write')
    ap.add_argument('--cmd', default='ustep')
    ap.add_argument('--steps', type=int, default=40)
    ap.add_argument('--delay', type=float, default=0.05)
    ap.add_argument('--out', default='')
    ap.add_argument('--port', type=int, default=8765)
    ap.add_argument('--file', default='', help='path for the open action')
    ap.add_argument('--is-path', default='',
                    help='load-is: .IS path; run-io: optional IS loaded before ASM')
    ap.add_argument('--value', default='', help='setio/setreg: value to write, e.g. 06 or 0061')
    ap.add_argument('--name', default='', help='setreg: register panel name, e.g. PC, AX, AR, IR, uPC')
    ap.add_argument('--base', type=int, default=16,
                    help='setio: radix for --value (default 16)')
    ap.add_argument('--inputs', default='',
                    help='run-io: comma-separated values in IN order, e.g. 93,06')
    ap.add_argument('--target', default='main',
                    help='shot target: main|dialog|error|all|<hwnd hex>')
    ap.add_argument('--dismiss', action='store_true',
                    help='close error pop-ups after reading feedback')
    ap.add_argument('--check-errors', action='store_true',
                    help='stop a trace when CMStudio reports an error')
    ap.add_argument('--shot-on-error', default='',
                    help='save an error pop-up screenshot when open fails')
    ap.add_argument('--set', action='append', default=[], metavar='分组=选项',
                    help='setmode 用，可重复，如 --set "方式字=微程序控制"')
    a = ap.parse_args()
    if a.action == 'serve': return serve(a.port)
    hwnd = find_main()
    if a.action == 'mode':
        dump_feedback({'config': read_config(hwnd), 'comm': read_comm(hwnd)})
        return
    if a.action == 'setmode':
        opts = {}
        for kv in a.set:
            if '=' not in kv:
                raise SystemExit(f'bad --set {kv!r}, want 分组=选项')
            k, v = kv.split('=', 1)
            opts[k.strip()] = v.strip()
        if not opts:
            raise SystemExit('setmode requires at least one --set')
        dump_feedback(set_config(opts, apply=True, hwnd=hwnd))
        return
    if a.action == 'offline':
        dump_feedback(set_offline(hwnd)); return
    if a.action == 'ensure-mode':
        dump_feedback(ensure_mode(hwnd=hwnd)); return
    if a.action == 'open':
        if not a.file:
            raise SystemExit('open requires --file <path>')
        path = open_file(a.file, hwnd, shot_on_error=a.shot_on_error)
        print('opened', path)
        dump_feedback(feedback(hwnd))
        return
    if a.action in ('load-is', 'load_is') and (a.is_path or a.file):
        # load_is 也在 CMD 表里；给了路径就走文件选择器，否则下面走原始命令。
        path = a.is_path or a.file
        loaded = load_is(path, hwnd, shot_on_error=a.shot_on_error)
        print('loaded IS', loaded)
        dump_feedback(feedback(hwnd))
        return
    if a.action == 'setio':
        if not a.value:
            raise SystemExit('setio requires --value <value>')
        dump_feedback(setio(a.value, hwnd=hwnd, base=a.base))
        return
    if a.action == 'setreg':
        if not a.name or not a.value:
            raise SystemExit('setreg requires --name <REG> --value <value>')
        dump_feedback(setreg(a.name, a.value, hwnd=hwnd, base=a.base))
        return
    if a.action == 'run-io':
        if not a.file:
            raise SystemExit('run-io requires --file <asm>')
        if not a.inputs:
            raise SystemExit('run-io requires --inputs v1,v2,...')
        vals = [x.strip() for x in a.inputs.split(',') if x.strip()]
        r = run_with_inputs(vals, asm_path=a.file, hwnd=hwnd,
                            max_steps=a.steps if a.steps != 40 else 45,
                            is_path=a.is_path)
        if a.out:
            import json as _json
            with open(a.out, 'w', encoding='utf-8') as f:
                _json.dump(r, f, ensure_ascii=False, indent=2)
            print('saved', a.out)
        dump_feedback(r if not a.out else {k: r[k] for k in ('ok', 'inputs', 'injected', 'result')})
        return
    if a.action == 'status':
        print(json.dumps(status(hwnd), ensure_ascii=False, indent=2)); return
    if a.action == 'messages':
        msgs = messages(hwnd)
        dump_feedback({'messages': msgs,
                       'errors': error_lines(msgs)})
        return
    if a.action == 'feedback':
        dump_feedback(feedback(hwnd, dismiss=a.dismiss)); return
    if a.action == 'dismiss':
        print(json.dumps(dismiss_dialogs(hwnd=hwnd, errors_only=True),
                         ensure_ascii=False)); return
    if a.action == 'shot':
        results = shot(a.target, a.out, hwnd=hwnd)
        for r in results:
            r.pop('png', None)  # binary PNG is only for the HTTP bridge
        dump_feedback(results)
        return
    if a.action in ('locate-ram', 'setmem'):
        import cmstudio_mem as mem
        pid = _pid_of(hwnd)
        ph = mem.open_process(pid)
        try:
            if a.action == 'locate-ram':
                probe_dir = (os.path.dirname(a.file) if a.file else
                             r'E:/计算机组成与系统原理/实验四')
                rmap = mem.locate_via_probe(sys.modules[__name__], ph, probe_dir)
                out = {'found': bool(rmap)}
                if rmap:
                    out.update(rmap.to_dict())
                dump_feedback(out)
                return
            # setmem: need anchor physical address
            def parse_num(s):
                s = s.strip().lower()
                if s.endswith('h'):
                    return int(s[:-1], 16)
                if s.startswith('0x'):
                    return int(s, 16)
                return int(s, 16)  # default: assembly-style hex

            writes = []
            for kv in a.write:
                if '=' not in kv:
                    raise SystemExit(f'bad --write {kv!r}, want ADDR=VALUE')
                k2, v2 = kv.split('=', 1)
                writes.append((parse_num(k2), parse_num(v2)))
            if not writes:
                raise SystemExit('setmem requires --write ADDR=VALUE')
            if a.after_file:
                open_file(a.after_file, hwnd)
                time.sleep(0.4)
                send('load', hwnd)
                time.sleep(0.4)
            if a.ram_base:
                anchor = int(a.ram_base, 0)
                rmap = mem.RamMap(anchor)
            else:
                rmap = mem.locate_via_probe(sys.modules[__name__], ph,
                                            r'E:/计算机组成与系统原理/实验四')
                if a.after_file:
                    open_file(a.after_file, hwnd)
                    time.sleep(0.4)
                    send('load', hwnd)
                    time.sleep(0.4)
            if not rmap:
                dump_feedback({'ok': False, 'error': 'RAM anchor not found'})
                return
            result = {'ok': True, 'anchor': rmap.to_dict(), 'writes': []}
            for addr, val in writes:
                ok = rmap.write(ph, addr, val)
                back = rmap.read(ph, addr)
                result['writes'].append({
                    'addr': hex(addr), 'value': hex(val),
                    'ok': ok, 'readback': hex(back) if back is not None else None})
            dump_feedback(result)
        finally:
            mem.k.CloseHandle(ph)
        return
    n = a.steps if a.action == 'trace' else a.count
    name = a.cmd if a.action == 'trace' else a.action
    fb = {}
    rows = do_steps(name, n, a.delay, hwnd, a.check_errors, fb)
    print_rows(rows)
    if a.check_errors:
        dump_feedback(fb)
    if a.out:
        with open(a.out, 'w', newline='', encoding='utf-8') as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader(); w.writerows(rows)
        print('saved', a.out)

if __name__ == '__main__':
    main()
