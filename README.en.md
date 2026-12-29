# TokenDuck 🦆

**Always-visible AI subscription quotas in your Windows taskbar.**

[Download for Windows](https://github.com/ShellLayer/tokenduck/releases/latest) · [中文](README.md)

TokenDuck keeps **Codex, Kimi, GLM Coding Plan / ZCode and Antigravity** quotas and reset countdowns visible together. Choose remaining or used allowance across the taskbar and context menu. No click is needed to reveal quotas. The main widget has no separate taskbar button or Alt+Tab entry.

The default appearance has no separate shaded panel: only provider labels, quota text and progress bars appear over the taskbar. The quota area remains easy to right-click, including the gaps between text.

![Illustrative preview with sample values](assets/preview.svg)

*Illustration with sample data; actual appearance varies with theme, scaling and settings.*

## Get started

1. Download `TokenDuck-VERSION-windows.zip` from [Releases](https://github.com/ShellLayer/tokenduck/releases/latest).
2. Extract it to a permanent folder and run `TokenDuck.exe`. Python and administrator rights are not required.
3. The first manual launch opens **账户与登录** (Accounts & login) when there are no previous quota readings. Choose **验证连接** next to a provider to check its subscription. You can reopen the window from the taskbar context menu.

The current UI is primarily Chinese. Tested on **Windows 11 x64**. Windows 10, other architectures, vertical taskbars and multi-monitor combinations have not been fully validated. Binaries are currently unsigned; SHA-256 checksums are provided with each release.

No installer is needed. Running the executable again opens the existing instance's account manager. The meter is a native child of the taskbar and stays with it when the taskbar is raised.

Right-click the taskbar widget to see subscription details, with Kimi monthly totals first, followed by plans, expiry and connection issues. The widget has no hover popup or left-click action. The same menu provides manual refresh, account, display and startup settings.

In **显示与刷新设置…** (Display & refresh), choose one to four providers. Each gets one row with one full-width window or two side-by-side percentages and clocks. Antigravity is opt-in. The fourth row fits within the existing width. Disabling a provider hides its row and menu details and stops quota checks. Saved logins are retained.

Two optional settings are off by default.

- **智能刷新** (Smart refresh) uses each provider's lowest remaining subscription allowance. Above 50%, it waits at least five minutes, keeping longer intervals. With more than 0% and at most 20% remaining, it checks every minute. Otherwise it uses your configured interval.
- **额度耗尽后恢复时提醒** (Recovery alerts) requests a silent Windows notification only when two consecutive fresh readings from the same source and quota windows confirm a change from exhausted to available. Windows may suppress it. A temporary notification area icon may appear for up to about 12 seconds.

TokenDuck rechecks after wake or a known reset. If a successful read still reports the same expired window, it can check again up to five times within two minutes of the reset. Login pauses and server retry deadlines take precedence. Repeated manual refresh clicks within five seconds trigger only one check.

The default is **remaining** allowance. Choose **剩余额度** (remaining) or **已用额度** (used) in **显示与刷新设置…**. Percentages, bar fill and convertible counts change together. Unused Kimi windows show `100%` remaining or `0%` used. A muted reading marked `*` is the last known value.

At startup, TokenDuck verifies each cached reading against the local account and workspace or credential source. If these differ or cannot be verified, the meter waits for fresh data. This also applies to older caches without a protected ownership record. Windows DPAPI protects that record. The quota figures themselves remain readable on disk.

The account window distinguishes temporary failures, rate limiting and connections that need authentication. After a login rejection, automatic checks pause for that provider. TokenDuck retries when it detects a change to local login files. You can also choose **验证连接** to verify manually. Use **连接方式** (connection methods) to manage sign-in and keys.

Choose Auto, C (smaller numerals), D (colored provider labels) or E (filled bars) in display settings. Auto uses available row height. A manual selection stays in place across refreshes and restarts. Preview Vivid, Classic, Coast, Garden or Slate in light or dark mode, or customize individual colors. Low-quota warnings use a palette-specific accent at 25% remaining and red at 10%.

The standard two columns show 5-hour and weekly quotas. The meter displays percentages and countdowns without period prefixes. Right-click to check the periods. A red percentage remains visible when a bar runs empty. Tiny readings that would round to zero show as `<0.01%`, with `>99.99%` in the opposite mode. Display settings preview the shared layout with sample readings at the current taskbar height.

Adjust **显示宽度** with the slider or a pixel value. Select **自动** to restore automatic sizing. Narrow layouts prioritize percentages and shorten or omit countdowns. Right-click for detailed readings and times.

TokenDuck uses Windows UI Automation to measure taskbar controls in the background. It moves or narrows to avoid measured buttons and waits for two matching measurements before expanding back to the preferred layout. With no free gap it temporarily releases the display and click area. The meter returns when space opens up. If measurement fails, it reuses the last valid button positions for the same taskbar or falls back to the tray boundary.

Whole percentages appear as `80%`, fractional percentages as `85.50%`. GLM uses counts to calculate percentages when available. If the reported integer counts add up to exactly one credit below the total, TokenDuck keeps the reported balance and displays total minus remaining as used, marked **折算** (derived). The cache retains the original counts.

Kimi monthly percentages and counts follow the selected remaining/used mode. Code usage is part of the monthly total. Counters from a different reset cycle are excluded. The Kimi label turns red when the current monthly allowance runs out, even if a shorter window still has capacity. Add-on credits are separate.

Codex expiry comes from the matching account, user and plan in the official local login snapshot. When the date is missing or out of date, the menu offers a link to ChatGPT billing settings. Extra limits such as Spark and code review appear in the menu when reported and do not affect the main allowance.

GLM's 5-hour quota recovers dynamically. TokenDuck ignores unrelated limits. When the next recovery time is missing or implausibly far ahead, the taskbar shows **已满** (full), **未用** (unused in used mode), or **滚动** (rolling recovery). Stale readings without a reliable time show **待刷新**.

## Account connections

Open **显示与刷新设置…** to choose a network mode. The default **自动** follows Windows proxy settings and ignores inherited proxy environment variables. **直连** connects directly. **指定代理** uses an HTTP CONNECT proxy such as `127.0.0.1:7890`. Network changes trigger a refresh. Temporary failures retry with increasing delays of up to one minute.

| Service | Connection |
| --- | --- |
| Codex / ChatGPT | Verify the local session, view billing in the browser, or confirm official sign-in. Signing in again can interrupt active Codex sessions. |
| Kimi | Prefer the desktop login and attempt to create an independent session; optional browser connection or an existing Kimi Code key |
| GLM Coding Plan / ZCode | Read local ZCode plan credentials or use an existing BigModel / Z.ai plan key |
| Antigravity / AGY | [Install and sign in to the official CLI](https://antigravity.google/docs/cli/), then enable Antigravity in display settings. |

AGY reads [`agy usage --json`](https://antigravity.google/docs/cli/commands/usage/) from the Google-signed executable in `%LOCALAPPDATA%\agy\bin`. The taskbar shows the Antigravity Gemini group. Right-click for Claude/GPT when available. Gemini Apps and API billing are separate. Normal polling is at least 15 minutes apart. CLI networking, authentication and quotas are managed by Google. TokenDuck does not import Google credentials, send prompts, persist AGY readings or send recovery notifications for this provider. After a login rejection, sign in through the CLI and choose **验证连接**.

TokenDuck does not collect passwords or add a telemetry backend. Its own saved credentials are encrypted with Windows current-user DPAPI. It does not refresh the official Codex client's tokens or consume a borrowed Kimi refresh token. Browser import is disabled by default. Switching a bound Kimi account requires an explicit action and successful quota validation. See [privacy details](docs/PRIVACY.md) (Chinese).

This project is independent of the providers. Quota endpoints and local client formats may change. Subscription quotas are not API billing balances or universal token counts.

## Develop

Runtime dependencies are Python's standard library, including Tkinter. Python 3.14 x64 is recommended; development was validated with Python 3.14.10.

```powershell
python tokenduck.py
python -B -m unittest discover -s tests -v
python tokenduck.py --self-check
./build.ps1
```

Tests use synthetic accounts and temporary files. The build script outputs the executable, portable ZIP, checksums and license texts. See [development notes](docs/DEVELOPMENT.md).

Existing pre-TokenDuck users keep their previous data directory and startup entry; fresh installs use `%APPDATA%\tokenduck`. No credential copy is needed during the rename.

[Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [MIT License](LICENSE) · [Third-party notices](THIRD_PARTY_NOTICES.md)
