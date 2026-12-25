# 定时关机预设选项专门设计（任务拆解清单）

> **前置条件**：当前工作目录已具备可运行的桌面组件基础代码，包括定时关机逻辑模块 [shutdown_timer.py](file:///c:/Users/g/Desktop/%E7%BB%84%E4%BB%B6/shutdown_timer.py) 与 PyQt5 极简白色界面 [app.py](file:///c:/Users/g/Desktop/%E7%BB%84%E4%BB%B6/app.py)，且本机已安装 Python 3.12 与 PyQt5。

## 需求

- **R1** — 支持两类实用预设选项：相对延时预设（如 `30分`、`1小时`、`2小时`，从当前时刻起算）与固定时刻预设（如 `23:30`），点击后能一键完成定时关机并刷新倒计时显示。
- **R2** — 保持极简白色风格与紧凑卡片宽度（`276px`），预设按钮采用轻量圆角胶囊样式，不破坏现有“移动热点 / 定时关机 / 开机自启动”三区块的整体排版与自适应高度。
- **R3** — 预设选中状态与自定义时间保持联动：点击预设时同步更新 `HH : MM` 时间框并高亮该预设；手动调整时间或点击“取消”时清除预设高亮，避免状态误导。
- **R4** — 预设列表支持通过 `config.json` 持久化读取与回退默认值，方便日后修改常用时间而无需改动界面代码。
- **R5** — **待确认**：预设点击后是“一键直接生效关机”还是“仅填入时间框再点设定”。*本清单默认采用「点击预设一键直接生效并同步高亮」设计，操作步骤最少；若偏好二次确认，可在小目标 4 中去掉自动调用 `schedule_shutdown` 的一步。*

---

## 指导清单

### 小目标 1 — 确定预设数据结构与默认配置方案

- **对应需求** R1、R4
- **操作步骤**
  1. 在笔记或配置文件设计中定义预设项的数据格式（字典列表），每项包含显示标签 `label`、类型 `kind`（`delay` 表示延时分钟数，`fixed` 表示固定时刻）和数值 `value`。
  2. 确定 4 个适合 `276px` 卡片单行排布的默认预设：`{"label": "30分", "kind": "delay", "value": 30}`、`{"label": "1小时", "kind": "delay", "value": 60}`、`{"label": "2小时", "kind": "delay", "value": 120}`、`{"label": "23:30", "kind": "fixed", "value": "23:30"}`。
  3. 检查 [app.py](file:///c:/Users/g/Desktop/%E7%BB%84%E4%BB%B6/app.py) 中的 `_load_config` 与 `_save_config` 函数，规划在 `config.json` 缺少 `shutdown_presets` 字段时自动回退到上述 4 个默认值。
- [ ] **验收** 列出包含 4 个预设项的 JSON 示例结构，确认每个标签长度在 2~5 个字符内，且 `kind` 仅取 `delay` 或 `fixed`。

---

### 小目标 2 — 在关机模块中增加按分钟延时关机的计算与执行函数

- **对应需求** R1
- **依赖关系** 无前置代码改动，直接基于 [shutdown_timer.py](file:///c:/Users/g/Desktop/%E7%BB%84%E4%BB%B6/shutdown_timer.py) 扩展。
- **操作步骤**
  1. 打开 [shutdown_timer.py](file:///c:/Users/g/Desktop/%E7%BB%84%E4%BB%B6/shutdown_timer.py)，查看现有的 `compute_target_datetime` 与 `schedule_shutdown` 函数（其中用 `shutdown /s /t 秒数` 调用 Windows 原生关机命令）。
  2. 新增纯计算函数 `compute_delay_datetime(minutes: int, now: datetime | None = None) -> datetime`：校验 `minutes > 0`，返回 `current + timedelta(minutes=minutes)`。
  3. 新增执行函数 `schedule_shutdown_after(minutes: int) -> ShutdownResult`：先调用 `_run_shutdown(["/a"])` 清除旧计划（**旧计划清理**指撤销之前未到期的关机倒计时，避免系统报错 `1190` 冲突），再按 `minutes * 60` 秒执行 `shutdown /s /t`，并返回包含 `target_time` 的 `ShutdownResult`。
- [ ] **验收** 在终端运行单行验证命令 `python -c "from datetime import datetime; import shutdown_timer; t = shutdown_timer.compute_delay_datetime(30, datetime(2026,11,28,21,0,0)); assert t == datetime(2026,11,28,21,30,0); print('delay calc OK')"`，看到输出 `delay calc OK` 即算通过。

---

### 小目标 3 — 在展开面板中设计极简白色预设胶囊按钮栏

- **对应需求** R1、R2
- **依赖关系** 需先完成小目标 1（确定预设数量与标签）。
- **操作步骤**
  1. 打开 [app.py](file:///c:/Users/g/Desktop/%E7%BB%84%E4%BB%B6/app.py) 中 `ExpandedPanel._build_content` 的“区块 2：定时关机”区域（`sec_sd`）。
  2. 在时间选择行（`sd_row`）下方、`lbl_shutdown` 提示文字上方，插入一个水平布局 `preset_row`（**胶囊按钮**指左右半圆角、浅底色的紧凑快捷按钮）。
  3. 根据预设列表动态创建 4 个等宽 `QPushButton`，设置属性 `setCheckable(True)`（可切换选中态）与 `objectName = "PresetChip"`，固定高度 `24px`，按钮间距 `6px`。
  4. 在 `ExpandedPanel._apply_styles` 中添加 `QPushButton#PresetChip` 的 **QSS 样式**（Qt 界面样式表，用法类似网页 CSS）：默认浅灰底 `#FFFFFF` + 浅边框 `#E2E8F0` + 灰字 `#475569`；悬停变 `#F1F5F9`；选中态（`:checked`）改为浅蓝底 `#EFF6FF` + 蓝框 `#93C5FD` + 蓝字 `#2563EB`。
- [ ] **验收** 启动面板检查布局：4 个预设按钮在同一行内完整展示、无文字截断、左右对齐卡片内边距，且底部 `未设定定时关机` 与 `开机自启动` 区域均完整可见。

---

### 小目标 4 — 绑定预设点击、时间框同步与状态取消逻辑

- **对应需求** R1、R3、R4、R5
- **依赖关系** 需先完成小目标 2 与小目标 3。
- **操作步骤**
  1. 在 [app.py](file:///c:/Users/g/Desktop/%E7%BB%84%E4%BB%B6/app.py) 的 `DesktopWidgetApp._bind_events` 中，使用 **信号槽**（PyQt 中把按钮点击事件连接到处理函数的机制）把每个预设按钮连接到新方法 `_on_preset_clicked(preset, clicked_btn)`。
  2. 在 `_on_preset_clicked` 中实现单选互斥：遍历所有预设按钮，只保留当前被点击按钮为选中态，其余全部取消选中。
  3. 按预设类型分流执行：
     - 若 `kind == "delay"`：调用 `schedule_shutdown_after(value)`；成功后将 `res.target_time` 的时和分写入 `spin_hour` 与 `spin_min`（写入时临时阻塞输入框信号，防止触发“手动改动清除选中”）。
     - 若 `kind == "fixed"`：解析 `"23:30"` 写入 `spin_hour` 和 `spin_min`，再调用 `schedule_shutdown(hour, minute)`。
  4. 在 `spin_hour.valueChanged`、`spin_min.valueChanged`、`btn_set_sd.clicked` 和 `_on_cancel_shutdown` 中调用辅助方法 `_clear_preset_selection()`，确保用户改用自定义时间或取消关机后不再错误高亮旧预设。
  5. 在 `_load_config` / `_save_config` 中读写 `shutdown_presets`，保证修改 `config.json` 后重启组件即可生效。
- [ ] **验收** 按顺序执行以下操作验证交互（测试后记得点击“取消”撤销关机）：
  1. 点击 `30分`：`30分` 按钮变蓝高亮，`HH : MM` 自动变为当前时间加 30 分钟，提示文字变为 `将在 ... 关机 · 剩余 00:29:xx`，且桌面小圆圈右上角出现琥珀色小圆点。
  2. 点击 `23:30`：`23:30` 按钮变蓝高亮，`30分` 恢复灰白，时间框变为 `23 : 30`。
  3. 手动把分钟微调为 `31` 并点击 `设定`：`23:30` 高亮自动消失。
  4. 点击 `取消`：所有预设高亮消失，提示文字恢复 `未设定定时关机`，右上角琥珀色圆点消失。

---

### 小目标 5 — 编译检查与界面自动化冒烟测试

- **对应需求** R1、R2、R3、R4
- **依赖关系** 需先完成小目标 2、3、4。
- **操作步骤**
  1. 在工作目录终端运行 `python -m py_compile shutdown_timer.py app.py`，确认无语法错误。
  2. 编写一段临时 Python 冒烟脚本（不实际触发关机或测试后立即调用 `cancel_shutdown()`），依次创建 `DesktopWidgetApp`、调用 `expand_panel()`、检查预设按钮数量为 `4` 且全部 `isVisible()`、模拟点击取消并退出窗口。
  3. 清理测试产生的临时 `config.json` 后，双击 [启动桌面组件.vbs](file:///c:/Users/g/Desktop/%E7%BB%84%E4%BB%B6/%E5%90%AF%E5%8A%A8%E6%A1%8C%E9%9D%A2%E7%BB%84%E4%BB%B6.vbs) 在真实桌面观察一次排版效果。
- [ ] **验收** 终端编译命令返回退出码 `0` 无报错；桌面上展开白色卡片后，圆角、间距、字体、按钮高亮与倒计时全部显示正常。

---

## 待确认事项

- **交互方式确认（对应 R5）**：点击预设按钮时，是采用本方案的**「点击即直接设定关机」**（省一步操作），还是改为**「仅把时间填进输入框，仍需手动点设定才生效」**？
- **默认预设组合确认**：当前按 `30分`、`1小时`、`2小时`、`23:30` 四个选项设计，你平时更常用的时间段是哪些（例如是否需要 `15分`、`45分` 或 `00:00`）？
