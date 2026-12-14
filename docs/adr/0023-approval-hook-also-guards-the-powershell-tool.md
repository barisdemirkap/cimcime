---
status: accepted
---

# The approval hook also guards Claude Code's PowerShell tool

ADR-0016 wired the approval hook to the `Bash` tool. On Windows, Claude Code also runs shell
commands through a `PowerShell` tool, and the hook let every such call through unchecked
(`tool_name != "Bash"` exited 0). On a Windows install the gates were therefore not enforced at all
for the tool the agent uses most.

The hook now accepts `PowerShell` tool calls as well, and the example settings use the matcher
`Bash|PowerShell`.

- PowerShell commands are split by a PowerShell-aware parser: `;`, `|`, `&&`/`||`, newlines and
  backtick line continuation, `( )`, `$( )`, `@( )`, `@{ }` and `{ }` script blocks, single and
  double quotes (including typographic quotes, `''`/`""` doubling and backtick escapes), here-strings
  (`@' '@`, `@" "@` with their `$( )`), `#` and `<# #>` comments, redirections and `--%`.
- Each command is mapped to what it really runs, then judged by the same rules as Bash (git, gh,
  package publishing, cloud CLIs, tamper, ...): aliases (`iwr`, `irm`, `iex`, `sc`, `rm`, `%`, ...),
  the `&` call operator, `Start-Process`, `Invoke-Expression`, `powershell`/`pwsh -Command` and
  `-EncodedCommand` (decoded and checked), `cmd /c`, `wsl`. Assignments (`$r = git push -f`),
  keywords (`if`, `foreach`, `try`) and groups lead to the command inside them. Expressions such as
  a quoted string or a `$variable` are not commands.
- PowerShell's own routes get their own rules: `Invoke-WebRequest`/`Invoke-RestMethod` writes
  (`-Method`, `-Body`, `-InFile`, `-Form`) to non-local hosts, `curl`/`wget` (aliases of
  `Invoke-WebRequest` in Windows PowerShell 5.1, real tools in pwsh: both rules apply), `Send-*` and
  `Publish-*` cmdlets, Windows services and scheduled tasks (`Stop-Service`, `sc.exe`, `schtasks`,
  `*-ScheduledTask`; only the alfred start/restart stays routine, as with `launchctl`/`systemctl`),
  Az and AWS cmdlets other than `Get-`/`Test-` style, and .NET/COM calls that upload, post, mail or
  open sockets.
- It fails closed in the same places: parse errors, a command named by a variable or expression
  (`& $cmd`, `& (Get-Command git)`), `Invoke-Expression` of a variable or of pipeline input
  (`irm ... | iex`), splatted web-request parameters, and code built or started at run time
  (`[ScriptBlock]::Create`, `Process.Start`, `WScript.Shell`).
- `cimcime doctor` warns on Windows when the hook is wired for `Bash` only.

The Bash side gains the reverse paths: a `Bash` call to `powershell -c`, `pwsh`, `cmd /c` or `wsl`
is checked, Windows paths (`C:\...\git.exe`, `npm.cmd`, the `py` launcher) reduce to the tool they
name, and the tamper check matches `.claude\settings*.json` with either separator and any case.

## What this is not

The same as ADR-0016: a guard against model mistakes, not a security boundary. A `.ps1` script file
is not inspected (like `bash script.sh`), nor is code a module loads. Each miss becomes a fixture in
`tests/test_approval_hook_powershell.py` first.

## Considered options

- Run the PowerShell command through PowerShell's own parser (`[System.Management.Automation.Language.Parser]`):
  exact, but it needs a PowerShell process on every tool call (slow on Windows, absent on most Linux
  and macOS CI) and the hook must stay a standard-library script. Rejected for now.
- Tell Windows users to set Claude Code to Bash only: does not cover installs where the PowerShell
  tool is the default, and the hook would still silently pass PowerShell calls. Rejected.
