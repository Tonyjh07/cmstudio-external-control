# cmstudio-external-control

CMStudio（Dais-CMX16+ 计算机组成原理实验模拟器）的**外部自动化控制方案**：
无需公开 API，纯 Win32 消息 + 跨进程读取，实现启动、打开文件、汇编装载、
单步/全速运行、寄存器读取、报错反馈读取与窗口截图，并提供 MCP 服务器封装，
供 AI 客户端（WorkBuddy / Claude 等）直接调用。

> 详细逆向过程与验证记录见 `docs/外部控制方案.md`；
> 上游工作区笔记位于 `E:/计算机组成与系统原理/CMStudio逆向笔记/`。

## 原理速览

- CMStudio 无脚本/COM/网络接口；菜单命令以 `WM_COMMAND` 派发到主窗口
  （类名 `Dais-CMStudio`），命令 ID 通过静态 DFM 解析 + 运行时 `GetMenuItemID` 恢复。
- 寄存器值以子窗口标题（`uPC=... | PC=...`）暴露，可跨进程读取。
- 汇编/运行反馈写入「信息」`TListBox`，`LB_GETTEXT` 可跨进程取回（含错误行明细）。
- 报错弹窗为同进程顶层窗口，`WM_GETTEXT` 可读、`WM_CLOSE` 可关
  （显式排除 `TApplication`，给它发关闭消息会直接退出 CMStudio）。
- 打开文件：`PostMessage(WM_COMMAND, open)` 弹模态对话框 → 定位
  `ComboBoxEx32→ComboBox→Edit` 发 `WM_SETTEXT` → `WM_COMMAND(1, 打开按钮)`，
  全程后台，无需前台/键盘/剪贴板；路径必须反斜杠。
- 截图：`PrintWindow` + GDI DIB，纯标准库写 PNG，窗口被遮挡也能截。

## 目录

```
tools/
  cmstudio_ctl.py      CLI/HTTP 控制器（核心，零第三方依赖）
  cmstudio_mcp.py      MCP 服务器封装（stdio，协议 2024-11-05，17 个工具）
  win_enum.py          窗口/控件枚举
  win_menu_info.py     菜单命令 ID 解析
  win_toolbar.py       工具栏解析
  pe_dfm_controls.py   PE 内嵌 DFM 窗体解析（恢复控件与事件）
  pe_imports.py        PE 导入表分析
docs/
  外部控制方案.md      完整方案：命令 ID 表、格式、坑与实测记录
```

## 快速开始（CLI）

```bash
# 读取寄存器状态
python tools/cmstudio_ctl.py status

# 后台打开 ASM 文件并汇编装载
python tools/cmstudio_ctl.py open --file "E:/.../abc.ASM"
python tools/cmstudio_ctl.py load

# 微单步 40 步并保存轨迹 CSV
python tools/cmstudio_ctl.py trace --steps 40 --cmd ustep --out trace.csv

# 读取信息面板/报错弹窗反馈；关闭报错弹窗
python tools/cmstudio_ctl.py feedback
python tools/cmstudio_ctl.py dismiss

# 窗口截图（主窗口/报错弹窗）
python tools/cmstudio_ctl.py shot --target main --out shot.png

# HTTP 桥（/status /open /cmd/ustep /shot.png ...）
python tools/cmstudio_ctl.py serve --port 8765
```

## 快速开始（MCP）

`~/.workbuddy/mcp.json`（其他 MCP 客户端同理）：

```json
{
  "mcpServers": {
    "cmstudio": {
      "command": "python",
      "args": ["<本仓库路径>/tools/cmstudio_mcp.py"]
    }
  }
}
```

工具两层设计：

| 层级 | 工具 |
|---|---|
| 高级 | `cm_run_program`（一键：打开→汇编→复位→运行→自动暂停→回读寄存器）、`cm_check_asm`、`cm_trace`、`cm_screenshot`（返回图片）、`cm_read_state` |
| 底层 | `cm_open_file` `cm_load` `cm_load_is` `cm_reset` `cm_run` `cm_pause` `cm_step` `cm_send_command` `cm_messages` `cm_dialogs` `cm_dismiss` `cm_list_commands` |

## 已知坑（务必读）

1. `run`（0x0023）会让主线程进入运行循环，`SendMessageTimeout` 必超时——对 `run`
   一律 `PostMessage`；**全速运行不会自己结束**，自动化必须在等待后主动暂停。
2. 程序运行中，模态「打开」对话框弹不出来——打开文件前先暂停。
3. 不要给 `TApplication` / `Dais-CMStudio` 发 `WM_CLOSE`，会直接退出程序。
4. 文件对话框路径必须 Windows 反斜杠，正斜杠报「文件名无效」。
5. `.ASM`/`.IS` 为 GBK 文本；Windows 文件对话框的 shell 错误正文读不到，
   用截图兜底。

## 环境要求

- Windows（Win32 API），Python 3.8+，无第三方依赖
- 适用对象：`CMStudio/CMStudio.exe`（Dais-CMX16+），建议以其自带 `CMX16`
  目录为工作目录启动

## License

[MIT](LICENSE)
