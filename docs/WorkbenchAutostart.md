# Windows login startup and Jev readiness

This is the current user's Windows login entry, not a SYSTEM service. The same
user can read the existing Windows Credential Manager entries; no API key is
put in a shortcut, process argument, environment variable or settings file.

`tools/configure_workbench_autostart.ps1 -Action Install` registers only
`Financial Agent Workbench.lnk` in the current user's Startup folder. Other
startup entries are preserved. `-Action Status` reports the registration;
`-Action Remove` removes this entry without deleting credentials or user data.
When FlClash is currently running, its executable path is discovered locally;
the user does not need to type a path or any API key. Explicit `-JevProxy` on
the helper is a process-only override for controlled startup rehearsals, not a
persistent network setting.

The installer records a loopback HTTP proxy and the existing proxy executable
path in `var/autostart/settings.json`. It stores the previous Jev role proxy in
a current-user DPAPI-encrypted backup, then updates only
`FINRISK_ROLE_JEV_PROXY` in the user environment. It does not modify the system
proxy, proxy nodes, TLS verification, or other model routes.

At login, the helper reloads that role setting, reuses an available proxy and,
if necessary, starts the already installed proxy application hidden. It waits
for its local port for a bounded time, recording an unavailable proxy if it
remains closed; the workbench itself can still start. No proxy
software is downloaded or installed, and a TCP-ready port is never advertised
as proof of model health.

The helper uses a mutex and checks the workspace identity. A running matching
workbench is reused. An unrelated service or different workspace on the target
port is reported as occupied, never killed. Startup logs are under
`var/autostart/`; `status.json` separates app readiness, proxy TCP readiness and
model health, which remains `not_checked_at_startup`.

The normal launcher loads Jev, DeepSeek and HY4 configuration and makes web
search ready. Login does not generate explanations, judge intents or run paid
health probes. Actual model calls still require a product action and existing
role/identity/limit gates. A failing proxy or API is reported by the existing
diagnostic path; startup cannot guarantee an external service remains available.

The 2026-11-11 Jev probe through the already configured local proxy succeeded
once (`jev-1.14.0`, no retry, `test_double=false`). This is a specific receipt,
not a promise that the provider is always reachable or that intent semantics
and the financial task have passed acceptance.

Registration and rehearsal do not constitute an observed physical reboot.
Cold login, the proxy application's own startup and current network conditions
must be observed after the next real Windows login. No reboot is triggered by
the installer.
