#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""CMStudio 外部控制 —— 全自动演示脚本（约 15 秒）。

全程后台 Win32 消息，不抢前台、不模拟键盘。流程：

  1. 找不到 CMStudio 就用正确的工作目录自动启动
  2. 检查并自动切换到「微程序控制 + 在线 + 软件脱机模拟」
  3. 后台打开 examples/demo.ASM（自动暂存到 CMX16，保证 #LOAD 能找到 IS）
  4. 汇编装载，读取「信息」面板的错误明细
  5. 依次点按钮：单拍 tick ×3 → 微单步 ustep ×3 → 单步 pstep ×3
  6. 全速运行若干秒后自动暂停（全速运行不会自己结束）
  7. PrintWindow 截图主窗口并保存
  8. 可选：故意装载错误程序，演示报错读取后自动恢复

用法：
    python examples/demo_auto_run.py
    python examples/demo_auto_run.py --run-seconds 5 --with-error-demo
    python examples/demo_auto_run.py --asm "E:/.../abc3.ASM" --show
"""
import argparse
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, 'tools'))

import cmstudio_ctl as ctl  # noqa: E402

CMSTUDIO_EXE = os.path.normpath(os.path.join(ROOT, '..', 'CMStudio', 'CMStudio.exe'))
CMX16_DIR = os.path.join(os.path.dirname(CMSTUDIO_EXE), 'CMX16')
OUT_DIR = os.path.join(HERE, 'output')

T0 = time.time()


def log(step, text=''):
    print(f'\n[{time.time() - T0:5.1f}s] [{step}] {text}' if text
          else f'\n[{time.time() - T0:5.1f}s] [{step}]')


def regs_line(regs, keys=('PC', 'uPC', 'IR', 'IO')):
    return '  '.join(f'{k}={regs.get(k, "-")}' for k in keys)


# ---------------------------------------------------------------- 1. 启动
def ensure_cmstudio(timeout=25.0):
    """有主窗口就直接用；没有就以 CMX16 为工作目录启动（否则 #LOAD 找不到 IS）。"""
    try:
        hwnd = ctl.find_main()
        print(f'    已在运行：hwnd={hex(hwnd)}')
        return hwnd
    except RuntimeError:
        pass
    if not os.path.isfile(CMSTUDIO_EXE):
        raise RuntimeError(f'找不到 CMStudio.exe：{CMSTUDIO_EXE}')
    print(f'    未运行，启动 {CMSTUDIO_EXE}')
    subprocess.Popen([CMSTUDIO_EXE], cwd=CMX16_DIR)
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            hwnd = ctl.find_main()
            print(f'    启动完成：hwnd={hex(hwnd)}')
            return hwnd
        except RuntimeError:
            time.sleep(0.3)
    raise RuntimeError('CMStudio 启动超时')


def stage_asm(path):
    """把 ASM 暂存到 CMX16 目录再打开。

    CMStudio 的 `#LOAD "MXJ2.IS"` 是按**源文件所在目录**解析的（实测），
    仓库里的 examples/demo.ASM 直接打开会找不到 IS，报
    「用当前的指令系统/微程序无法进行汇编」。暂存一份到 CMX16 即可。
    返回 (实际打开的路径, 是否需要在结束时删除)。
    """
    path = os.path.abspath(path)
    if os.path.dirname(path).lower() == os.path.abspath(CMX16_DIR).lower():
        return path, False
    staged = os.path.join(CMX16_DIR, '_demo_auto.ASM')
    with open(path, 'rb') as src, open(staged, 'wb') as dst:
        dst.write(src.read())
    print(f'    已暂存到 CMX16（保证 #LOAD 能找到 IS）：{staged}')
    return staged, True


def ensure_paused(hwnd):
    """全速运行中无法弹模态对话框，打开文件前先暂停（未运行则无副作用）。"""
    try:
        ctl.send('pause', hwnd, timeout_ms=1000)
    except RuntimeError:
        pass
    time.sleep(0.2)


# ---------------------------------------------------------------- 2. 模式
def ensure_mode(hwnd):
    """课程设计要求的『微程序控制 + 在线 + 软件脱机模拟』。"""
    before = ctl.read_config(hwnd)
    comm = ctl.read_comm(hwnd)
    print(f'    当前：方式字={before.get("方式字")}  连接={before.get("连接方式")}  '
          f'通信={comm.get("通信端口") or comm.get("status")}')
    result = ctl.ensure_mode(hwnd=hwnd)
    print(f'    ensure_mode -> {result}')
    after = ctl.read_config(hwnd)
    print(f'    确认：方式字={after.get("方式字")}  连接={after.get("连接方式")}')


# ---------------------------------------------------------------- 3~4. 打开 + 装载
def open_and_load(hwnd, asm_path):
    print(f'    打开：{asm_path}')
    ctl.open_file(asm_path, hwnd)
    print('    汇编装载（0x001E）')
    ctl.send('load', hwnd)

    fb = ctl.feedback(hwnd)
    for line in fb['messages'][-8:]:
        print(f'      信息 | {line}')
    if fb['errors'] or fb['error_dialogs']:
        raise RuntimeError('汇编失败：' + ' / '.join(
            fb['errors'] + [d['detail'] for d in fb['error_dialogs']]))
    print('    汇编成功（信息面板无错误行）')


# ---------------------------------------------------------------- 5. 按钮连点
CLICK_SEQUENCE = [
    ('tick',  3, '单拍（微指令单拍）'),
    ('ustep', 3, '微单步（单步运行微指令）'),
    ('pstep', 3, '单步（单步运行机器指令）'),
]


def demo_clicks(hwnd, pace=0.3):
    """依次点单拍/微单步/单步，每点一次都回读寄存器。"""
    ctl.send('reset', hwnd)
    time.sleep(0.2)
    print('    复位后：' + regs_line(ctl.status(hwnd)))
    for cmd, count, label in CLICK_SEQUENCE:
        print(f'    -- {label} x{count}（命令 0x{ctl.CMD[cmd]:04X}）')
        for i in range(1, count + 1):
            ctl.send(cmd, hwnd)
            time.sleep(pace)                 # 等界面刷新，也便于截图
            s = ctl.status(hwnd)
            print(f'       {cmd} {i}: ' + regs_line(s))


# ---------------------------------------------------------------- 6. 运行
def demo_run(hwnd, seconds=4.0):
    ctl.send('reset', hwnd)
    # 关键：run 会让 UI 线程进入运行循环，同步发送必然超时，必须 PostMessage
    ctl.u.PostMessageW(hwnd, ctl.WM_COMMAND, ctl.CMD['run'], 0)
    print(f'    全速运行中，等待 {seconds:g}s 后自动暂停…')
    time.sleep(seconds)
    ctl.send('pause', hwnd)                  # 全速运行不会自己结束，必须主动暂停
    time.sleep(0.3)
    regs = ctl.status(hwnd)
    print('    暂停后寄存器：')
    for k, v in regs.items():
        print(f'      {k:>4} = {v}')
    return regs


# ---------------------------------------------------------------- 7. 截图
def demo_shot(hwnd, name='demo-main.png'):
    os.makedirs(OUT_DIR, exist_ok=True)
    path = os.path.join(OUT_DIR, name)
    info = ctl.capture_window(hwnd, path)
    print(f'    截图：{info["file"]}  {info["width"]}x{info["height"]}  '
          f'{info["bytes"]} bytes')
    return info['file']


# ---------------------------------------------------------------- 8. 报错演示
def demo_error(hwnd, good_asm):
    """故意给一条不存在的指令，读回行号明细，再恢复正确程序。"""
    bad = os.path.join(OUT_DIR, 'bad-demo.ASM')
    os.makedirs(OUT_DIR, exist_ok=True)
    with open(bad, 'w', encoding='gbk') as f:
        f.write('        org   0\n'
                'start:  nosuchinstr r0,0260h\n'
                '        end\n')
    print(f'    装载错误程序：{os.path.basename(bad)}')
    try:
        ctl.open_file(bad, hwnd)
        ctl.send('load', hwnd)
        fb = ctl.feedback(hwnd)
        print('    信息面板：')
        for line in fb['messages'][-6:]:
            print(f'      信息 | {line}')
        print('    提取到的错误：')
        for line in fb['errors'] or ['(无文本错误，可能弹窗形式)']:
            print(f'      错误 | {line}')
        if fb['error_dialogs']:
            for d in fb['error_dialogs']:
                print(f'      弹窗 | {d["detail"][:120]}')
            ctl.dismiss_dialogs(fb['dialogs'], errors_only=True)
    finally:
        # 恢复正确程序，保证演示结束时现场是好的
        ctl.dismiss_dialogs(errors_only=True)
        ctl.open_file(good_asm, hwnd)
        ctl.send('load', hwnd)
        print('    已恢复正确程序')


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description='CMStudio 全自动演示（约 15 秒）')
    ap.add_argument('--asm', default=os.path.join(HERE, 'demo.ASM'),
                    help='要运行的 ASM 文件，默认 examples/demo.ASM')
    ap.add_argument('--run-seconds', type=float, default=4.0,
                    help='全速运行等待秒数，默认 4')
    ap.add_argument('--pace', type=float, default=0.3,
                    help='按钮连点的间隔秒数，默认 0.3')
    ap.add_argument('--with-error-demo', action='store_true',
                    help='额外演示：加载错误程序并读回报错')
    ap.add_argument('--show', action='store_true', help='结束时打开截图')
    args = ap.parse_args()

    asm = os.path.abspath(args.asm)
    if not os.path.isfile(asm):
        raise SystemExit(f'ASM 不存在：{asm}')

    log('1/7 启动 CMStudio')
    hwnd = ensure_cmstudio()
    ensure_paused(hwnd)

    log('2/7 检查工作方式（微控 + 在线 + 脱机模拟）')
    ensure_mode(hwnd)

    log('3/7 后台打开程序')
    run_asm, staged = stage_asm(asm)
    print(f'    文件：{run_asm}')

    try:
        log('4/7 汇编装载并读取反馈')
        open_and_load(hwnd, run_asm)

        log('5/7 按钮连点：单拍 / 微单步 / 单步')
        demo_clicks(hwnd, args.pace)

        log('6/7 全速运行 → 自动暂停')
        regs = demo_run(hwnd, args.run_seconds)

        if args.with_error_demo:
            log('6.5 报错读取演示')
            demo_error(hwnd, run_asm)
            regs = demo_run(hwnd, args.run_seconds)   # 恢复后再跑一遍

        log('7/7 截图')
        shot = demo_shot(hwnd)

        print('\n=== 结果 ===')
        print(f'  寄存器摘要：{regs_line(regs)}')
        print(f'  IO = {regs.get("IO")}   '
              f'（本例 IOL 低字节 + 55h，IOL 由开关面板决定）')
        print(f'  截图：{shot}')
        print(f'  总耗时：{time.time() - T0:.1f}s')

        if args.show:
            os.startfile(shot)  # noqa: S606  Windows 下用默认程序打开
    finally:
        if staged:
            try:
                os.remove(run_asm)
                print(f'    已清理暂存文件：{run_asm}')
            except OSError as ex:
                print(f'    暂存文件保留（{ex}）：{run_asm}')


if __name__ == '__main__':
    main()
