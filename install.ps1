# Cimcime installer for Windows (PowerShell). macOS/Linux: use install.sh.
# Usage (normal PowerShell window, NOT "Run as Administrator"):
#   irm https://raw.githubusercontent.com/barisdemirkap/cimcime/master/install.ps1 | iex
# or, from a clone:
#   powershell -ExecutionPolicy Bypass -File .\install.ps1
#
# What it does: checks for git, the GitHub CLI (gh) and uv. If one is missing it asks before
# installing it with winget from the official winget source. Then it installs the cimcime CLI with
# `uv tool install`. It downloads nothing else and changes no system settings.
# Guided walkthrough: docs/WINDOWS-SETUP.md

function Install-Cimcime {
    $ErrorActionPreference = "Stop"
    $RepoUrl = if ($env:CIMCIME_REPO_URL) { $env:CIMCIME_REPO_URL } else { "https://github.com/barisdemirkap/cimcime" }

    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    if ($principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        Write-Host "This PowerShell window is running as Administrator. Cimcime refuses to install here."
        Write-Host "Nothing it needs requires admin rights, and an elevated session would give the agent"
        Write-Host "full control of the computer. Close this window, open a normal PowerShell"
        Write-Host "(not 'Run as Administrator') and run the installer again."
        return
    }

    # winget package IDs from the official winget source.
    $tools = @(
        @{ Cmd = "git"; Id = "Git.Git";      What = "Git, version control (Claude Code also uses its Git Bash)" },
        @{ Cmd = "gh";  Id = "GitHub.cli";   What = "GitHub CLI, Cimcime keeps its state in GitHub issues" },
        @{ Cmd = "uv";  Id = "astral-sh.uv"; What = "uv, the Python tool installer that installs the cimcime CLI" }
    )

    foreach ($t in $tools) {
        if (Get-Command $t.Cmd -ErrorAction SilentlyContinue) { continue }
        Write-Host ""
        Write-Host "$($t.Cmd) is missing: $($t.What)."
        if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
            Write-Host "winget is not available. Install 'App Installer' from the Microsoft Store, or install"
            Write-Host "$($t.Cmd) yourself, then run this installer again."
            return
        }
        $answer = Read-Host "Install it now with: winget install --id $($t.Id) -e --source winget ? [y/N]"
        if ($answer -notmatch '^(y|yes)$') {
            Write-Host "Skipped. $($t.Cmd) is required; install it and run this installer again."
            return
        }
        winget install --id $t.Id -e --source winget
        if ($LASTEXITCODE -ne 0) {
            Write-Host "winget could not install $($t.Id) (exit code $LASTEXITCODE). See docs/WINDOWS-SETUP.md, Troubleshooting."
            return
        }
        # Pick up the new PATH entries without reopening the window.
        $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" +
                    [Environment]::GetEnvironmentVariable("Path", "User")
        if (-not (Get-Command $t.Cmd -ErrorAction SilentlyContinue)) {
            Write-Host "$($t.Cmd) was installed but is not on PATH yet. Close PowerShell, open a new window and run the installer again."
            return
        }
    }

    Write-Host ""
    Write-Host "Installing cimcime..."
    uv tool install --force "git+$RepoUrl"
    if ($LASTEXITCODE -ne 0) { Write-Host "uv tool install failed (exit code $LASTEXITCODE)."; return }

    Write-Host ""
    Write-Host "Installed. Next steps, in a NEW PowerShell window:"
    Write-Host "  gh auth login                            # sign in to GitHub"
    Write-Host "  gh repo create cimcime-state --private   # your own repository for Cimcime's to-do list"
    Write-Host "  cimcime init YOU/cimcime-state           # YOU = your GitHub user name"
    Write-Host "  cimcime doctor                           # check the install"
    Write-Host ""
    Write-Host "If 'cimcime' is not found, close PowerShell and open a new window, or run: uv tool update-shell"
}

Install-Cimcime
