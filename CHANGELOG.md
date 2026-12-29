# Changelog

## 0.11.0 — 2026-12-30

- Choose compact, color-coded or filled progress bars with a live preview, or let the available row height select a style. Four-row line styles now leave a bottom margin and use a two-pixel bar at 48 px.
- Add a vivid palette with an orange Antigravity bar and contrasting low-quota alerts.
- Remove period prefixes from the taskbar and its width calculation. The right-click menu identifies the quota windows. Switching styles keeps the same minimum width and does not reset polling or account state.
- Keep stale-reading hints above filled bars and adjust text contrast across filled and empty regions.

## 0.10.0 — 2026-12-30

- Add optional Antigravity support through the Google-signed Windows CLI and its documented `agy usage --json` command. The taskbar shows Gemini limits, with additional Claude/GPT limits in the right-click menu when available.
- Fit one to four providers into a single column. The fourth row uses the existing three-row width, including single-window rows and dual countdowns. Existing selections and custom colors are preserved.
- Keep AGY readings in memory, with independent polling, timeout and retry handling. TokenDuck never imports Google credentials or triggers a Google sign-in.

## 0.9.0 — 2026-12-29

- Use Windows UI Automation to find gaps between taskbar buttons. The meter moves or narrows when crowded and gives up its click area when no gap remains. It returns automatically as space opens up.
- Check each cached reading against its current account or credential source before displaying it at startup. Older caches without a matching protected record stay hidden until a fresh reading arrives.
- If a provider still reports the same expired quota window after a scheduled reset, retry up to five times within two minutes. Stop on a new period, connection change or error.

## 0.8.1 — 2026-12-29

- Adjust the taskbar meter width using a slider or pixel entry with live preview. Automatic sizing remains the default. Narrow layouts preserve percentages and provide detailed reset times in the right-click menu.
- Match preview columns to available quota periods and cap the meter at the tray boundary. Restore the preferred width when space returns.

## 0.8.0 — 2026-12-28

- Choose one to three providers for the taskbar and menu. All three are enabled by default. Disabling a provider stops quota checks and keeps its login. The widget now handles taskbar rebuilds more reliably and prevents negative tray spacing.
- Add optional smart refresh based on each provider's lowest remaining allowance. Recheck after wake or a known reset and ignore repeated manual refreshes for five seconds.
- Add optional silent Windows notifications when consecutive fresh readings from the same source and quota windows confirm recovery from exhaustion. Both new options default to off.
- Pause automatic checks after a rejected login. Retry when local login files change or the user verifies the connection. Provider retry deadlines still apply.
- Show additional Codex limits such as Spark and code review in the context menu, separate from the main allowance.
- Flag exhausted Kimi monthly subscriptions even when shorter windows have room. Keep counters from different reset cycles separate.
- Filter unrelated GLM limits and ignore implausible 5-hour recovery times in countdowns and scheduled checks.

## 0.7.2 — 2026-12-28

- Show nonstandard quota periods using their reported durations, align countdowns between the taskbar and menu, and distinguish tiny readings from exactly zero or full capacity.
- Skip redundant layout work when the clock text is unchanged. Fixed a settings preview callback that could run while its controls were being destroyed.
- Honor provider retry deadlines, suppress duplicate queued reads after authentication or rate-limit failures and tolerate transient Windows proxy probe failures.
- Keep GLM quota polling live while reusing plan details for up to 15 minutes. Ignore old Codex replies if the official account changes during a request, and recheck local identity after interrupted sign-in.

## 0.7.1 — 2026-12-27

- When a matched Codex login record has no current subscription date, offer a ChatGPT billing shortcut in the taskbar menu and account manager.
- Allow explicit Codex sign-in even with an existing login record. Warn about active sessions and default to cancel. Checking quota and opening billing do not start a new login.

## 0.7.0 — 2026-12-26

- Added automatic Windows proxy selection, direct connections and an explicit HTTP CONNECT proxy. Automatic mode is the default for upgrades and fresh installs. Inherited proxy environment variables no longer determine the route.
- Detect changes in local network addresses and Windows proxy configuration. Retry temporarily unavailable providers after 5 to 60 seconds while keeping the last readings visible. Authentication failures and rate limits stay on the normal refresh schedule.

## 0.6.2 — 2026-12-24

- Show two decimal places for fractional percentages across the taskbar, preview and context menu. Reserve text width to keep columns stable as readings change.
- Calculate GLM percentages from available counts. When integer counts fall exactly one credit short of the total, preserve the reported balance and label the complementary used count as derived. Keep the raw counts in the cache.

## 0.6.1 — 2026-12-24

- Match Kimi's subscription page when choosing the monthly reset for an active monthly membership. Keep the billing lookup separate from quota polling and session recovery.
- Retain fractional Kimi usage through parsing and caching. Support additional Kimi Code response spellings and preserve the existing taskbar and menu formats.
- Cover billing lookup failures, account and cycle transitions, and GLM responses with independently reported used and remaining counts.

## 0.6.0 — 2026-12-12

- Labeled single and unusual quota windows, kept progress bars visible at larger font sizes and made depleted percentages visible in red. Added a live settings preview using sample data and the taskbar layout.
- Reduced repeated text in the context menu while retaining GLM counts, Kimi monthly totals and subscription dates. Moved login options into provider menus and separated operation feedback from current account status.
- Added cancellation for first-time Codex login and protected existing official login records from a second CLI login. Added explicit GLM key destination selection when the site is unknown.
- Coordinated refreshes per provider, validated cache records independently and cleared old quota data before changing connections. Added a one-time check at a known reset time.
- Skipped unchanged native repaints, reserved space for the stale mark and isolated startup errors from subscription status.

## 0.5.1 — 2026-12-01

- Distinguish authentication failures, rate limits and temporary quota-read failures in the account manager. Retain the last failure category and time locally after recovery.
- Give eligible read-only quota GETs one bounded retry on a transient connection or gateway failure. Leave authentication operations and rate-limited responses to their own recovery paths.
- Recheck a partially written Codex login record and handle an official same-account token change during a request. Preserve the Kimi session on ambiguous renewal errors or quota denial after successful renewal. Keep GLM network and service failures attached to the selected source.

## 0.5.0 — 2026-11-30

- Added per-provider connection checks with inline progress, retry feedback and the last successful read. First manual launches without previous quota readings open the account manager. Background startup stays silent.
- The official Codex login checks its quota on completion. Kimi account switching and manual keys validate the candidate before saving. A failed GLM manual key reports the error for that connection.
- Added Classic, Coast, Garden and Slate progress palettes and individual provider color pickers. Settings preview the inks against the taskbar background. Saved schemes follow light and dark themes and retain orange and red low-quota alerts.

## 0.4.2 — 2026-11-14

- Removed the separate rounded shading from the default taskbar appearance. Provider labels, quota text and progress bars now appear directly over the taskbar; updated the illustration to match.
- Kept the full quota area available for right-click through a nearly invisible, passive input child beneath the color-keyed display, including gaps between glyphs and bars. Both children share taskbar placement and recreation cleanup.
- Extended native checks to verify an unchanged blank background pixel, input targeting without shading and visibility across taskbar raises. Kept the existing menu, dialog and exact-quota checks.

## 0.4.1 — 2026-11-14

- Restored GLM / ZCode 5-hour and weekly quota counts in the context menu, alongside percentages and plan details. Counts show complete values with thousands separators and follow remaining/used mode.
- Preserved explicit monitor usage counts and derive missing remaining/used counts only from exact totals and the other count, never from rounded percentages. GLM monthly fallback counts also use full values.
- Added exact-count regressions and packaged self-check coverage, plus a visible settings/accounts interaction check spanning timers, background updates, selection and saving. The check also exercises startup before the taskbar becomes available.

## 0.4.0 — 2026-11-14

- Replaced the independent topmost quota window with a native layered child created directly inside the Windows taskbar. Raising the taskbar now raises the meter with it, without a hide-and-recover cycle.
- Removed the production WinEvent stacking listener and 50 ms recovery poll. Native painting uses a committed GDI snapshot and double buffering; native callbacks never enter Tk/Tcl.
- Routed background request completions through a main-thread queue. Kept the transparent Tk control engine alive when the native display is recreated after host loss.
- Running the portable executable again opens the existing instance's account manager; automatic startup remains silent. Added startup error reporting and fatal-exit stack logging.
- Added native parent/visibility, display recreation, UI-thread dispatch and stress checks while preserving quota parsing, account encryption, menu stability and provider colors.

## 0.3.10 — 2026-11-14

- This release was moved to prerelease after local abnormal exits were observed; use 0.4.0 or later.
- Reduced the roughly one-second disappearance after taskbar clicks: Windows raised the taskbar above the still-visible widget, which previously waited for the next one-second anchor tick.
- Added passive, conditional stacking recovery from foreground/taskbar activity, with a lightweight 50 ms fallback for silent reorders. Recovery never activates the widget, changes its geometry or fetches quotas.
- Preserved interaction guards and the native-menu font-layout fix; event hooks and pending checks are released on exit.
- Added native recovery timing and foreground-preservation checks, including the fallback path without activation events.

## 0.3.9 — 2026-11-13

- Fixed the reproduced native-menu flicker: periodic taskbar font changes caused the posted Windows menu to repeatedly collapse and resize. Pause all painting during interaction, cache font layout, and apply pending updates after closing.
- Added a real posted-menu regression across timer and data-refresh callbacks, using native window events without screen capture.
- Restored distinct Codex green, Kimi blue and GLM purple progress bars matching the repository illustration, with darker light-theme variants, orange at 25% remaining and red at 10% remaining.
- Removed remaining/used suffixes from taskbar provider names; the selected mode stays visible in settings and subscription details.

## 0.3.8 — 2026-11-13

- Stopped repeated taskbar lifts and geometry changes from competing with menus, popdowns and settings dialogs; removed delayed post-click raises.
- Replaced the quota-display dropdown with two mutually exclusive buttons for remaining and used allowance.
- Added Codex subscription expiry from the matching account/user/plan in the official local login snapshot. The date is labeled with its source; past snapshots show "waiting for update", and missing dates remain unknown.
- Kept only the public expiry timestamp in the quota cache and retained read-only access to Codex login files.
- Added menu/dialog stability regressions and real Tk checks for button selection, persistence and suppression of taskbar raises during dialog interaction.

## 0.3.7 — 2026-11-13

- Removed the hover window and all automatic hover and left-click actions.
- Moved monthly totals, counts, reset times, Code attribution, plans, credits, expiry and connection issues into read-only context-menu rows.
- Put Kimi totals first and refresh the details from current data whenever the menu opens, while preserving the existing management actions.
- Retained always-visible taskbar quotas, remaining/used mode, last-success information and passive taskbar window behavior.
- Replaced hover previews and checks with subscription-menu regressions and hidden-window checks that do not post menus or capture the screen.

## 0.3.6 — 2026-11-13

- Further reduced the hover tooltip's common layout from 320×266 to 260×133 logical pixels.
- Removed the generic heading, routine update timestamp and instruction footer; display mode now sits beside the monthly quota title.
- Condensed plans, expiry dates, monthly counts and Code attribution into short rows, while keeping connection failures and the last successful update visible.
- Kept automatic dismissal, click-through behavior, full-width monthly progress and remaining/used mode.

## 0.3.5 — 2026-11-13

- Replaced the large provider dashboard with a compact supplementary tooltip, centered on Kimi monthly totals, plans, expiry and connection issues.
- Removed pinning and repeated short-term quota bars from the hover view; taskbar quotas remain always visible.
- Added a brief hover delay, automatic dismissal on leaving the taskbar widget, and click-through styling so underlying applications remain usable.
- Reduced typical sample layout from 400×739 to 320×266 logical pixels and retained remaining/used mode, monthly progress and stale-reading metadata.
- Updated regressions and screen-capture-free layout checks for the simplified interaction.

## 0.3.4 — 2026-11-13

- Explained GLM's rolling 5-hour recovery when its API omits a precise timestamp, replacing blank taskbar time slots with full/unused, rolling, or waiting-for-refresh states.
- Kept exact provider timestamps as countdowns and distinguished recovery times from fixed reset times in the flyout.
- Avoided treating a rounded 0% usage as full capacity when available counts indicate consumption.
- Added monitor-response, display, stale-state and native text-spacing regressions without screen capture.

## 0.3.3 — 2026-11-13

- Promoted Kimi's monthly total from a text note to a separate full-width progress bar below the paired short-term windows.
- Grouped count, reset and Kimi Code consumption details with their monthly quota; preserved remaining/used mode and stale-reading behavior.
- Widened the flyout slightly and combined healthy update/expiry metadata into compact card footers.
- Added monthly-meter regressions, packaged checks and real Tk layout validation without screen capture.

## 0.3.2 — 2026-11-13

- Added a persisted remaining/used display setting, applied to taskbar numbers, flyout numbers, bar fill and convertible monthly counts.
- Added taskbar mode markers and kept scarcity colors tied to actual remaining allowance.
- Changed left-click from refreshing to pinning or dismissing the flyout; automatic and right-click refresh remain available.
- Removed repeated foreground lifting from left-click, kept the taskbar widget passive, and reused flyout widgets when content is unchanged.
- Added a close control, mode and pin regressions, and packaged checks for consistent used-mode rendering.

## 0.3.1 — 2026-11-13

- Replaced the plain text tooltip with themed provider cards, paired quota bars, plan details, reset times and update status.
- Kept monthly balances and expiry details visible; failed readings remain muted and explicitly marked as previous records.
- Added a short hover delay, pointer transfer into the flyout, in-place refresh and scrolling within monitor bounds.
- Kept the flyout out of the taskbar and Alt+Tab, without stealing keyboard focus.
- Added synthetic hover previews, placement regressions and packaged flyout checks.

## 0.3.0 — 2026-11-13

First public release as **TokenDuck**.

- Renamed the application, launchers, Windows package and documentation.
- Preserved existing encrypted sessions, settings, startup entries and cross-version single-instance protection.
- Kept Codex, Kimi and GLM / ZCode quotas always visible without a separate taskbar button.
- Included the Kimi full-quota display fix, quota cache status, current-user credential encryption and explicit account binding.
- Added MIT licensing, English introduction, privacy documentation, contribution guidance and Windows CI.
