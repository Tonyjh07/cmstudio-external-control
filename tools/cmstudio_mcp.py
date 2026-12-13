#!/usr/bin/env python3
"""CMStudio MCP server (stdio, zero-dependency MCP 2024-11-05).

Wraps cmstudio_ctl.py so any MCP client (WorkBuddy, Claude, ...) can drive
Dais-CMX16+ CMStudio: one-shot launch/run/read, single steps with register
readback, assembler feedback, and window screenshots returned as MCP images.

Design (documented in 08-CMStudio外部控制方案.md 第10节):
  高级工具（一次到位，自动处理启动/报错/清理）:
    cm_run_program      打开 ASM -> 汇编装载 -> 复位 -> 运行 -> 读寄存器与反馈
                        可选 is_path：先经菜单调入指令系统/微程序，适配无 #LOAD 的源程序
    cm_check_asm        只汇编查错，返回错误明细；同样支持 is_path
    cm_trace            复位后单步跟踪 N 步，返回寄存器轨迹表
    cm_screenshot       截图主窗口/报错弹窗，返回 MCP 图像内容
    cm_read_state       读寄存器 + 信息面板 + 弹窗（纯只读）
  底层工具（对应 WM_COMMAND 原语）:
    cm_open_file        后台打开 ASM 文件
    cm_load             汇编并装载（0x001E）
    cm_load_is          调入指令系统/微程序（0x0008）
    cm_reset            复位
    cm_run / cm_pause   全速运行 / 暂停
    cm_step             ustep/tick/pstep/mstep 单步 n 次，逐次返回寄存器
    cm_send_command     发任意已知 WM_COMMAND
    cm_messages         信息面板全部文本 + 错误行
    cm_dialogs          列出弹窗（含文本）
    cm_dismiss          关闭报错弹窗
    cm_list_commands    已知命令 ID 表
    cm_get_mode/cm_set_mode/cm_set_offline/cm_ensure_mode  模拟/微控模式读取与切换
"""
import base64, json, os, sys, time, subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import cmstudio_ctl as ctl  # noqa: E402

CMSTUDIO_EXE = os.path.normpath(os.path.join(HERE, '..', '..', 'CMStudio', 'CMStudio.exe'))
CMX16_DIR = os.path.join(CMSTUDIO_EXE and os.path.dirname(CMSTUDIO_EXE) or '', 'CMX16')
SHOT_DIR = os.path.join(HERE, '..', 'validation')

PROTOCOL = '2024-11-05'
SERVER_INFO = {'name': 'cmstudio-mcp', 'version': '1.0.0'}

# ---------------------------------------------------------------- helpers

def ensure_cmstudio(timeout=20.0):
    """Return the main window handle, starting CMStudio if needed."""
    try:
        return ctl.find_main()
    except RuntimeError:
        pass
    if not os.path.isfile(CMSTUDIO_EXE):
        raise RuntimeError(f'CMStudio.exe not found: {CMSTUDIO_EXE}')
    subprocess.Popen([CMSTUDIO_EXE], cwd=os.path.dirname(CMSTUDIO_EXE) or '.')
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            return ctl.find_main()
        except RuntimeError:
            time.sleep(0.3)
    raise RuntimeError('CMStudio started but main window did not appear')

def _reg_text(regs):
    return ' | '.join(f'{k}={v}' for k, v in regs.items()) or '(empty)'

def _shot_content(h, label):
    info = ctl.capture_window(h)
    return {
        'type': 'text',
        'text': f'{label}: {info["width"]}x{info["height"]} px, '
                f'{info["bytes"]} bytes (hwnd {hex(h)})',
    }, {
        'type': 'image',
        'data': base64.b64encode(info['png']).decode('ascii'),
        'mimeType': 'image/png',
    }

# ---------------------------------------------------------------- 高级工具

def _ensure_paused(hwnd):
    """如果程序正在运行，先暂停，否则打开文件等模态操作无法进行。"""
    try:
        ctl.send('pause', hwnd, timeout_ms=1500)
        time.sleep(0.2)
    except Exception:
        pass

def _load_is_if_requested(args, hwnd):
    """可选：先经「文件→调入指令系统/微程序」装入指定 .IS。"""
    raw = args.get('is_path') or args.get('is_file') or ''
    if not raw:
        return ''
    path = os.path.abspath(str(raw))
    if not os.path.isfile(path):
        raise FileNotFoundError(path)
    ctl.load_is(path, hwnd)
    time.sleep(0.3)
    return path

def _prepared_asm_for_is(args, is_loaded):
    """若指定 IS，返回临时 ASM 路径；否则返回空串。"""
    if not is_loaded or not args.get('asm_path'):
        return ''
    return ctl.prepare_asm_with_is(args['asm_path'], is_loaded)

def t_run_program(args):
    path = os.path.abspath(args['asm_path'])
    if not os.path.isfile(path):
        raise FileNotFoundError(path)
    hwnd = ensure_cmstudio()
    _ensure_paused(hwnd)
    is_loaded = _load_is_if_requested(args, hwnd)
    prepared = _prepared_asm_for_is(args, is_loaded)
    mode = None
    if args.get('ensure_mode', True):
        # 课程设计要求「微控（微程序控制）+ 脱机模拟」；不匹配时才切换。
        mode = ctl.ensure_mode(micro=True, hwnd=hwnd)
    ctl.open_file(prepared or path, hwnd)
    try:
        ctl.send('load', hwnd)
    finally:
        ctl._discard_prepared_asm(prepared)
    fb = ctl.feedback(hwnd)
    if fb['errors'] or fb['error_dialogs']:
        return {'ok': False, 'stage': 'assemble',
                'errors': fb['errors'], 'dialogs': [d['detail'] for d in fb['error_dialogs']],
                'hint': '汇编失败，未运行。'}
    ctl.send('reset', hwnd)
    # 全速运行会让主线程进入运行循环，SendMessageTimeout 等不到返回；
    # 必须用 PostMessage，否则必然超时（命令本身其实已生效）。
    ctl.u.PostMessageW(hwnd, ctl.WM_COMMAND, ctl.CMD['run'], 0)
    wait_s = float(args.get('wait_seconds', 1.5))
    time.sleep(wait_s)
    ctl.send('pause', hwnd)
    regs = ctl.status(hwnd)
    fb = ctl.feedback(hwnd, dismiss=args.get('dismiss_errors', True))
    return {'ok': True, 'registers': regs,
            'summary': _reg_text(regs),
            'mode_check': mode,
            'is_loaded': is_loaded,
            'messages': fb['messages'][-20:],
            'errors': fb['errors'],
            'error_dialogs': [d['detail'] for d in fb['error_dialogs']]}

def t_check_asm(args):
    path = os.path.abspath(args['asm_path'])
    hwnd = ensure_cmstudio()
    _ensure_paused(hwnd)
    is_loaded = _load_is_if_requested(args, hwnd)
    prepared = _prepared_asm_for_is(args, is_loaded)
    ctl.open_file(prepared or path, hwnd)
    try:
        ctl.send('load', hwnd)
    finally:
        ctl._discard_prepared_asm(prepared)
    fb = ctl.feedback(hwnd, dismiss=args.get('dismiss_errors', True))
    return {'ok': not (fb['errors'] or fb['error_dialogs']),
            'is_loaded': is_loaded,
            'errors': fb['errors'],
            'error_dialogs': [d['detail'] for d in fb['error_dialogs']],
            'messages': fb['messages']}

def t_trace(args):
    hwnd = ensure_cmstudio()
    cmd = args.get('command', 'ustep')
    if cmd not in ('ustep', 'tick', 'pstep', 'mstep'):
        raise ValueError('command must be one of ustep/tick/pstep/mstep')
    n = int(args.get('steps', 20))
    delay = float(args.get('delay', 0.05))
    if args.get('reset', True):
        ctl.send('reset', hwnd)
    fb = {}
    rows = ctl.do_steps(cmd, n, delay, hwnd, args.get('check_errors', True), fb)
    cols = list(rows[0]) if rows else []
    table = {'columns': cols, 'rows': rows}
    lines = [' | '.join(f'{c:>5}' for c in cols)]
    for r in rows:
        lines.append(' | '.join(f'{str(r.get(c, "")):>5}' for c in cols))
    return {'ok': True, 'command': cmd, 'steps_done': len(rows),
            'table': table, 'ascii': '\n'.join(lines),
            'errors': fb.get('errors', []),
            'error_dialogs': [d['detail'] for d in fb.get('error_dialogs', [])]}

def t_screenshot(args):
    hwnd = ensure_cmstudio()
    target = args.get('target', 'main')
    ds = ctl.dialogs(hwnd=hwnd)
    if target == 'main':
        handles = [hwnd]
    elif target == 'error':
        handles = [int(d['hwnd'], 16) for d in ds if ctl.looks_like_error(d)] or [hwnd]
    elif target == 'all':
        handles = [hwnd] + [int(d['hwnd'], 16) for d in ds]
    else:
        raise ValueError('target must be main|error|all')
    content = []
    for i, h in enumerate(handles):
        if not ctl.u.IsWindow(h):
            continue
        label = '主窗口' if h == hwnd else f'弹窗{i + 1}'
        t, img = _shot_content(h, label)
        content.extend([t, img])
    return content

def t_read_state(args):
    hwnd = ensure_cmstudio()
    regs = ctl.status(hwnd)
    fb = ctl.feedback(hwnd, dismiss=args.get('dismiss_errors', False))
    return {'registers': regs, 'summary': _reg_text(regs),
            'messages': fb['messages'], 'errors': fb['errors'],
            'dialogs': [d['detail'] for d in fb['dialogs']]}

def t_get_mode(args):
    hwnd = ensure_cmstudio()
    cfg = ctl.read_config(hwnd)
    comm = ctl.read_comm(hwnd)
    picked = {g: [k for k, v in d.items() if v] for g, d in cfg.items()}
    return {'mode': picked, 'config': cfg, 'comm': comm,
            'is_micro': '微程序控制' in picked.get('方式字', []),
            'is_offline': '脱机' in comm.get('status', '')}

def t_set_mode(args):
    hwnd = ensure_cmstudio()
    options = args.get('options') or {}
    if not options:
        raise ValueError('options 不能为空，例如 {"方式字":"微程序控制"}')
    return ctl.set_config(options, apply=args.get('apply', True), hwnd=hwnd)

def t_set_offline(args):
    hwnd = ensure_cmstudio()
    return ctl.set_offline(hwnd)

def t_ensure_mode(args):
    hwnd = ensure_cmstudio()
    return ctl.ensure_mode(micro=args.get('micro', True), hwnd=hwnd)

# ---------------------------------------------------------------- 底层工具

def t_open_file(args):
    hwnd = ensure_cmstudio()
    _ensure_paused(hwnd)
    path = ctl.open_file(args['asm_path'], hwnd)
    return {'ok': True, 'opened': path, 'messages': ctl.messages(hwnd)}

def t_load(args):
    hwnd = ensure_cmstudio()
    ctl.send('load', hwnd)
    fb = ctl.feedback(hwnd, dismiss=True)
    return {'ok': not fb['errors'] and not fb['error_dialogs'],
            'errors': fb['errors'],
            'error_dialogs': [d['detail'] for d in fb['error_dialogs']],
            'messages': fb['messages']}

def t_load_is(args):
    """调入指令系统/微程序；给 is_path 时自动填文件选择器。"""
    hwnd = ensure_cmstudio()
    _ensure_paused(hwnd)
    raw = args.get('is_path') or args.get('path') or ''
    if not raw:
        # 不指定路径就只打开选择器；必须 PostMessage，SendMessage 会被模态框卡住。
        ctl.u.PostMessageW(hwnd, ctl.WM_COMMAND, ctl.CMD['load_is'], 0)
        return {'ok': True, 'command': 'load_is',
                'dialog_open': True, 'loaded': ''}
    path = os.path.abspath(str(raw))
    if not os.path.isfile(path):
        raise FileNotFoundError(path)
    loaded = ctl.load_is(path, hwnd)
    fb = ctl.feedback(hwnd)
    return {'ok': True, 'command': 'load_is', 'loaded': loaded,
            'messages': fb['messages'], 'errors': fb['errors'],
            'error_dialogs': [d['detail'] for d in fb['error_dialogs']]}

def t_simple(cmd_name):
    def fn(args):
        hwnd = ensure_cmstudio()
        if cmd_name == 'run':  # 运行循环阻塞 UI 线程，只能 PostMessage
            ctl.u.PostMessageW(hwnd, ctl.WM_COMMAND, ctl.CMD['run'], 0)
        else:
            ctl.send(cmd_name, hwnd)
        return {'ok': True, 'command': cmd_name,
                'registers': ctl.status(hwnd), 'summary': _reg_text(ctl.status(hwnd))}
    return fn

def t_step(args):
    hwnd = ensure_cmstudio()
    cmd = args.get('command', 'ustep')
    if cmd not in ('ustep', 'tick', 'pstep', 'mstep'):
        raise ValueError('command must be one of ustep/tick/pstep/mstep')
    n = int(args.get('steps', 1))
    delay = float(args.get('delay', 0))
    fb = {}
    rows = ctl.do_steps(cmd, max(1, n), delay, hwnd,
                        args.get('check_errors', True), fb)
    last = rows[-1] if rows else {}
    return {'ok': True, 'command': cmd, 'steps_done': len(rows),
            'registers': last, 'summary': _reg_text(last),
            'trace': rows, 'errors': fb.get('errors', []),
            'error_dialogs': [d['detail'] for d in fb.get('error_dialogs', [])]}

def _parse_hex(s):
    s = str(s).strip().lower()
    if s.endswith('h'):
        return int(s[:-1], 16)
    if s.startswith('0x'):
        return int(s, 16)
    return int(s, 16)


def t_locate_ram(args):
    hwnd = ensure_cmstudio()
    _ensure_paused(hwnd)
    probe_dir = args.get('probe_dir') or os.path.dirname(CMSTUDIO_EXE)
    import cmstudio_mem as mem
    ph = mem.open_process(ctl._pid_of(hwnd))
    try:
        rmap = mem.locate_via_probe(ctl, ph, probe_dir)
        if not rmap:
            return {'ok': False, 'error': 'RAM anchor not found'}
        return {'ok': True, 'anchor': rmap.to_dict(),
                'hint': '用 anchor.cell_addr_18 作为 setmem 的 anchor 参数；'
                        '探针会覆盖当前程序，定位后请重新打开并装载正式程序'}
    finally:
        mem.k.CloseHandle(ph)


def t_setmem(args):
    hwnd = ensure_cmstudio()
    _ensure_paused(hwnd)
    writes = args.get('writes')
    if isinstance(writes, dict):
        writes = [{'addr': k, 'value': v} for k, v in writes.items()]
    if not writes:
        raise ValueError('writes required: [{addr, value}, ...]')
    after_file = args.get('asm_path')
    if after_file:
        ctl.open_file(after_file, hwnd)
        ctl.send('load', hwnd)
        time.sleep(0.4)
    import cmstudio_mem as mem
    ph = mem.open_process(ctl._pid_of(hwnd))
    try:
        anchor = args.get('anchor')
        if anchor:
            rmap = mem.RamMap(_parse_hex(anchor))
        else:
            probe_dir = args.get('probe_dir') or os.path.dirname(after_file or '') \
                or os.path.dirname(CMSTUDIO_EXE)
            rmap = mem.locate_via_probe(ctl, ph, probe_dir)
            if not rmap:
                return {'ok': False, 'error': 'RAM anchor not found'}
            if after_file:
                ctl.open_file(after_file, hwnd)
                ctl.send('load', hwnd)
                time.sleep(0.4)
        out = []
        for w in writes:
            addr = _parse_hex(w['addr'])
            value = _parse_hex(w['value'])
            ok = rmap.write(ph, addr, value)
            back = rmap.read(ph, addr)
            out.append({'addr': hex(addr), 'value': hex(value),
                        'ok': ok, 'readback': hex(back) if back is not None else None})
        return {'ok': all(x['ok'] for x in out), 'anchor': rmap.to_dict(),
                'writes': out, 'registers': ctl.status(hwnd)}
    finally:
        mem.k.CloseHandle(ph)


def t_setio(args):
    """运行时把值写入 I/O 输入开关（点击 IO=XXXX 面板 → TdlgInputBox）。"""
    hwnd = ensure_cmstudio()
    _ensure_paused(hwnd)
    if 'value' not in args:
        raise ValueError('value required')
    base = int(args.get('base', 16))
    result = ctl.setio(args['value'], hwnd=hwnd, base=base)
    result['registers'] = ctl.status(hwnd)
    return result


def t_setreg(args):
    """点击任意寄存器面板并写入值（IO/AX/BX/CX/DX/SP/PC/AR/IR/uPC...）。"""
    hwnd = ensure_cmstudio()
    _ensure_paused(hwnd)
    if 'name' not in args or 'value' not in args:
        raise ValueError('name and value required')
    result = ctl.setreg(args['name'], args['value'], hwnd=hwnd,
                        base=int(args.get('base', 16)))
    result['registers'] = ctl.status(hwnd)
    return result


def t_run_io(args):
    """一键：装载程序 → 运行时把 values 依次经 IO 开关送入每条 IN R0,IOL → 报告结果。"""
    hwnd = ensure_cmstudio()
    _ensure_paused(hwnd)
    asm = args.get('asm_path')
    if not asm:
        raise ValueError('asm_path required')
    values = args.get('values')
    if isinstance(values, str):
        values = [x.strip() for x in values.split(',') if x.strip()]
    if not values:
        raise ValueError('values required: ["93","06"] or "93,06"')
    return ctl.run_with_inputs(values, asm_path=asm, hwnd=hwnd,
                               max_steps=int(args.get('max_steps', 45)),
                               is_path=args.get('is_path', ''))


def t_patch_and_run(args):
    """One-shot: open ASM -> load -> patch RAM cells -> run N steps -> report."""
    hwnd = ensure_cmstudio()
    _ensure_paused(hwnd)
    asm = args['asm_path']
    ctl.open_file(asm, hwnd)
    ctl.send('load', hwnd)
    time.sleep(0.4)
    fb = ctl.feedback(hwnd, dismiss=True)
    if fb['errors']:
        return {'ok': False, 'stage': 'assemble', 'errors': fb['errors']}
    writes = args.get('writes', [])
    if isinstance(writes, dict):
        writes = [{'addr': k, 'value': v} for k, v in writes.items()]
    patched = []
    if writes:
        import cmstudio_mem as mem
        ph = mem.open_process(ctl._pid_of(hwnd))
        try:
            anchor = args.get('anchor')
            if anchor:
                rmap = mem.RamMap(_parse_hex(anchor))
            else:
                probe_dir = args.get('probe_dir') or os.path.dirname(asm)
                # locate via probe (changes program), then reload real program
                rmap = mem.locate_via_probe(ctl, ph, probe_dir)
                if not rmap:
                    return {'ok': False, 'stage': 'locate'}
                ctl.open_file(asm, hwnd)
                ctl.send('load', hwnd)
                time.sleep(0.4)
            for w in writes:
                addr = _parse_hex(w['addr'])
                value = _parse_hex(w['value'])
                rmap.write(ph, addr, value)
                patched.append({'addr': hex(addr), 'value': hex(value),
                                'readback': hex(rmap.read(ph, addr) or 0)})
        finally:
            mem.k.CloseHandle(ph)
    n = int(args.get('steps', 24))
    cmd = args.get('command', 'ustep')
    rows = ctl.do_steps(cmd, n, 0, hwnd, False, {})
    last = rows[-1] if rows else ctl.status(hwnd)
    return {'ok': True, 'patched': patched, 'steps': len(rows),
            'registers': last, 'summary': _reg_text(last)}


def t_send_command(args):
    hwnd = ensure_cmstudio()
    ret = ctl.send(args['command'], hwnd,
                   timeout_ms=int(args.get('timeout_ms', 3000)))
    return {'ok': True, 'command': args['command'], 'result': ret,
            'registers': ctl.status(hwnd)}

def t_messages(args):
    hwnd = ensure_cmstudio()
    msgs = ctl.messages(hwnd)
    return {'messages': msgs, 'errors': ctl.error_lines(msgs)}

def t_dialogs(args):
    hwnd = ensure_cmstudio()
    return {'dialogs': ctl.dialogs(hwnd=hwnd)}

def t_dismiss(args):
    hwnd = ensure_cmstudio()
    closed = ctl.dismiss_dialogs(hwnd=hwnd,
                                 errors_only=args.get('errors_only', True))
    return {'ok': True, 'closed': closed}

def t_list_commands(args):
    return {'commands': {k: f'0x{v:04X}' for k, v in ctl.CMD.items()},
            'watched_registers': ctl.WATCH}

# ---------------------------------------------------------------- tool table

TOOLS = [
    # ---- 高级 ----
    ('cm_run_program', '一键运行 ASM 程序：可选先调入 IS→后台打开→汇编装载→复位→全速运行→暂停，返回寄存器与报错。汇编失败时不开跑，直接给出错误明细。',
     {'type': 'object', 'properties': {
         'asm_path': {'type': 'string', 'description': 'ASM 文件绝对路径'},
         'is_path': {'type': 'string', 'description': '可选 .IS 路径；先经文件→调入指令系统/微程序装入，适配源程序无 #LOAD 或 #LOAD 路径找不到 IS'},
         'wait_seconds': {'type': 'number', 'description': '运行等待秒数，默认 1.5'},
         'ensure_mode': {'type': 'boolean',
                         'description': '是否自动校验并切换到「微程序控制+脱机模拟」，默认 true'},
         'dismiss_errors': {'type': 'boolean', 'description': '是否关闭报错弹窗，默认 true'}},
      'required': ['asm_path']}),
    ('cm_check_asm', '只汇编查错：可选先调入 IS，再打开并汇编 ASM，返回错误行明细，不运行。',
     {'type': 'object', 'properties': {
         'asm_path': {'type': 'string'},
         'is_path': {'type': 'string', 'description': '可选 .IS 路径，先调入指令系统/微程序'},
         'dismiss_errors': {'type': 'boolean', 'default': True}},
      'required': ['asm_path']}),
    ('cm_trace', '复位后单步跟踪：执行 N 次单步并采集每步寄存器，返回轨迹表。默认出错即停。',
     {'type': 'object', 'properties': {
         'command': {'type': 'string', 'enum': ['ustep', 'tick', 'pstep', 'mstep'],
                     'description': 'ustep=微单步 tick=单拍 pstep=机器单步 mstep=宏单步，默认 ustep'},
         'steps': {'type': 'integer', 'default': 20},
         'delay': {'type': 'number', 'description': '步间隔秒，默认 0.05'},
         'reset': {'type': 'boolean', 'default': True},
         'check_errors': {'type': 'boolean', 'default': True}}}),
    ('cm_screenshot', '截取 CMStudio 窗口图像（主窗口或报错弹窗），以图片返回，可直接查看。PrintWindow 实现，窗口被遮挡也能截。',
     {'type': 'object', 'properties': {
         'target': {'type': 'string', 'enum': ['main', 'error', 'all'], 'default': 'main'}}}),
    ('cm_read_state', '纯只读状态：寄存器 + 信息面板全部文本 + 弹窗文本。',
     {'type': 'object', 'properties': {
         'dismiss_errors': {'type': 'boolean', 'default': False}}}),
    ('cm_get_mode', '读取当前工作方式（方式字/连接方式/产品型号/模型机）与通信方式（脱机模拟/硬件联机）。',
     {'type': 'object', 'properties': {}}),
    ('cm_set_mode', '设置工作方式。示例 {"方式字":"微程序控制","连接方式":"在线"}；apply=false 只预览。',
     {'type': 'object', 'properties': {
         'options': {'type': 'object', 'description': '分组名 -> 选项文本'},
         'apply': {'type': 'boolean', 'default': True}},
      'required': ['options']}),
    ('cm_set_offline', '切换为「软件脱机模拟」（无实验箱也能运行）。',
     {'type': 'object', 'properties': {}}),
    ('cm_ensure_mode', '一键确保课程设计所需模式：微程序控制(微控) + 在线 + 软件脱机模拟；已符合则不改动。',
     {'type': 'object', 'properties': {
         'micro': {'type': 'boolean', 'default': True}}}),
    ('cm_patch_and_run', '一键：打开ASM→汇编装载→后台写RAM单元→单步运行→返回结果。用于绕过 #SET RAM 只认第一行的坑，例如补写学号单元。writes=[{addr:"18h",value:"9300h"}]。',
     {'type': 'object', 'properties': {
         'asm_path': {'type': 'string', 'description': 'ASM 文件绝对路径'},
         'writes': {'type': 'array', 'description': '要写入的 RAM 单元列表',
                    'items': {'type': 'object', 'properties': {
                        'addr': {'type': 'string', 'description': '逻辑地址，如 18h 或 0x18'},
                        'value': {'type': 'string', 'description': '16位值，如 9300h'}},
                              'required': ['addr', 'value']}},
         'anchor': {'type': 'string', 'description': '可选：locate_ram 得到的 cell_addr_18，给定时跳过探针定位'},
         'steps': {'type': 'integer', 'default': 24},
         'command': {'type': 'string', 'enum': ['ustep', 'tick', 'pstep', 'mstep'],
                     'default': 'ustep'},
         'probe_dir': {'type': 'string', 'description': '探针 ASM 所在目录（需含 MXJ2.IS），默认 ASM 所在目录'}},
      'required': ['asm_path']}),
    ('cm_locate_ram', '差分探针定位当前进程 RAM 物理锚点（cell_addr_18）。会临时装入两个探针程序，定位后需重新装载正式程序。全程后台。',
     {'type': 'object', 'properties': {
         'probe_dir': {'type': 'string', 'description': '探针 ASM 目录（需含 MXJ2.IS）'}}}),
    ('cm_run_io', '一键 IO 输入演示：装载 ASM → 在每条 IN R0,IOL 取指拍自动送值 → 跑到结束返回结果。values 为按 IN 顺序的值列表。',
     {'type': 'object', 'properties': {
         'asm_path': {'type': 'string', 'description': '要装载的 ASM 路径'},
         'is_path': {'type': 'string', 'description': '可选 .IS 路径，先调入指令系统/微程序'},
         'values': {'description': '按 IN 出现顺序的值，数组或逗号分隔字符串，如 ["93","06"]'},
         'max_steps': {'type': 'integer', 'default': 45}},
      'required': ['asm_path', 'values']}),
    ('cm_setreg', '点击任意寄存器面板写值：IO/AX/BX/CX/DX/SP/PC/AR/IR/uPC 等。写前先 pause/reset，避免被微指令覆盖。',
     {'type': 'object', 'properties': {
         'name': {'type': 'string', 'description': '面板名，如 IO/AX/PC/AR'},
         'value': {'type': 'string', 'description': '写入值，按 base 解释'},
         'base': {'type': 'integer', 'default': 16}},
      'required': ['name', 'value']}),
    ('cm_setio', '运行时把值写入 I/O 输入开关（点 IO=XXXX 面板弹框填值）。供 IN R0,IOL 读取；value 按 base 进制解释，默认 16。',
     {'type': 'object', 'properties': {
         'value': {'type': 'string', 'description': '写入值，如 "06" 或 "93"，按 base 解释'},
         'base': {'type': 'integer', 'default': 16, 'description': 'value 的进制，默认 16'}},
      'required': ['value']}),
    ('cm_setmem', '后台直接写模型机 RAM 单元（WriteProcessMemory，无需焦点）。可配合 anchor 使用，或用 asm_path+探针自动定位后写入。',
     {'type': 'object', 'properties': {
         'writes': {'type': 'array', 'description': '[{addr,value}, ...]',
                    'items': {'type': 'object', 'properties': {
                        'addr': {'type': 'string'}, 'value': {'type': 'string'}},
                              'required': ['addr', 'value']}},
         'asm_path': {'type': 'string', 'description': '写入前要装载的正式 ASM（可选）'},
         'anchor': {'type': 'string', 'description': 'locate_ram 得到的 cell_addr_18'},
         'probe_dir': {'type': 'string'}},
      'required': ['writes']}),
    # ---- 底层 ----
    ('cm_open_file', '后台打开 ASM 文件（不弹前台对话框）。',
     {'type': 'object', 'properties': {'asm_path': {'type': 'string'}},
      'required': ['asm_path']}),
    ('cm_load', '汇编并装载当前文件（等价菜单"汇编调试装载"），返回错误与信息面板。',
     {'type': 'object', 'properties': {}}),
    ('cm_load_is', '调入指令系统/微程序 (.IS)。给 is_path 时后台自动填「打开」文件选择器；不给则只弹出选择器。',
     {'type': 'object', 'properties': {
         'is_path': {'type': 'string', 'description': '可选 .IS 路径；path 为兼容别名'},
         'path': {'type': 'string', 'description': 'is_path 的兼容别名'}}}),
    ('cm_reset', '复位 CPU。', {'type': 'object', 'properties': {}}),
    ('cm_run', '全速运行。', {'type': 'object', 'properties': {}}),
    ('cm_pause', '暂停运行。', {'type': 'object', 'properties': {}}),
    ('cm_step', '底层单步：执行 n 次并逐步采集寄存器，返回最后一步与完整轨迹。',
     {'type': 'object', 'properties': {
         'command': {'type': 'string', 'enum': ['ustep', 'tick', 'pstep', 'mstep'],
                     'default': 'ustep'},
         'steps': {'type': 'integer', 'default': 1},
         'delay': {'type': 'number', 'default': 0},
         'check_errors': {'type': 'boolean', 'default': True}}}),
    ('cm_send_command', '向主窗口发送任意已知 WM_COMMAND（如 load_is/interrupt/astime 等）。',
     {'type': 'object', 'properties': {
         'command': {'type': 'string', 'description': '命令名，见 cm_list_commands'},
         'timeout_ms': {'type': 'integer', 'default': 3000}},
      'required': ['command']}),
    ('cm_messages', '读取"信息"面板全部文本与错误行。',
     {'type': 'object', 'properties': {}}),
    ('cm_dialogs', '列出当前弹窗及其可读文本。', {'type': 'object', 'properties': {}}),
    ('cm_dismiss', '关闭报错弹窗（绝不触碰主窗口/TApplication）。',
     {'type': 'object', 'properties': {'errors_only': {'type': 'boolean', 'default': True}}}),
    ('cm_list_commands', '列出已知 WM_COMMAND 名称→ID 映射与可读寄存器。',
     {'type': 'object', 'properties': {}}),
]

HANDLERS = {
    'cm_run_program': t_run_program,
    'cm_check_asm': t_check_asm,
    'cm_trace': t_trace,
    'cm_screenshot': t_screenshot,
    'cm_read_state': t_read_state,
    'cm_get_mode': t_get_mode,
    'cm_set_mode': t_set_mode,
    'cm_set_offline': t_set_offline,
    'cm_ensure_mode': t_ensure_mode,
    'cm_patch_and_run': t_patch_and_run,
    'cm_locate_ram': t_locate_ram,
    'cm_setmem': t_setmem,
    'cm_setio': t_setio,
    'cm_setreg': t_setreg,
    'cm_run_io': t_run_io,
    'cm_open_file': t_open_file,
    'cm_load': t_load,
    'cm_load_is': t_load_is,
    'cm_reset': t_simple('reset'),
    'cm_run': t_simple('run'),
    'cm_pause': t_simple('pause'),
    'cm_step': t_step,
    'cm_send_command': t_send_command,
    'cm_messages': t_messages,
    'cm_dialogs': t_dialogs,
    'cm_dismiss': t_dismiss,
    'cm_list_commands': t_list_commands,
}

# ---------------------------------------------------------------- MCP stdio

def _result(req_id, result):
    return json.dumps({'jsonrpc': '2.0', 'id': req_id, 'result': result},
                      ensure_ascii=False)

def handle(req):
    method = req.get('method', '')
    rid = req.get('id')
    if method == 'initialize':
        return _result(rid, {
            'protocolVersion': PROTOCOL,
            'capabilities': {'tools': {}},
            'serverInfo': SERVER_INFO,
        })
    if method == 'notifications/initialized':
        return None  # notification, no reply
    if method == 'ping':
        return _result(rid, {})
    if method == 'tools/list':
        return _result(rid, {'tools': [
            {'name': n, 'description': d, 'inputSchema': s}
            for n, d, s in TOOLS]})
    if method == 'tools/call':
        name = req['params']['name']
        args = req['params'].get('arguments') or {}
        fn = HANDLERS.get(name)
        if fn is None:
            return _result(rid, {'content': [{'type': 'text',
                'text': f'unknown tool {name}'}], 'isError': True})
        try:
            out = fn(args)
        except Exception as ex:
            return _result(rid, {'content': [{'type': 'text',
                'text': f'{type(ex).__name__}: {ex}'}], 'isError': True})
        if isinstance(out, dict):
            return _result(rid, {'content': [{'type': 'text',
                'text': json.dumps(out, ensure_ascii=False, indent=2)}]})
        return _result(rid, {'content': list(out)})  # screenshot: text+image
    if method == 'resources/list':
        return _result(rid, {'resources': []})
    if rid is not None:
        return _result(rid, {'content': [{'type': 'text',
            'text': f'method not supported: {method}'}], 'isError': True})
    return None

def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        try:
            resp = handle(req)
        except Exception as ex:
            resp = json.dumps({'jsonrpc': '2.0',
                'id': req.get('id') if isinstance(req, dict) else None,
                'error': {'code': -32603, 'message': str(ex)}},
                ensure_ascii=False)
        if resp:
            sys.stdout.write(resp + '\n')
            sys.stdout.flush()

if __name__ == '__main__':
    main()
