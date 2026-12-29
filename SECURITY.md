# Security Policy

## Supported Versions

Only the latest release on `main` receives security fixes.

## Reporting a Vulnerability

Please report security issues privately by opening a GitHub Security Advisory on
[777Business/Omarchy-AI-Sentinel](https://github.com/777Business/Omarchy-AI-Sentinel/security/advisories/new)
instead of filing a public issue with exploit details, logs, or tokens.

Include:
- Steps to reproduce or affected file/function
- Impact (e.g., unintended process signaling, command injection, secret disclosure)
- Any suggested fix (optional)

## Security Boundaries

Because AI Sentinel inspects and manages local processes on behalf of the logged-in user, it enforces:

- **No shell interpolation / no process-group kills**: Commands are parsed with `shlex.split`, executed without `shell=True`, and stopped via verified PIDs and direct children only (`os.killpg()` is never used).
- **Protected processes & systemd units**: Compositors, shells, browsers, portals (including Linux 15-char truncated `comm` names), init, the Sentinel process itself, and foreign-UID processes are refused. Systemd lifecycle commands block desktop/session keywords across all unit arguments and restrict automatic stops to allowlisted AI unit prefixes.
- **Secret & diagnostics redaction**: Inline API keys, bearer/basic tokens, URL credentials, and common key flags are masked in command strings (including malformed shell lines), event records, and diagnostics snapshots. Diagnostics exclude command lines and redact local home paths.
- **Safe QML rendering**: Every plugin-owned `Text` item explicitly uses `textFormat: Text.PlainText`, and dynamic bar tooltips pass through `neutralizeMarkup()`.
- **Private atomic state**: State files and locks under `~/.config/omarchy-ai-sentinel/` are written atomically with `0600` permissions and `fcntl.flock` serialization.
