# cmstudio-external-control

CMStudio（Dais-CMX16+ 计算机组成原理实验模拟器）的**外部自动化控制方案**：
无需公开 API，纯 Win32 消息 + 跨进程读取，实现启动、打开文件、汇编装载、
单步/全速运行、寄存器读取、报错反馈读取与窗口截图，并提供 MCP 服务器封装，
供 AI 客户端（WorkBuddy / Claude 等）直接调用。

> 详细逆向过程与验证记录见 `docs/外部控制方案.md`；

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
  cmstudio_mcp.py      MCP 服务器封装（stdio，协议 2024-11-05，27 个工具）
  cmstudio_mem.py      RAM 缓冲区动态定位 + 后台写内存（WriteProcessMemory）
  find_ram_buffer.py   差分法定位 RAM 物理地址（逆向工具）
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

# 源程序没有 #LOAD / 找不到 IS 时，先经菜单调入指令系统/微程序
python tools/cmstudio_ctl.py load-is --is-path "E:/.../kc16.IS"

# 微单步 40 步并保存轨迹 CSV
python tools/cmstudio_ctl.py trace --steps 40 --cmd ustep --out trace.csv

# 读取信息面板/报错弹窗反馈；关闭报错弹窗
python tools/cmstudio_ctl.py feedback
python tools/cmstudio_ctl.py dismiss

# 窗口截图（主窗口/报错弹窗）
python tools/cmstudio_ctl.py shot --target main --out shot.png

# HTTP 桥（/status /open /load-is /cmd/ustep /shot.png ...）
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
| 高级 | `cm_run_program`（一键：校验模式→打开→汇编→复位→运行→自动暂停→回读寄存器）、`cm_patch_and_run`（一键：打开→汇编→写RAM→单步→回读，专治 `#SET RAM` 只认第一行）、`cm_check_asm`、`cm_trace`、`cm_screenshot`（返回图片）、`cm_read_state`、`cm_get_mode`、`cm_set_mode`、`cm_set_offline`、`cm_ensure_mode` |
| 内存 | `cm_locate_ram`（差分探针定位 RAM 锚点）、`cm_setmem`（后台写任意 RAM 单元，无需焦点） |
| IO/寄存器 | `cm_setio`（写 I/O 输入开关）、`cm_setreg`（写任意寄存器面板）、`cm_run_io`（一键：装载→在每条 IN 取指拍送值→跑完报告） |
| 底层 | `cm_open_file` `cm_load` `cm_load_is` `cm_reset` `cm_run` `cm_pause` `cm_step` `cm_send_command` `cm_messages` `cm_dialogs` `cm_dismiss` `cm_list_commands` |

### 运行时写 IO 输入开关 / 寄存器面板

主窗口里 `IO=XXXX`、`AX=XXXX`、`PC=XXXX` 等面板**都可点击弹出输入框直接改值**
（`TdlgInputBox`，标题如 "I/O准双向口" / "PC程序计数器"）。
底层用 `PostMessage` 发鼠标消息（`SendMessage` 会被模态框阻塞），输入框写 16 进制文本。

```bash
# CLI：写一值到 IO 输入开关，供 IN R0,IOL 读取
python tools/cmstudio_ctl.py setio --value 93
# 写任意寄存器面板（写前先 reset/pause，避免被微指令覆盖）
python tools/cmstudio_ctl.py setreg --name PC --value 0050
# 一键：装载程序 → 在每条 IN 取指拍自动送值 → 跑完（实验四任务一 IO 输入版）
python tools/cmstudio_ctl.py run-io --file "E:/.../abc1.ASM" --inputs 93,06
# -> {"IO":"9906","IOH":"99"}  高字节 99 = 93+06
```

```python
# MCP
cm_setio(value="93")
cm_setreg(name="PC", value="0050")
cm_run_io(asm_path="E:/.../abc1.ASM", values=["93", "06"])
```

**IN 输入时机（关键）**：`IN R0,IOL` 在取指拍 `uPC=0001`（IR→2020）之后、执行拍 `uPC=0640`
才采样 IOL，`run-io` 已自动处理这个时序。手动单步时须在两拍之间写入。

### 指定指令系统/微程序（`.IS`）

源程序没有 `#LOAD`，或 `#LOAD "xxx.IS"` 的相对路径在 CMStudio 工作目录下找不到时，
不必把 `.IS` 复制进 `CMX16`；可以走菜单 **文件(F) → 调入指令系统/微程序**，
在原生「打开」选择器里直接指定绝对路径。底层是 `WM_COMMAND 0x0008` +
标准 `#32770` 对话框自动填文件名，全程后台，无需键盘/前台。

```bash
# 单独调入 IS
python tools/cmstudio_ctl.py load-is --is-path "E:/.../kc16.IS"

# run-io 指定 IS：先调入 IS，再打开/汇编 ASM
python tools/cmstudio_ctl.py run-io \
  --file "E:/.../abc1.ASM" --is-path "E:/.../MXJ2.IS" --inputs 93,06
```

```python
# MCP：底层工具
cm_load_is(is_path="E:/.../kc16.IS")

# MCP：高级工具直接带 is_path（先调入 IS，再打开/汇编）
cm_run_program(asm_path="E:/.../abc1.ASM", is_path="E:/.../MXJ2.IS")
cm_check_asm(asm_path="E:/.../abc1.ASM", is_path="E:/.../MXJ2.IS")
cm_run_io(asm_path="E:/.../abc1.ASM", is_path="E:/.../MXJ2.IS", values=["93", "06"])
```

HTTP：`GET /load-is?path=<IS绝对路径>`。

**关键坑：先调入的 IS 会被源程序里的 `#LOAD` 覆盖。** 实测在菜单调入有效
`MXJ2.IS` 后，再打开一个写着 `#LOAD "NO_SUCH.IS"` 的程序，汇编仍然失败。
因此 `run-io` / `cm_run_program` / `cm_check_asm` / `cm_run_io` 带 `is_path` 时，
会额外把 ASM 临时复制到 `.IS` 所在目录，并把 `#LOAD` 改写/补成该 IS 的文件名，
确保汇编阶段用的就是指定 IS；临时文件在装载后自动清理。单独用 `cm_load_is`
只负责菜单调入，不会改写后续的源程序。

### 后台写 RAM（绕过 `#SET RAM` 只认第一行的坑）

CMStudio 源文件里写多行 `#SET RAM` 时，**只有第一行生效**，后面几行被静默忽略
（已逆向确认：`#SET RAM` 不进 TASM 中间文件，由 CMStudio 自己解析且只处理第一条）。
对策是在 `load` 之后用 `WriteProcessMemory` 直接补写缺失的单元，全程后台、无需焦点：

```bash
# CLI：探针自动定位 RAM 锚点 -> 重载正式程序 -> 写 0018h=9300h
python tools/cmstudio_ctl.py setmem --after-file "E:/.../abc1.ASM" --write 18h=9300h
```

```python
# MCP：一键打开+装载+补写+跑24拍
cm_patch_and_run(asm_path="E:/.../abc1.ASM",
                 writes=[{"addr": "18h", "value": "9300h"}], steps=24)
# -> IO=99FF（生日06 + 学号93）
```

原理：RAM 是 32 位进程堆上的字节数组，逻辑地址 N 对应物理 `锚点 + N`。
锚点每次启动都会变，故用**差分探针**（先后装入 `0018h=9300h` 和 `4400h` 两个探针程序，
全进程唯一变化字节即 `0018h` 物理地址）动态定位，不依赖硬编码地址。
`cm_locate_ram` 返回的 `cell_addr_18` 可传给 `cm_setmem`/`cm_patch_and_run` 的 `anchor` 复用。

## 已知坑（务必读）

1. `run`（0x0023）会让主线程进入运行循环，`SendMessageTimeout` 必超时——对 `run`
   一律 `PostMessage`；**全速运行不会自己结束**，自动化必须在等待后主动暂停。
2. 程序运行中，模态「打开」对话框弹不出来——打开文件前先暂停。
3. 不要给 `TApplication` / `Dais-CMStudio` 发 `WM_CLOSE`，会直接退出程序。
4. 文件对话框路径必须 Windows 反斜杠，正斜杠报「文件名无效」。
5. `.ASM`/`.IS` 为 GBK 文本；Windows 文件对话框的 shell 错误正文读不到，
   用截图兜底。
6. `#LOAD "xxx.IS"` 按**源文件所在目录**解析（不是工作目录）。ASM 放在别处会报
   「用当前的指令系统/微程序无法进行汇编」——把 IS 一起放过去，或先把 ASM 暂存到
   `CMX16`（`examples/demo_auto_run.py` 就是这么做的）。
7. `.ASM` 若存成 UTF-8，CMStudio 编辑器里的中文注释会乱码（它按 GBK 读），
   写文件时要用 GBK。
8. 截图黑边：CMStudio 是 DPI-unaware 程序，高缩放（125%/150%）下窗口物理尺寸和它的
   GDI 表面尺寸不一致，`PrintWindow` 只能画到逻辑尺寸。控制器会按 `系统DPI/96` 折算
   缓冲区，输出图不含黑边；图像尺寸会小于窗口物理尺寸是这个原因，不是截漏了。
9. **多行 `#SET RAM` 只有第一行生效**：CMStudio 自己解析 `#SET RAM`（不进 TASM），
   只处理第一条，后续行静默忽略——这就是为什么"生日+学号"两个预置值只有一个生效。
   用 `cm_setmem` / `cm_patch_and_run` 在 `load` 后补写，或用带立即数指令的模型机
   （如 MXJ_DJ 的 `MOV CL,*`）。单层纯结构搜索定位 RAM 不可靠（大量全零区），
   必须用差分探针；RAM 物理地址每次启动都不同，不要硬编码。

## 踩坑清单（按现象 → 原因 → 处理）

### A. 运行与控制

| 现象 | 原因 | 处理 |
|---|---|---|
| `WM_COMMAND 0x0023 timed out` | `run` 进入全速运行循环，主线程不再泵消息，同步发送永远等不到返回 | 对 `run` 用 `PostMessageW`，其余命令才用 `SendMessageTimeoutW` |
| 全速运行「停不下来」 | CMStudio 无自动停机（HALT 除外），必须人工/程序暂停 | 运行后等 `wait_seconds` 再发 `pause`；`cm_run_program` 已内置 |
| 运行中「打开」菜单没反应 | 模态文件对话框需要消息泵，运行循环占用主线程 | 打开前先 `pause`（`_ensure_paused`） |
| 汇编后行为仍是旧程序 | CMStudio 缓存当前 `.IS`/工程 | 重新 `open` 或重启；改完 `.IS` 必须重新装载 |
| 汇编报「用当前的指令系统/微程序无法进行汇编」 | `#LOAD "xxx.IS"` 按**源文件目录**解析；源程序里的 `#LOAD` 在汇编阶段会覆盖先前菜单调入的 IS | 用 `run-io --is-path` / `cm_check_asm(is_path=...)` 等高级入口（自动临时副本改写 `#LOAD`）；或把 IS 放到 ASM 同目录再打开 |
| 汇编报 `unrecognized instruction` 且注释是乱码 | ASM 存成了 UTF-8，CMStudio 按 GBK 读 | 源文件保存为 GBK |

### B. Delphi 对话框（最坑的一类）

这些坑在 `TdlgConfigBox`（设置工作方式）/ `TdlgCommBox`（搜索通信端口）上全部实测：

| 现象 | 原因 | 处理 |
|---|---|---|
| 按 `#32770` 找不到设置对话框 | Delphi 窗体类名就是 `TdlgConfigBox` / `TdlgCommBox`，不是标准对话框类 | 按真实类名枚举同 PID 顶层窗口 |
| 能读到控件但 `BM_CLICK` 无效 | 控件是 Delphi 自绘的 `TGroupButton`，不处理 `BM_CLICK` | 发 `WM_LBUTTONDOWN` + `WM_LBUTTONUP`，坐标取控件客户区中心 |
| 点「确定/取消」没反应，窗口也不关 | 父对话框被上层模态框压住时会 `enabled=0`；必须先关子框 | 用 `IsWindowEnabled` 判断，先关最上层弹窗 |
| 明明关了对话框，`IsWindow` 仍为真 | Delphi 复用窗体，关闭只是 `ShowWindow(SW_HIDE)` | 一律用 `IsWindowVisible` 判断开关，不能用 `IsWindow` |
| 弹出 `Cannot make a visible window modal.` | 已有一个模态框打开时又去开另一个 | 开新框前先关掉现有框（`_form` 先清理） |
| 关掉最后一个对话框后主窗口消失 | 主窗体被隐藏（偶发），进程仍在 | `find_main` 自动 `ShowWindow(SW_SHOW)` 恢复 |
| 用 `FindWindowEx` 按中文文本找不到按钮 | 文本匹配对自绘按钮不可靠 | 枚举子控件后在 Python 侧按文本包含匹配 |

### C. 模式（模拟 / 微控）

| 现象 | 原因 | 处理 |
|---|---|---|
| 程序能汇编但不按微程序跑 | 方式字不是「微程序控制」 | `ensure_mode` / `cm_ensure_mode` 自动切到微程序控制 |
| 提示联机失败/需要实验箱 | 通信方式是「硬件联机调试」 | 切「软件脱机模拟」（无硬件也能跑） |
| 「通信端口」单选组两个都没选中，但状态显示脱机 | 脱机时该组不置选中，只用 `TPanel` 状态文本表达 | 以状态面板文本含「脱机」判断，不要看单选状态 |

### D. 读取与截图

| 现象 | 原因 | 处理 |
|---|---|---|
| 把「语法错误: 0」当成错误 | 它是成功计数，不是报错 | `is_error_line` 对计数 0 直接排除；N>0 时再补「行号…」明细 |
| 文件对话框报错读不到正文 | shell 错误框只有「确定」按钮，文本不可读 | `shot --target error` 截图兜底 |
| `BitBlt` 截到黑屏/被遮挡内容 | 屏幕拷贝受遮挡影响 | 用 `PrintWindow`（`PW_RENDERFULLCONTENT`），失败再退回 `BitBlt` |
| 截图右侧/底部有大片黑边，内容只占左上角 80% | CMStudio 是 **DPI-unaware** 程序：125% 缩放下物理窗口 1024×731，但它内部 GDI 表面只有 819×585，`PrintWindow` 抓到的是后者；按物理矩形开缓冲区就多出黑边 | `render_scale()` 按 `系统DPI/96` 折算缓冲区尺寸（再兜一层 `_trim_padding`）；日志会回显 `scale: 1.25` 与 `window_size` |

## 模拟与微控模式（本课程设计的要求）

课程设计模型机要求 **「微控（微程序控制）+ 在线 + 软件脱机模拟」**：

- 连接方式 = **在线**（控制器与部件已建立主从控制关系，不需要搭接）
- 方式字 = **微程序控制**（由微程序存储器 CM 产生 24 位微控制位，而不是手动开关/组合逻辑）
- 通信端口 = **软件脱机模拟**（不用实验箱）

读取与切换：

```bash
# 读取当前模式（方式字/连接方式/产品型号/模型机结构 + 通信状态）
python tools/cmstudio_ctl.py mode

# 切到微程序控制（其余分组保持不变）
python tools/cmstudio_ctl.py setmode --set "方式字=微程序控制" --set "连接方式=在线"

# 切到软件脱机模拟
python tools/cmstudio_ctl.py offline

# 一键确保：微控 + 在线 + 脱机（已符合则不动）
python tools/cmstudio_ctl.py ensure-mode
```

MCP 对应工具：`cm_get_mode` / `cm_set_mode` / `cm_set_offline` / `cm_ensure_mode`；
`cm_run_program` 默认带 `ensure_mode=true`，运行前自动校验，不匹配才切换，并在
返回的 `mode_check` 里说明改了什么。

> 注意：切换方式字会重新加载工作方式，可能复位现场；切换后请重新 `load` 再运行。

## 示例：全自动跑一段程序（约 15 秒）

`examples/demo_auto_run.py` 是一份可直接运行的完整示例，全程后台消息，
不抢前台、不模拟键盘：

```bash
python examples/demo_auto_run.py                     # 默认跑 examples/demo.ASM
python examples/demo_auto_run.py --run-seconds 5 --show
python examples/demo_auto_run.py --with-error-demo   # 额外演示报错读取
```

它按顺序演示：

| 步骤 | 调用的函数 | 说明 |
|---|---|---|
| 1 | `find_main()` + 自动启动 | CMStudio 没开就以 `CMX16` 为工作目录拉起 |
| 2 | `read_config()` / `read_comm()` / `ensure_mode()` | 确保微程序控制 + 在线 + 软件脱机模拟 |
| 3 | `open_file()` | 后台打开 ASM（暂存到 CMX16，见下方坑 6） |
| 4 | `send('load')` + `feedback()` | 汇编装载并读「信息」面板错误明细 |
| 5 | `send('tick'/'ustep'/'pstep')` + `status()` | **按钮连点**：单拍 ×3 → 微单步 ×3 → 单步 ×3，每次回读寄存器 |
| 6 | `PostMessage(run)` → 等待 → `send('pause')` | 全速运行 4s 后自动暂停并打印全部寄存器 |
| 7 | `capture_window()` | PrintWindow 截图存 `examples/output/demo-main.png` |
| 8 | `feedback()` + `dismiss_dialogs()` | 可选：装载错误程序，读回「行号…」明细后恢复 |

实测总耗时 13.3s（默认参数），加 `--with-error-demo` 约 20s。

`examples/demo.ASM` 用 MXJ2 基础指令，功能是 `R0 = IOL + [0260h]`（= IOL 低字节 + 55h），
结果存 `0261h` 并输出到 IOH。文件为 **GBK 编码**（CMStudio 只认 GBK，UTF-8 中文注释会乱码）。

## 环境要求

- Windows（Win32 API），Python 3.8+，无第三方依赖
- 适用对象：`CMStudio/CMStudio.exe`（Dais-CMX16+），建议以其自带 `CMX16`
  目录为工作目录启动

## License

[MIT](LICENSE)
