<p align="center"><img src="assets/tokenduck.svg" width="88" alt="TokenDuck logo"></p>
<h1 align="center">TokenDuck 🦆</h1>
<p align="center">AI 额度，一眼就有数。<br>Always-visible AI subscription quotas in your Windows taskbar.</p>
<p align="center"><a href="https://github.com/ShellLayer/tokenduck/releases/latest">下载 Windows 版</a> · <a href="docs/USAGE.md">使用指南</a> · <a href="docs/PRIVACY.md">隐私与账号保护</a> · <a href="README.en.md">English</a></p>

TokenDuck 将 **Codex、Kimi、GLM Coding Plan / ZCode 和 Antigravity** 的额度与重置倒计时常驻显示在 Windows 任务栏上，可统一选择显示剩余或已用。无需点击展开，也没有长期占用任务栏的独立窗口按钮。

<p align="center"><img src="assets/preview.svg" width="700" alt="TokenDuck 显示示意，使用示例数据"></p>

*上图为显示示意，使用示例数据；实际大小、颜色和位置随系统主题、缩放及设置变化。*

## 特点

- **一眼可见**。通常左列为 5 小时额度，右列为周额度。单个窗口或其他组合会标注服务端提供的周期，例如 `2h`、`周` 或 `月`。
- **单列自适应**。每个平台独占一行，单周期占满整行，双周期左右并排。可选一至四家，第四行沿用前三行的宽度。Antigravity 需要主动勾选。
- **图标避让**。任务栏变拥挤时，额度区域会根据测得的按钮位置移动或缩窄。完全没有空隙时暂时让出显示和点击区域，空隙恢复后自动出现。
- **实时预览**。拖动滑块或输入像素值调整显示宽度，勾选“自动”恢复自适应。设置窗口还可预览字号、间距、配色和剩余或已用模式。
- **百分比精度**。整数省略小数部分，非整数保留两位小数，例如 `80%` 和 `85.50%`。微量消耗会显示为 `<0.01%`，对应余量为 `>99.99%`。
- **满额也显示**：Kimi 未使用的有效额度窗口显示 `100%`。
- **连接状态**。重启时核对缓存归属，匹配的上次读数才会置灰显示并标 `*`。换号或旧缓存无法核实时等待新读数。登录被拒后暂停该平台的自动查询。更新本机登录后程序会尝试恢复，也可在“账户与登录”中点“验证连接”。
- **可选配色**。经典配色为 Codex 绿、Kimi 蓝、GLM 紫、AGY 青。设置里可预览经典、海岸、花园、石墨，也可以单独选色。余量降至 25% 时转橙，降至 10% 时转红。
- **右键详情**。Kimi 优先展示月总额度，用尽时标明加油包另计。GLM 显示 5 小时和每周的完整数值与总量。Codex 到期日来自匹配账号的本机官方登录记录，接口提供的 Spark、代码审查等额度单独列出。
- **独立刷新**。各平台独立更新，重置到点或电脑唤醒后主动补查。平台仍返回同一旧周期时，两分钟内最多追加五次复查，遵守登录暂停和限流要求。
- **恢复提醒**。可选 Windows 静音通知，仅在同一来源、同一组额度窗口的连续两次有效读数确认额度从耗尽变为可用时提醒。
- **轻量常驻**：默认无底纹，文字和进度条直接融入任务栏；可调字号、位置和刷新间隔，主额度窗口不出现在 Alt+Tab 中。
- **本地连接**：复用官方客户端的本机登录，或手动添加已有套餐 key；工具自己的凭证使用 Windows 当前用户加密。
- **免安装**：解压即用，不需要另装 Python，不要求管理员权限。

## 下载与运行

1. 前往 [Releases](https://github.com/ShellLayer/tokenduck/releases/latest)，下载 `TokenDuck-版本号-windows.zip`。
2. 解压到固定目录，双击 `TokenDuck.exe`。
3. 首次手动运行会打开“账户与登录”。已有官方登录时，点对应平台的“验证连接”即可查看结果。以后可以从任务栏额度区域的右键菜单进入。

无需安装包。已经运行时，再次双击程序会打开现有实例的账户管理窗口。

当前版本面向 **Windows 11 x64**，界面以中文为主。Windows 10、其他架构、竖向任务栏及多显示器组合尚未完整验证。程序暂未进行代码签名，Windows 可能显示发布者提示；可对照 Release 中的 SHA-256 校验文件核对下载内容。

## 使用

右键打开“显示与刷新设置…”选择监控平台，与托盘的间距最小可设为 0 像素。智能刷新和恢复提醒默认关闭。开启智能刷新后，每个平台的最低余量超过 50% 时，刷新间隔至少为 5 分钟。余量大于 0% 且不超过 20% 时每分钟查询一次，其他情况使用设定间隔。Windows 可能抑制提醒，通知区域图标最多暂留约 12 秒。具体规则见[使用指南](docs/USAGE.md#监控与刷新)。

网络连接默认使用**自动**模式，跟随 Windows 当前代理设置，切换网络后会重新读取额度。也可选择**直连**或**指定代理**。网络暂时中断时，程序保留能确认属于当前连接的上次读数并自动重试。

| 操作 | 效果 |
| --- | --- |
| 右键额度区域 | 查看总额度、套餐、到期和连接异常等补充信息 |
| 右键 → 账户与登录… | 连接、重登或切换账号 |
| 右键 → 显示与刷新设置… | 选择平台、智能刷新和恢复提醒，预览宽度、配色、额度口径、字号与间距 |
| 右键 → 立即刷新 | 手动更新额度，5 秒内重复点击只触发一次 |
| 右键 → 开机启动 / 退出 | 管理常驻运行 |

默认显示**剩余额度**：`100%` 为未使用，`0%` 为已用完。可在右键“显示与刷新设置…”中改为**已用额度**，此时 `0%` 为未使用、`100%` 为已用完。任务栏只保留平台名称，当前口径可在设置和右键详情中查看，进度条同步切换；告警颜色始终由实际余量决定。

窗口周期以服务端返回为准。倒计时最后一分钟显示 `<1m`，时间已到但新额度尚未返回时显示“待刷新”。额度耗尽时，百分比数字也会变红。

GLM 的 5 小时额度动态恢复。恢复时间缺失或明显超出窗口时显示“已满／未用”或“滚动”，缺少可信时间的旧记录显示“待刷新”。右键可查看恢复说明，详见[使用指南](docs/USAGE.md)。

## 支持的订阅

| 服务 | 获取方式 |
| --- | --- |
| Codex / ChatGPT | 复用本机官方登录。在“连接方式”中可查看账单或确认重新登录 |
| Kimi | 优先读取 Kimi 桌面端登录并尝试建立独立会话；支持主动选择浏览器连接或已有 Kimi Code key |
| GLM Coding Plan / ZCode | 读取本机 ZCode 的套餐凭证，或使用已有 BigModel / Z.ai 套餐 key |
| Antigravity / AGY | 通过 Google 签名的官方 CLI 读取 Gemini 模型组，右键查看其他模型组 |

**启用 Antigravity**　先[安装官方 CLI 并登录](https://antigravity.google/docs/cli/)，确认 [`agy usage --json`](https://antigravity.google/docs/cli/commands/usage/) 可用，再到“显示与刷新设置”勾选 Antigravity。AGY 显示 Antigravity 内的 Gemini 模型组额度。Gemini 网页版和 API 计费额度不在本功能范围内。

AGY 常规刷新间隔至少 15 分钟。它由官方 CLI 处理登录和联网，独立于 TokenDuck 的代理设置。TokenDuck 不读取 Google 登录文件、不发送提示词，不持久化 AGY 额度或触发恢复通知。详见[使用指南](docs/USAGE.md#antigravity)。

TokenDuck 不接收账号密码。需要验证时，请在官方客户端或官方网页自行完成。Kimi 绑定账号后不会随浏览器换号而自动切换；导入新账号需主动操作并通过额度验证。浏览器连接默认关闭。

订阅额度接口及本机登录格式可能随供应商更新变化，连接方式存在失效的可能。本项目与 OpenAI、Moonshot AI、智谱、Z.ai 或 Google 没有隶属或官方合作关系。

## 开发

运行时仅使用 Python 标准库。建议使用 Python 3.14 x64，包含 Tkinter；已在 Python 3.14.10 / Windows 11 x64 上验证。

```powershell
python tokenduck.py
python -B -m unittest discover -s tests -v
python tokenduck.py --self-check
./build.ps1
```

离线测试使用合成账号和临时文件，不请求真实账号接口。`--self-check` 检查本机加密、重定向保护、满额显示及窗口样式；详细说明见[开发指南](docs/DEVELOPMENT.md)。

从早期 CodexBar 版本升级时，会原地复用旧数据和自启入口，避免重新导入凭证；新安装默认使用 `%APPDATA%\tokenduck`。[使用指南](docs/USAGE.md)解释了数据位置和卸载方式。

## 参与与许可

欢迎提交 [Issue](https://github.com/ShellLayer/tokenduck/issues) 或 Pull Request。反馈前请阅读[参与说明](CONTRIBUTING.md)，不要上传登录文件、key、Cookie 或完整账号日志。安全问题请参见 [SECURITY.md](SECURITY.md)。

[MIT License](LICENSE)。运行库许可及互操作参考见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
