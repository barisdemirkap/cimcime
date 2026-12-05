#!/usr/bin/env python3
"""Claude Code PreToolUse hook (Bash and PowerShell matchers) that enforces Cimcime's approval_gate (ADR-0001, ADR-0016, ADR-0023).

This is a guard against model mistakes, not a security boundary. A same-user process can always
bypass it (see docs/approval-hook.md for the known bypasses).

Contract (Claude Code hooks): the tool call arrives as JSON on stdin. Exit 0 allows it. Exit 2
blocks it and shows stderr to the model. Any internal error, unparseable input or unverifiable
command exits 2: the hook fails closed.

Standard library only, so it can run as a plain script: `python3 -I approval_hook.py`.
"""
from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

try:
    from cimcime.approval_gate import ActionType, requires_approval
except ImportError:  # run as a bare script, package not installed
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from cimcime.approval_gate import ActionType, requires_approval

OWNER = "barisdemirkap"
PUBLIC_MIRROR = re.compile(r"(?i)\bbarisdemirkap/cimcime(\.git)?(?![\w-])")
MAX_DEPTH = 8
SUB = "\x00"  # marks a command/process substitution inside a word: its value is unknown

_GATE_NUMBER = {
    ActionType.PRODUCTION_DEPLOY: 1,
    ActionType.THIRD_PARTY_COMMUNICATION: 2,
    ActionType.SPEND_OR_ACCOUNT_CHANGE: 3,
}


@dataclass(frozen=True)
class Verdict:
    gate: ActionType | None  # None: the command could not be verified, or guard tamper
    rule: str
    reason: str

    def message(self) -> str:
        if self.gate is None:
            head = f"cimcime approval_gate: BLOCKED, unverifiable or guard-tamper ({self.rule})"
        else:
            head = (
                f"cimcime approval_gate: BLOCKED [{self.gate.value}] "
                f"(ADR-0001 gate {_GATE_NUMBER[self.gate]}, rule {self.rule})"
            )
        return (
            f"{head}\n{self.reason}\n"
            "This needs the owner's approval before it runs. Do not retry, rephrase or split the "
            "command. Ask the owner; if they approve, they run it themselves.\n"
            "(This hook is a guard against model mistakes, not a security boundary.)"
        )


def _v(gate: ActionType | None, rule: str, reason: str) -> Verdict:
    return Verdict(gate, rule, reason)


def _unverifiable(why: str) -> Verdict:
    return _v(None, "unverifiable", f"Cannot verify that this command stays outside the approval gates: {why}.")


# --------------------------------------------------------------------------- shell parsing


class ParseError(ValueError):
    pass


@dataclass
class Cmd:
    words: list[str] = field(default_factory=list)
    redirs: list[str] = field(default_factory=list)
    stdin: list[str] = field(default_factory=list)  # heredoc and here-string bodies


class _Parser:
    """Quote-aware splitter. Pulls commands out of chains, subshells, substitutions and heredocs."""

    def __init__(self, s: str, i: int = 0, depth: int = 0):
        if depth > MAX_DEPTH:
            raise ParseError("nesting too deep")
        self.s, self.i, self.depth = s, i, depth
        self.cmds: list[Cmd] = []
        self.cur = Cmd()
        self.pending: list[tuple[str, bool, bool, Cmd]] = []

    def end(self) -> None:
        if self.cur.words or self.cur.redirs or self.cur.stdin:
            self.cmds.append(self.cur)
        self.cur = Cmd()

    def run(self, in_paren: bool = False) -> None:
        s, paren = self.s, 0
        n = len(s)
        while self.i < n:
            c = s[self.i]
            if c in " \t":
                self.i += 1
            elif c == "\n":
                self.i += 1
                self._heredocs()
                self.end()
            elif c == "\\" and s[self.i + 1 : self.i + 2] == "\n":
                self.i += 2
            elif c == "#":
                j = s.find("\n", self.i)
                self.i = n if j < 0 else j
            elif c == "&" and s[self.i + 1 : self.i + 2] == ">":
                self.i += 1
                self._redirect()
            elif c in ";|&":
                self.i += 1
                self.end()
            elif c == "(":
                paren += 1
                self.i += 1
                self.end()
            elif c == ")":
                self.i += 1
                self.end()
                if paren > 0:
                    paren -= 1
                elif in_paren:
                    return
            elif c in "<>":
                self._redirect()
            else:
                w = self._word()
                if w.isdigit() and self.i < n and s[self.i] in "<>":
                    continue  # file descriptor number such as the 2 in 2>&1
                self.cur.words.append(w)
        if in_paren:
            raise ParseError("unclosed substitution")
        self._heredocs()
        self.end()

    def _sub(self, start: int) -> int:
        p = _Parser(self.s, start, self.depth + 1)
        p.run(True)
        self.cmds.extend(p.cmds)
        return p.i

    def _backtick(self) -> None:
        s, i = self.s, self.i + 1
        inner = []
        while i < len(s) and s[i] != "`":
            if s[i] == "\\" and s[i + 1 : i + 2] in ("`", "\\", "$"):
                i += 1
            inner.append(s[i])
            i += 1
        if i >= len(s):
            raise ParseError("unclosed backtick")
        self.cmds.extend(parse("".join(inner), self.depth + 1))
        self.i = i + 1

    def _redirect(self) -> None:
        s, n = self.s, len(self.s)
        c = s[self.i]
        self.i += 1
        nxt = s[self.i : self.i + 1]
        if nxt == "(":  # process substitution <( ) or >( )
            self.i = self._sub(self.i + 1)
            self.cur.words.append(SUB)
            return
        if c == "<" and nxt == "<":
            self.i += 1
            if s[self.i : self.i + 1] == "<":  # here-string
                self.i += 1
                self._skip_ws()
                self.cur.stdin.append(self._word())
                return
            strip = s[self.i : self.i + 1] == "-"
            if strip:
                self.i += 1
            self._skip_ws()
            j = self.i
            while j < n and s[j] not in " \t\n;|&()<>":
                j += 1
            raw = s[self.i : j]
            self.i = j
            quoted = any(ch in raw for ch in "'\"\\")
            self.pending.append((re.sub(r"['\"\\]", "", raw), strip, quoted, self.cur))
            return
        while self.i < n and s[self.i] in "<>&|":
            self.i += 1
        self._skip_ws()
        if self.i < n and s[self.i] not in "\n;|&()<>":
            w = self._word()
            if w:
                self.cur.redirs.append(w)

    def _skip_ws(self) -> None:
        while self.i < len(self.s) and self.s[self.i] in " \t":
            self.i += 1

    def _heredocs(self) -> None:
        s, n = self.s, len(self.s)
        for delim, strip, quoted, cmd in self.pending:
            lines = []
            while self.i < n:
                j = s.find("\n", self.i)
                line = s[self.i :] if j < 0 else s[self.i : j]
                self.i = n if j < 0 else j + 1
                if (line.lstrip("\t") if strip else line) == delim:
                    break
                lines.append(line)
            body = "\n".join(lines)
            cmd.stdin.append(body)
            if not quoted:
                self._scan_subs(body)
        self.pending = []

    def _scan_subs(self, text: str) -> None:
        i = 0
        while True:
            j = text.find("$(", i)
            if j < 0:
                break
            p = _Parser(text, j + 2, self.depth + 1)
            p.run(True)
            self.cmds.extend(p.cmds)
            i = p.i
        for m in re.finditer(r"`([^`]*)`", text):
            self.cmds.extend(parse(m.group(1), self.depth + 1))

    def _word(self) -> str:
        s, n = self.s, len(self.s)
        out: list[str] = []
        while self.i < n:
            c = s[self.i]
            if c in " \t\n;|&()<>":
                break
            if c == "\\":
                nx = s[self.i + 1 : self.i + 2]
                if nx != "\n":
                    out.append(nx)
                self.i += 2
            elif c == "'":
                j = s.find("'", self.i + 1)
                if j < 0:
                    raise ParseError("unterminated quote")
                out.append(s[self.i + 1 : j])
                self.i = j + 1
            elif c == '"':
                self._dquote(out)
            elif c == "$":
                nx = s[self.i + 1 : self.i + 2]
                if nx == "(":
                    out.append(SUB)
                    self.i = self._sub(self.i + 2)
                elif nx == "'":
                    out.append(self._ansi_c())
                elif nx == '"':
                    self.i += 1
                else:
                    out.append("$")
                    self.i += 1
            elif c == "`":
                self._backtick()
                out.append(SUB)
            else:
                out.append(c)
                self.i += 1
        return "".join(out)

    def _ansi_c(self) -> str:
        s = self.s
        j = self.i + 2
        while j < len(s) and s[j] != "'":
            j += 2 if s[j] == "\\" else 1
        if j >= len(s):
            raise ParseError("unterminated quote")
        raw = s[self.i + 2 : j]
        self.i = j + 1
        try:
            return raw.encode("utf-8").decode("unicode_escape")
        except (UnicodeError, ValueError):
            return raw

    def _dquote(self, out: list[str]) -> None:
        s, n = self.s, len(self.s)
        self.i += 1
        while True:
            if self.i >= n:
                raise ParseError("unterminated quote")
            c = s[self.i]
            if c == '"':
                self.i += 1
                return
            if c == "\\":
                nx = s[self.i + 1 : self.i + 2]
                if nx in ('$', "`", '"', "\\"):
                    out.append(nx)
                elif nx != "\n":
                    out.append("\\" + nx)
                self.i += 2
            elif c == "$" and s[self.i + 1 : self.i + 2] == "(":
                out.append(SUB)
                self.i = self._sub(self.i + 2)
            elif c == "`":
                self._backtick()
                out.append(SUB)
            else:
                out.append(c)
                self.i += 1


def parse(command: str, depth: int = 0) -> list[Cmd]:
    p = _Parser(command, 0, depth)
    p.run(False)
    return p.cmds


# --------------------------------------------------------------------------- rules

# Routine commands that never reach the network or change external state by themselves.
# They skip the network heuristics (an `echo "curl -X POST"` is not a POST). Gated tools
# (git, gh, curl, cloud CLIs, ...) are deliberately absent and always go through their rules.
ROUTINE_COMMANDS = frozenset(
    "ls cat echo printf pwd cd grep egrep fgrep rg sed awk head tail wc sort uniq tr cut diff cmp find fd "
    "mkdir cp mv touch rm ln chmod stat file du df tree basename dirname realpath date sleep true false test "
    "which whoami uname pytest ruff mypy black make jq yq tee xxd base64 shasum md5 sha256sum "
    "tar zip unzip gzip gunzip less more bat".split()
)
_RESERVED = frozenset({"{", "}", "!", "if", "then", "else", "elif", "fi", "do", "done", "while", "until", "time", "esac"})
_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\+?=")
_SHELLS = frozenset({"bash", "sh", "zsh", "dash", "ksh", "fish", "ash"})
_INTERPRETERS = frozenset({"python", "node", "nodejs", "deno", "bun", "ruby", "perl", "php", "lua"})
_OPT_VALUES = {
    "sudo": {"-u", "-g", "-h", "-p", "-C", "-D", "-R", "-T", "-U", "-r", "-t"},
    "doas": {"-u", "-C"},
    "env": {"-u", "-C"},
    "nice": {"-n"},
    "ionice": {"-c", "-n", "-p"},
    "timeout": {"-s", "-k"},
    "stdbuf": {"-i", "-o", "-e"},
    "xargs": {"-I", "-n", "-P", "-d", "-L", "-s", "-E", "-a", "-l"},
    "watch": {"-n", "-d"},
    "exec": {"-a"},
    "caffeinate": {"-t", "-w"},
}
_SIMPLE_WRAPPERS = frozenset(
    {"sudo", "doas", "env", "nohup", "nice", "ionice", "timeout", "stdbuf", "xargs", "watch", "exec", "builtin",
     "command", "setsid", "caffeinate", "unbuffer", "chronic"}
)
_UV_VALUE_OPTS = {"--with", "--python", "-p", "--directory", "--project", "--env-file", "--extra", "--group",
                  "--package", "--with-requirements", "--with-editable", "--index", "-w"}


def _positionals(args: list[str], value_opts: set[str] | frozenset[str] = frozenset()) -> list[str]:
    out: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--":
            out.extend(args[i + 1 :])
            break
        if a.startswith("-") and len(a) > 1:
            i += 2 if a in value_opts else 1
            continue
        out.append(a)
        i += 1
    return out


def _skip_opts(name: str, args: list[str]) -> list[str]:
    vals = _OPT_VALUES.get(name, set())
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--":
            i += 1
            break
        if a.startswith("-") and len(a) > 1:
            i += 2 if a in vals else 1
            continue
        if name == "env" and _ASSIGN.match(a):
            i += 1
            continue
        break
    return args[i:]


def _strip_prefix(words: list[str]) -> list[str]:
    i = 0
    while i < len(words) and (_ASSIGN.match(words[i]) or words[i] in _RESERVED):
        i += 1
    return words[i:]


def _norm(name: str) -> str:
    # Split on both separators: a Windows path such as C:\Program Files\Git\cmd\git.exe must reduce
    # to `git` on every OS, not only where os.path knows about backslashes.
    base = re.split(r"[\\/]", name)[-1].lower()
    if base.endswith((".exe", ".cmd", ".bat", ".com")):
        base = base[:-4]
    if base == "py":  # the Windows Python launcher
        return "python"
    m = re.fullmatch(r"(python|pip|ruby|perl|php|node|lua)[\d.\-]*", base)
    return m.group(1) if m else base


def _runner_rest(base: str, args: list[str]) -> list[str] | None:
    """`uv run X`, `npx X`, `python -m X` ...: the command that is really executed, else None."""
    pos = _positionals(args, _UV_VALUE_OPTS)
    if base == "uv" and pos[:1] == ["run"] or base in {"poetry", "pdm", "hatch", "rye", "conda", "pipx"} and pos[:1] == ["run"]:
        return _skip_after(args, "run")
    if base == "uv" and pos[:2] == ["tool", "run"]:
        return _skip_after(args, "run")
    if base in {"uvx", "npx", "bunx", "pnpx"}:
        return _skip_opts("x", args) if base != "npx" else _skip_npx(args)
    if base in {"pnpm", "yarn"} and pos[:1] in (["dlx"], ["exec"]):
        return _skip_after(args, pos[0])
    if base == "npm" and pos[:1] in (["exec"], ["x"]):
        return _skip_after(args, pos[0])
    return None


def _skip_after(args: list[str], word: str) -> list[str]:
    rest = args[args.index(word) + 1 :] if word in args else []
    out, i = rest, 0
    while i < len(out) and out[i].startswith("-") and out[i] != "--":
        i += 2 if out[i] in _UV_VALUE_OPTS else 1
    return out[i + 1 :] if i < len(out) and out[i] == "--" else out[i:]


def _skip_npx(args: list[str]) -> list[str]:
    i = 0
    while i < len(args) and args[i].startswith("-"):
        i += 2 if args[i] in {"-p", "--package", "-c"} else 1
    return args[i:]


def check(command: str) -> Verdict | None:
    """Return a Verdict if the command crosses an approval gate (or cannot be verified), else None."""
    try:
        cmds = parse(command)
    except ParseError as exc:
        return _unverifiable(f"shell parse error ({exc})")
    return _check_cmds(cmds, 0)


def _check_cmds(cmds: list[Cmd], depth: int) -> Verdict | None:
    for c in cmds:
        v = _check_words(list(c.words), c.redirs, c.stdin, depth)
        if v:
            return v
    return None


def _check_string(text: str, depth: int) -> Verdict | None:
    if depth > MAX_DEPTH:
        return _unverifiable("nesting too deep")
    try:
        return _check_cmds(parse(text, depth + 1), depth + 1)
    except ParseError as exc:
        return _unverifiable(f"shell parse error ({exc})")


def _check_words(words: list[str], redirs: list[str], stdin: list[str], depth: int) -> Verdict | None:
    if depth > MAX_DEPTH:
        return _unverifiable("nesting too deep")
    words = _strip_prefix(words)
    if not words:
        return None
    name = words[0]
    if name in ("[", "[["):
        return None
    if SUB in name or any(ch in name for ch in "$*?[{"):
        return _unverifiable("the command name is built from a variable, glob or substitution")
    base = _norm(name)
    args = words[1:]

    # ---- wrappers: judge the command they run
    if base == "command" and any(a in ("-v", "-V") for a in args):
        return None
    if base == "env" and any(a == "-S" or a.startswith("--split-string") for a in args):
        i = next(i for i, a in enumerate(args) if a == "-S" or a.startswith("--split-string"))
        s = args[i + 1] if args[i] == "-S" and i + 1 < len(args) else args[i].partition("=")[2]
        return _check_string(s, depth)
    if base in _SIMPLE_WRAPPERS:
        rest = _skip_opts(base, args)
        if base == "timeout" and rest:
            rest = rest[1:]
        if base == "watch" and len(rest) == 1:
            return _check_string(rest[0], depth)
        return _check_words(rest, redirs, stdin, depth + 1)
    rest = _runner_rest(base, args)
    if rest is not None:
        return _check_words(rest, redirs, stdin, depth + 1)
    if base == "find":
        for i, a in enumerate(args):
            if a in ("-exec", "-execdir", "-ok", "-okdir"):
                sub = []
                for b in args[i + 1 :]:
                    if b in (";", "+"):
                        break
                    sub.append(b)
                v = _check_words(sub, redirs, stdin, depth + 1)
                if v:
                    return v
    if base == "eval":
        if any(SUB in a or "$" in a for a in args):
            return _unverifiable("eval of a value built from a variable or substitution")
        return _check_string(" ".join(args), depth)

    # ---- shells and interpreters that read code
    if base in _SHELLS:
        return _shell(args, stdin, depth)
    if base in ("ssh",):
        return _ssh(args, stdin, depth)
    if base in ("powershell", "pwsh"):
        return _ps_shell(args, stdin, depth)
    if base == "cmd":
        return _cmd_shell(args, depth)
    if base == "wsl":
        return _wsl(args, stdin, depth)
    if base in _INTERPRETERS:
        v = _interpreter(base, args, stdin, depth)
        if v:
            return v

    # ---- guard tamper
    v = _tamper(base, args, redirs)
    if v:
        return v
    if base in ROUTINE_COMMANDS:
        return None

    handler = _RULES.get(base)
    if handler:
        return handler(args, stdin)
    return None


def _shell(args: list[str], stdin: list[str], depth: int) -> Verdict | None:
    for i, a in enumerate(args):
        if re.fullmatch(r"-[a-zA-Z]+", a) and "c" in a and i + 1 < len(args):
            return _check_string(args[i + 1], depth)
    pos = _positionals(args, {"-o", "-O", "--rcfile", "--init-file"})
    if pos and "-s" not in args:
        return None  # `bash script.sh`: the script body is not inspected (known gap)
    if stdin:
        for body in stdin:
            v = _check_string(body, depth)
            if v:
                return v
        return None
    return _unverifiable("a shell is reading commands from a pipe or stdin")


def _ssh(args: list[str], stdin: list[str], depth: int) -> Verdict | None:
    pos = _positionals(args, set("-p -i -l -o -F -J -L -R -D -W -b -c -E -I -m -O -S -w -B -e -Q".split()))
    if len(pos) > 1:
        return _check_string(" ".join(pos[1:]), depth)
    for body in stdin:
        v = _check_string(body, depth)
        if v:
            return v
    return None


_INLINE_FLAGS = {"-c", "-e", "-E", "-p", "--eval", "--print", "-r"}
_NET_CODE = re.compile(
    r"\b(requests|httpx|urllib\d?|http\.client|httplib|aiohttp|smtplib|imaplib|ftplib|poplib|paramiko|boto3|"
    r"botocore|stripe|twilio|sendgrid|socket|telebot|nodemailer|axios|XMLHttpRequest|child_process|subprocess|"
    r"os\.system|os\.popen|Net::HTTP|LWP|IO::Socket)\b|\bfetch\s*\(|\bhttps?\.request|\bexecSync\b|\bspawn\w*\(|"
    r"\bsystem\s*\(|\bProcess\.spawn|`"
)


def _interpreter(base: str, args: list[str], stdin: list[str], depth: int) -> Verdict | None:
    if base == "python" and "-m" in args:
        i = args.index("-m")
        if i + 1 < len(args):
            return _check_words(args[i + 1 :], [], stdin, depth + 1)
    code = list(stdin)
    for i, a in enumerate(args):
        if a in _INLINE_FLAGS and i + 1 < len(args):
            code.append(args[i + 1])
    for text in code:
        if _NET_CODE.search(text):
            return _v(
                ActionType.THIRD_PARTY_COMMUNICATION,
                "inline-network-code",
                f"Inline {base} code that uses the network, mail or a subprocess cannot be verified as routine.",
            )
    pos = [p for p in _positionals(args, _INLINE_FLAGS) if p != "-"]
    if not code and not pos and not any(a in ("-h", "--help", "-V", "--version", "-v", "-i") for a in args):
        return _unverifiable(f"{base} is reading a program from a pipe or stdin")
    return None


# Either separator and any case: Windows paths are case-insensitive and use backslashes.
_SETTINGS_PATH = re.compile(r"(?i)\.claude[/\\](settings[^/\\\s]*\.json|hooks[/\\])|(^|[/\\])approval_hook\.py$")
_READONLY_FOR_TAMPER = frozenset(
    "cat less more head tail grep egrep fgrep rg ls diff cmp jq wc file stat bat python pytest cimcime "
    "get-content select-string get-item get-childitem test-path resolve-path get-filehash get-acl".split()
)


def _tamper(base: str, args: list[str], redirs: list[str]) -> Verdict | None:
    if base in _READONLY_FOR_TAMPER:
        return None
    if base == "git" and _positionals(args, {"-C", "-c"})[:1] and _positionals(args, {"-C", "-c"})[0] in (
        "diff", "log", "show", "status", "blame", "grep", "ls-files"
    ):
        return None
    if any(_SETTINGS_PATH.search(w) for w in [*args, *redirs]):
        return _v(None, "guard-tamper", "This command touches Claude Code settings or the approval hook itself, which the guard protects.")
    return None


def _git(args: list[str], stdin: list[str]) -> Verdict | None:
    i, sub, rest = 0, None, []
    while i < len(args):
        a = args[i]
        if a in ("-c", "--config-env") and i + 1 < len(args):
            val = args[i + 1].lower()
            if re.match(r"(alias\.|.*pushurl|url\..*insteadof|remote\..*\.url)", val):
                return _v(ActionType.PRODUCTION_DEPLOY, "git-retarget", "Per-command git config that aliases commands or retargets a remote.")
            i += 2
        elif a in ("-C", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--super-prefix"):
            i += 2
        elif a.startswith("-"):
            i += 1
        else:
            sub, rest = a, args[i + 1 :]
            break
    if sub == "push":
        return _git_push(rest)
    if sub == "send-email":
        return _v(ActionType.THIRD_PARTY_COMMUNICATION, "git-send-email", "git send-email mails real third parties.")
    if sub == "remote":
        pos = _positionals(rest)
        if pos[:1] and pos[0] in ("add", "set-url", "rename", "remove", "rm"):
            return _v(ActionType.PRODUCTION_DEPLOY, "git-retarget", "Changing a git remote can redirect pushes to the public mirror or another repo.")
    if sub == "config" and not any(a in ("--get", "--get-all", "--list", "-l", "--get-regexp") for a in rest):
        for a in _positionals(rest):
            if re.match(r"(?i)(alias\.|.*\.(push)?url$|url\..*insteadof)", a):
                return _v(ActionType.PRODUCTION_DEPLOY, "git-retarget", "Setting a git alias or remote URL can hide or redirect a push.")
    return None


def _git_push(rest: list[str]) -> Verdict | None:
    if any(a.startswith("--repo") for a in rest):
        return _v(ActionType.PRODUCTION_DEPLOY, "git-push-remote", "git push --repo targets a non-origin repository.")
    for a in rest:
        if a in ("-f", "--force", "--mirror", "--delete", "-d", "--prune") or a.startswith("--force-with-lease") or re.fullmatch(r"-[a-zA-Z]*f[a-zA-Z]*", a):
            return _v(ActionType.PRODUCTION_DEPLOY, "git-push-force", "Force, mirror, prune or delete pushes rewrite published history (ADR-0014: fast-forward only).")
    pos = _positionals(rest, {"-o", "--push-option", "--receive-pack", "--exec", "--signed"})
    if pos and pos[0] != "origin":
        return _v(ActionType.PRODUCTION_DEPLOY, "git-push-remote", "Only `git push origin ...` is routine (CI mirrors main to the public repo, ADR-0014). Any other remote or URL needs approval.")
    if any(p.startswith("+") for p in pos[1:]):
        return _v(ActionType.PRODUCTION_DEPLOY, "git-push-force", "A `+refspec` is a force push.")
    if any(PUBLIC_MIRROR.search(p) for p in rest):
        return _v(ActionType.PRODUCTION_DEPLOY, "git-push-public", "Pushing to the public mirror is done only by the ADR-0014 CI workflow.")
    return None


_GH_READ = frozenset({"view", "list", "status", "diff", "checks", "browse", "download", "watch", "get", "clone", "ls", "search"})
_GH_WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def _gh(args: list[str], stdin: list[str]) -> Verdict | None:
    pos = _positionals(args, {"-R", "--repo", "--hostname"})
    group = pos[0] if pos else ""
    verb = pos[1] if len(pos) > 1 else ""
    if group == "api":
        method = None
        for i, a in enumerate(args):
            if a in ("-X", "--method") and i + 1 < len(args):
                method = args[i + 1].upper()
            elif a.startswith("--method="):
                method = a.split("=", 1)[1].upper()
        has_fields = any(a in ("-f", "-F", "--field", "--raw-field", "--input") or a.startswith(("--field=", "--raw-field=", "--input=")) for a in args)
        if len(pos) > 1 and pos[1] == "graphql":
            low = " ".join(args).lower()
            if "mutation" in low or "query=@" in low or "-f query=@" in low:
                return _v(ActionType.THIRD_PARTY_COMMUNICATION, "gh-api-write", "GraphQL mutations change GitHub state.")
            return None
        if (method in _GH_WRITE_METHODS) or (method is None and has_fields):
            return _v(ActionType.THIRD_PARTY_COMMUNICATION, "gh-api-write", "A non-GET GitHub API call changes remote state (use `gh issue`/`gh pr` for routine work).")
        return None
    repo_opt = None
    for i, a in enumerate(args):
        if a in ("-R", "--repo") and i + 1 < len(args):
            repo_opt = args[i + 1]
        elif a.startswith("--repo="):
            repo_opt = a.split("=", 1)[1]
    candidates = [repo_opt] if repo_opt else []
    candidates += [m.group(1) for a in args for m in re.finditer(r"github\.com/([^/\s]+)/", a)]
    if any(PUBLIC_MIRROR.search(a) for a in args) and verb not in _GH_READ:
        return _v(ActionType.PRODUCTION_DEPLOY, "gh-public-mirror", "Writing to the public mirror repo is done only by the ADR-0014 CI workflow.")
    if verb not in _GH_READ and group in ("issue", "pr", "release", "label", "project"):
        for c in candidates:
            owner = c.split("/")[0].lower()
            if owner and owner != OWNER:
                return _v(ActionType.THIRD_PARTY_COMMUNICATION, "gh-foreign-repo", f"Writing to a repo not owned by {OWNER} is communication with a third party.")
    table = {
        "repo": {"create", "delete", "edit", "rename", "archive", "unarchive", "transfer", "fork", "sync", "deploy-key"},
        "release": {"create", "edit", "delete", "upload", "delete-asset"},
        "secret": {"set", "delete", "remove"},
        "variable": {"set", "delete", "remove"},
        "workflow": {"enable", "disable"},
        "gist": {"create", "edit", "delete", "rename"},
        "ssh-key": {"add", "delete"},
        "gpg-key": {"add", "delete"},
        "auth": {"login", "logout", "refresh", "token", "setup-git"},
        "alias": {"set", "import", "delete"},
        "extension": {"install", "upgrade", "remove"},
        "codespace": {"create", "delete", "stop", "edit"},
        "ruleset": {"create", "delete", "edit"},
        "org": {"create", "delete"},
    }
    if verb in table.get(group, ()):
        gate = ActionType.SPEND_OR_ACCOUNT_CHANGE if group in ("secret", "variable", "ssh-key", "gpg-key", "auth", "codespace", "org") else ActionType.PRODUCTION_DEPLOY
        return _v(gate, f"gh-{group}-{verb}", f"`gh {group} {verb}` publishes or changes account/repo settings.")
    return None


_LOOPBACK = re.compile(r"^(localhost|127\.\d+\.\d+\.\d+|\[?::1\]?|0\.0\.0\.0)$", re.I)
_COMM_ENDPOINT = re.compile(
    r"(?i)api\.telegram\.org/.*/send|hooks\.slack\.com|discord(app)?\.com/api/webhooks|api\.twilio\.com|"
    r"api\.sendgrid\.com|api\.mailgun\.net|api\.resend\.com|api\.postmarkapp\.com|slack\.com/api/chat\."
)


def _hosts(words: list[str]) -> list[str]:
    out = []
    for w in words:
        m = re.match(r"^(?:[a-z][a-z0-9+.\-]*://)?(?:[^/@\s]*@)?(\[[^\]]+\]|[^/:?#\s]+)", w, re.I)
        if m and ("://" in w or "." in m.group(1) or _LOOPBACK.match(m.group(1))):
            out.append(m.group(1))
    return out


def _curl(args: list[str], stdin: list[str]) -> Verdict | None:
    joined = " ".join(args)
    if _COMM_ENDPOINT.search(joined):
        return _v(ActionType.THIRD_PARTY_COMMUNICATION, "http-comm-endpoint", "That endpoint sends messages to real third parties.")
    write = False
    for i, a in enumerate(args):
        nxt = args[i + 1].upper() if i + 1 < len(args) else ""
        if a in ("-X", "--request"):
            write |= nxt not in ("GET", "HEAD", "OPTIONS")
        elif a.startswith("--request="):
            write |= a.split("=", 1)[1].upper() not in ("GET", "HEAD", "OPTIONS")
        elif re.fullmatch(r"-X[A-Za-z]+", a):
            write |= a[2:].upper() not in ("GET", "HEAD", "OPTIONS")
        elif a.startswith("--") and re.match(r"--(data|data-\w+|form|form-string|upload-file|json)(=|$)", a):
            write = True
        elif re.fullmatch(r"-[A-Za-z]*[dFT][A-Za-z]*", a) and not a.startswith("--"):
            write = True
        elif re.fullmatch(r"-[A-Za-z]*X[A-Za-z]*", a):
            write |= nxt not in ("GET", "HEAD", "OPTIONS")
    if not write:
        return None
    urls = [a for a in args if not a.startswith("-")]
    hosts = _hosts(urls)
    if hosts and all(_LOOPBACK.match(h) for h in hosts):
        return None
    return _v(ActionType.THIRD_PARTY_COMMUNICATION, "http-write", "A POST/PUT/PATCH/DELETE (or upload) to a non-local host is outbound communication.")


def _wget(args: list[str], stdin: list[str]) -> Verdict | None:
    joined = " ".join(args)
    if _COMM_ENDPOINT.search(joined):
        return _v(ActionType.THIRD_PARTY_COMMUNICATION, "http-comm-endpoint", "That endpoint sends messages to real third parties.")
    write = any(a.startswith(("--post-data", "--post-file", "--body-data", "--body-file")) for a in args)
    write |= any(a.startswith("--method") and a.partition("=")[2].upper() not in ("", "GET", "HEAD") for a in args)
    if "--method" in args:
        i = args.index("--method")
        write |= i + 1 < len(args) and args[i + 1].upper() not in ("GET", "HEAD")
    hosts = _hosts([a for a in args if not a.startswith("-")])
    if write and not (hosts and all(_LOOPBACK.match(h) for h in hosts)):
        return _v(ActionType.THIRD_PARTY_COMMUNICATION, "http-write", "A wget POST to a non-local host is outbound communication.")
    return None


def _httpie(args: list[str], stdin: list[str]) -> Verdict | None:
    pos = _positionals(args)
    write = bool(pos and pos[0].upper() in ("POST", "PUT", "PATCH", "DELETE"))
    write |= any(("=" in p and "==" not in p and "://" not in p) or p.startswith("@") for p in pos)
    if write and not (_hosts(pos) and all(_LOOPBACK.match(h) for h in _hosts(pos))):
        return _v(ActionType.THIRD_PARTY_COMMUNICATION, "http-write", "An HTTP write to a non-local host is outbound communication.")
    return None


def _netcat(args: list[str], stdin: list[str]) -> Verdict | None:
    if any(a in ("-l", "-lk", "-h", "--help") for a in args):
        return None
    pos = _positionals(args, {"-p", "-w", "-s", "-q"})
    if pos and all(_LOOPBACK.match(p) for p in pos[:1]):
        return None
    return _v(ActionType.THIRD_PARTY_COMMUNICATION, "raw-network", "Raw network clients can send data to any third party.")


def _mail(args: list[str], stdin: list[str]) -> Verdict | None:
    return _v(ActionType.THIRD_PARTY_COMMUNICATION, "mail-cli", "Mail clients send messages to real third parties.")


def _osascript(args: list[str], stdin: list[str]) -> Verdict | None:
    text = " ".join([*args, *stdin])
    if re.search(r"(?i)\b(mail|messages|imessage|telegram|slack|facetime|send)\b", text):
        return _v(ActionType.THIRD_PARTY_COMMUNICATION, "osascript-send", "AppleScript that drives Mail/Messages or sends can contact real third parties.")
    return None


def _launchctl(args: list[str], stdin: list[str]) -> Verdict | None:
    pos = _positionals(args)
    sub = pos[0] if pos else ""
    if sub in ("list", "print", "print-cache", "print-disabled", "blame", "version", "help", "managerpid", "manageruid", "managername", "hostinfo", "error", "") and not (sub == "" and args):
        return None
    if sub == "kickstart":
        target = pos[-1] if len(pos) > 1 else ""
        if re.fullmatch(r"(?i)(gui|user)/[^/\s]+/[^/\s]*alfred[^/\s]*", target) and all(a in ("-k", "-p", "kickstart", target) for a in args):
            return None
        return _v(ActionType.PRODUCTION_DEPLOY, "launchctl", "The standing permission covers only `launchctl kickstart [-k] gui/<uid>/<alfred bot label>`.")
    return _v(ActionType.PRODUCTION_DEPLOY, "launchctl", f"`launchctl {sub}` changes a production service beyond the standing alfred kickstart permission.")


def _systemctl(args: list[str], stdin: list[str]) -> Verdict | None:
    pos = _positionals(args)
    sub = pos[0] if pos else ""
    if sub in ("status", "is-active", "is-enabled", "is-failed", "show", "cat", "list-units", "list-unit-files", "list-timers", "list-sockets", "") :
        return None
    if sub in ("restart", "start") and len(pos) == 2 and "alfred" in pos[1].lower():
        return None
    return _v(ActionType.PRODUCTION_DEPLOY, "systemctl", f"`systemctl {sub}` changes a production service beyond the standing alfred restart permission.")


def _svc(args: list[str], stdin: list[str]) -> Verdict | None:
    pos = _positionals(args)
    if pos[:1] and pos[0] in ("stop", "uninstall", "install"):
        return _v(ActionType.PRODUCTION_DEPLOY, "runner-service", "Stopping or reinstalling the CI runner service takes down CD (ADR-0011).")
    return None


_PUBLISH = {
    "npm": {"publish", "unpublish", "deprecate", "dist-tag", "access", "owner", "token", "adduser", "login", "team"},
    "pnpm": {"publish"}, "yarn": {"publish", "npm"}, "bun": {"publish"},
    "uv": {"publish"}, "poetry": {"publish"}, "twine": {"upload", "register"}, "flit": {"publish"},
    "hatch": {"publish"}, "maturin": {"publish", "upload"}, "cargo": {"publish", "yank", "owner", "login"},
    "gem": {"push", "yank", "owner"}, "docker": {"push"}, "podman": {"push"}, "buildah": {"push"},
    "nerdctl": {"push"}, "helm": {"push"}, "oras": {"push"}, "mvn": {"deploy"}, "gradle": {"publish"},
    "gradlew": {"publish"}, "vsce": {"publish"}, "ovsx": {"publish"}, "dotnet": {"nuget"},
}


def _publish_rule(base: str):
    verbs = _PUBLISH[base]

    def rule(args: list[str], stdin: list[str]) -> Verdict | None:
        pos = _positionals(args)
        if base in ("docker", "podman", "buildah", "nerdctl") and any(a == "--push" or a.startswith("--output=type=registry") for a in args):
            return _v(ActionType.PRODUCTION_DEPLOY, "package-publish", "Building with --push publishes an image.")
        if base == "dotnet" and not (pos[:2] == ["nuget", "push"]):
            return None
        if any(p in verbs for p in pos[:2]) or (base in ("gradle", "gradlew") and any("publish" in p for p in pos)):
            return _v(ActionType.PRODUCTION_DEPLOY, "package-publish", f"`{base} {' '.join(pos[:2])}` publishes an artifact or changes registry/account state.")
        return None

    return rule


_READISH = ("describe", "list", "get", "show", "ls", "view", "status", "info", "whoami", "logs", "plan", "validate", "preview", "diff", "version", "help", "search", "check", "doctor", "inspect")
_DEPLOY_WORDS = frozenset({"deploy", "apply", "publish", "release", "up", "push", "rollout", "promote", "launch", "ship", "upgrade", "install", "destroy", "delete"})


def _readish(v: str) -> bool:
    v = v.lower()
    return v.startswith(_READISH)


def _cloud_verdict(base: str, pos: list[str]) -> Verdict:
    deploy = any(p.lower() in _DEPLOY_WORDS for p in pos[:3])
    gate = ActionType.PRODUCTION_DEPLOY if deploy else ActionType.SPEND_OR_ACCOUNT_CHANGE
    return _v(gate, f"cloud-cli-{base}", f"`{base} {' '.join(pos[:3])}` can deploy to production or spend/modify real cloud resources. Only read-only verbs and --help/--version are routine.")


def _cloud_rule(base: str):
    def rule(args: list[str], stdin: list[str]) -> Verdict | None:
        if any(a in ("--version", "--help", "-h", "-version", "-v") for a in args[:2]):
            return None
        pos = _positionals(args, {"--profile", "--region", "--output", "--query", "--project", "--zone", "--namespace", "-n", "--context", "--kubeconfig", "-c", "--filter", "--format"})
        strict_empty_ok = base in ("aws", "gcloud", "az", "terraform", "tofu", "terragrunt", "kubectl", "oc", "helm", "gsutil", "pulumi")
        if not pos:
            return None if strict_empty_ok else _cloud_verdict(base, pos)
        if base == "aws":
            svc, verb = pos[0], (pos[1] if len(pos) > 1 else "")
            ok = svc == "help" or (svc == "s3" and verb in ("ls",)) or (svc != "s3" and _readish(verb))
        elif base in ("gcloud", "az", "doctl", "hcloud", "linode-cli", "oci", "aliyun", "ibmcloud"):
            ok = _readish(pos[-1])
        elif base == "gsutil":
            ok = pos[0] in ("ls", "cat", "stat", "du", "version", "help", "hash")
        elif base in ("terraform", "tofu", "terragrunt"):
            ok = pos[0] in ("plan", "validate", "fmt", "init", "show", "version", "output", "providers", "graph", "help", "workspace-list") or (pos[0] == "state" and pos[1:2] in (["list"], ["show"]))
        elif base == "pulumi":
            ok = pos[0] in ("preview", "version", "whoami", "about", "logs") or (pos[0] == "stack" and pos[1:2] and pos[1] in ("ls", "output", "history", "graph"))
        elif base in ("kubectl", "oc"):
            ok = pos[0] in ("get", "describe", "logs", "top", "explain", "version", "diff", "api-resources", "api-versions", "cluster-info", "events") or (pos[0] == "config" and pos[1:2] and pos[1] in ("view", "get-contexts", "current-context")) or (pos[0] == "rollout" and pos[1:2] and pos[1] in ("status", "history")) or (pos[0] == "auth" and pos[1:2] == ["can-i"])
        elif base == "helm":
            ok = pos[0] in ("list", "ls", "status", "get", "show", "search", "template", "lint", "version", "history", "env", "dependency", "repo-list")
        else:
            ok = _readish(pos[0]) or pos[0] in ("whoami", "logs", "dashboard")
        return None if ok else _cloud_verdict(base, pos)

    return rule


def _remote_copy(args: list[str], stdin: list[str]) -> Verdict | None:
    for a in _positionals(args, {"-e", "-P", "-i", "-o", "-F", "-J", "-c", "-l", "-S"}):
        if re.match(r"^(rsync|scp|sftp|ssh)://|^[^/\s:.~][^/\s]*:", a):
            return _v(ActionType.PRODUCTION_DEPLOY, "remote-copy", "Copying files to a remote host is a deploy-like action.")
    return None


_RULES: dict = {
    "git": _git, "gh": _gh, "curl": _curl, "wget": _wget, "http": _httpie, "https": _httpie, "xh": _httpie,
    "httpie": _httpie, "nc": _netcat, "ncat": _netcat, "netcat": _netcat, "socat": _netcat, "telnet": _netcat,
    "sendmail": _mail, "mail": _mail, "mailx": _mail, "mutt": _mail, "msmtp": _mail, "ssmtp": _mail, "swaks": _mail,
    "s-nail": _mail, "osascript": _osascript, "launchctl": _launchctl, "systemctl": _systemctl, "svc.sh": _svc,
    "scp": _remote_copy, "rsync": _remote_copy, "sftp": _remote_copy,
    "sc": lambda a, s: _sc_exe(a, s), "schtasks": lambda a, s: _schtasks(a, s),
}
for _b in _PUBLISH:
    _RULES[_b] = _publish_rule(_b)
for _b in ("aws", "gcloud", "gsutil", "az", "doctl", "hcloud", "linode-cli", "oci", "aliyun", "ibmcloud", "heroku",
           "flyctl", "fly", "vercel", "netlify", "railway", "render", "wrangler", "firebase", "supabase", "stripe",
           "pulumi", "terraform", "tofu", "terragrunt", "kubectl", "oc", "helm", "eksctl", "sam", "cdk", "serverless",
           "sls", "ansible", "ansible-playbook", "packer"):
    _RULES[_b] = _cloud_rule(_b)
# `docker`/`helm` appear in both tables: publish verbs first, then (for helm) the cloud rule.
_helm_pub, _helm_cloud = _publish_rule("helm"), _cloud_rule("helm")
_RULES["helm"] = lambda a, s: _helm_pub(a, s) or _helm_cloud(a, s)
_uv_pub = _publish_rule("uv")
_RULES["uv"] = _uv_pub


# --------------------------------------------------------------------------- PowerShell (ADR-0023)
#
# Claude Code on Windows runs shell commands through a `PowerShell` tool as well as `Bash`. The
# commands below are split with a PowerShell-aware parser, mapped to what they really run
# (aliases, the `&` call operator, Start-Process, Invoke-Expression, powershell -Command, cmd /c,
# wsl) and then judged by the same rules as Bash, plus rules for PowerShell's own cmdlets.

BLOCK = "\x01"  # marks a literal { script block }: its body is parsed and checked where it stands
_PS_SQ = "'‘’‚‛"  # PowerShell accepts typographic quotes as quotes
_PS_DQ = '"“”„'
_PS_DASHES = "–—―"  # ... and en/em dashes as the parameter dash
_PS_END = " \t\r\n;|&(){}<>"


class _PsParser:
    """Quote-aware PowerShell splitter: statements, pipelines, ( ) $( ) @( ) groups, { } blocks, here-strings."""

    def __init__(self, s: str, i: int = 0, depth: int = 0):
        if depth > MAX_DEPTH:
            raise ParseError("nesting too deep")
        self.s, self.i, self.depth = s, i, depth
        self.cmds: list[Cmd] = []
        self.cur = Cmd()

    def end(self) -> None:
        if self.cur.words or self.cur.redirs:
            self.cmds.append(self.cur)
        self.cur = Cmd()

    def run(self, close: str | None = None) -> None:
        s, n = self.s, len(self.s)
        while self.i < n:
            c = s[self.i]
            nx = s[self.i + 1 : self.i + 2]
            if c in " \t\r":
                self.i += 1
            elif c == "`" and nx in ("\n", "\r"):
                self.i += 2 if s[self.i + 1 : self.i + 3] != "\r\n" else 3
            elif c in "\n;":
                self.i += 1
                self.end()
            elif c == "#":
                j = s.find("\n", self.i)
                self.i = n if j < 0 else j
            elif c == "<" and nx == "#":
                j = s.find("#>", self.i + 2)
                if j < 0:
                    raise ParseError("unterminated block comment")
                self.i = j + 2
            elif c == "|":
                self.i += 2 if nx == "|" else 1
                self.end()
            elif c == "&":
                if nx == "&":
                    self.i += 2
                    self.end()
                elif self.cur.words:  # trailing `&`: run the pipeline as a background job
                    self.i += 1
                    self.end()
                else:  # call operator
                    self.i += 1
                    self.cur.words.append("&")
            elif c in "({":
                self.i += 1
                self.i = self._group(self.i, ")" if c == "(" else "}")
                self.cur.words.append(SUB if c == "(" else BLOCK)
            elif c in ")}":
                if c != close:
                    raise ParseError("unbalanced bracket")
                self.i += 1
                self.end()
                return
            elif c in "<>":
                self._redirect()
            else:
                w = self._word()
                if (w.isdigit() or w == "*") and self.i < n and s[self.i] == ">":
                    continue  # stream number such as the 2 in 2>&1, or *>
                self.cur.words.append(w)
        if close:
            raise ParseError("unclosed bracket")
        self.end()

    def _group(self, start: int, close: str) -> int:
        p = _PsParser(self.s, start, self.depth + 1)
        p.run(close)
        self.cmds.extend(p.cmds)
        return p.i

    def _redirect(self) -> None:
        s, n = self.s, len(self.s)
        while self.i < n and s[self.i] in "<>":
            self.i += 1
        if s[self.i : self.i + 1] == "&":  # 2>&1
            self.i += 1
            while self.i < n and s[self.i].isdigit():
                self.i += 1
            return
        while self.i < n and s[self.i] in " \t":
            self.i += 1
        if self.i < n and s[self.i] not in _PS_END:
            self.cur.redirs.append(self._word())

    def _word(self) -> str:
        s, n = self.s, len(self.s)
        out: list[str] = []
        while self.i < n:
            c = s[self.i]
            nx = s[self.i + 1 : self.i + 2]
            if c in _PS_END:
                break
            if c == "`":
                if nx in ("\n", "\r"):
                    break
                out.append(nx)
                self.i += 2
            elif c in _PS_SQ:
                self._squote(out)
            elif c in _PS_DQ:
                self._dquote(out)
            elif c == "$" and nx == "(":
                out.append(SUB)
                self.i = self._group(self.i + 2, ")")
            elif c == "$" and nx == "{":
                j = s.find("}", self.i + 2)
                if j < 0:
                    raise ParseError("unterminated ${...}")
                out.append(s[self.i : j + 1])
                self.i = j + 1
            elif c == "@" and nx in ("(", "{"):
                out.append(SUB)
                self.i = self._group(self.i + 2, ")" if nx == "(" else "}")
            elif c == "@" and nx and nx in _PS_SQ + _PS_DQ and not out and self._herestring(out):
                pass
            else:
                out.append(c)
                self.i += 1
        return "".join(out)

    def _squote(self, out: list[str]) -> None:
        s, n = self.s, len(self.s)
        self.i += 1
        while True:
            if self.i >= n:
                raise ParseError("unterminated quote")
            c = s[self.i]
            if c in _PS_SQ:
                if s[self.i + 1 : self.i + 2] in tuple(_PS_SQ) and s[self.i + 1 : self.i + 2]:
                    out.append("'")  # '' is a literal quote
                    self.i += 2
                    continue
                self.i += 1
                return
            out.append(c)
            self.i += 1

    def _dquote(self, out: list[str]) -> None:
        s, n = self.s, len(self.s)
        self.i += 1
        while True:
            if self.i >= n:
                raise ParseError("unterminated quote")
            c = s[self.i]
            nx = s[self.i + 1 : self.i + 2]
            if c in _PS_DQ:
                if nx and nx in _PS_DQ:
                    out.append('"')
                    self.i += 2
                    continue
                self.i += 1
                return
            if c == "`":
                out.append(nx)
                self.i += 2
            elif c == "$" and nx == "(":
                out.append(SUB)
                self.i = self._group(self.i + 2, ")")
            else:
                out.append(c)
                self.i += 1

    def _herestring(self, out: list[str]) -> bool:
        """@'...'@ or @"..."@: the opening quote must end its line. Returns False if this is not one."""
        s = self.s
        m = re.match(r"@([" + _PS_SQ + _PS_DQ + r"])[ \t]*\r?\n", s[self.i :])
        if not m:
            return False
        quote = m.group(1)
        body_start = self.i + m.end()
        end = re.search(r"(?m)^[ \t]*[" + re.escape(quote) + r"]@", s[body_start:])
        if not end:
            raise ParseError("unterminated here-string")
        body = s[body_start : body_start + end.start()].rstrip("\r\n")
        self.i = body_start + end.end()
        out.append(body)
        if quote in _PS_DQ:  # expandable: $( ) inside runs
            k = 0
            while (j := body.find("$(", k)) >= 0:
                p = _PsParser(body, j + 2, self.depth + 1)
                p.run(")")
                self.cmds.extend(p.cmds)
                k = p.i
        return True


def check_powershell(command: str) -> Verdict | None:
    """Return a Verdict if the PowerShell command crosses an approval gate (or cannot be verified), else None."""
    return _ps_check_text(command, 0)


# .NET and COM routes that a command-line parser cannot follow.
_PS_DYNAMIC = re.compile(
    r"(?i)scriptblock\]::create|\bnewscriptblock\b|\.invokescript\s*\(|\.addscript\s*\(|\[powershell\]::create|"
    r"\bprocess\]?(::|\.)start\s*\(|processstartinfo|wscript\.shell|shell\.application|\bshellexecute"
)
_PS_NET_WRITE = re.compile(
    r"(?i)\.upload(string|data|file|values)(async|taskasync)?\s*\(|\.(post|put|patch|delete|send)async\s*\(|"
    r"net\.mail\b|smtpclient|net\.sockets|tcpclient|udpclient|clientwebsocket|outlook\.application|"
    r"\.getrequeststream\s*\("
)
_PS_FILE_API = re.compile(
    r"(?i)\[(system\.)?io\.(file|fileinfo|directory|streamwriter)\]|io\.streamwriter|"
    r"\.(writealltext|writealllines|writeallbytes|appendalltext|appendalllines|moveto|copyto|delete)\s*\("
)


def _ps_check_text(text: str, depth: int) -> Verdict | None:
    if depth > MAX_DEPTH:
        return _unverifiable("nesting too deep")
    if _PS_DYNAMIC.search(text):
        return _unverifiable("PowerShell builds or starts code at run time (ScriptBlock::Create, Process.Start, WScript.Shell, ...)")
    if _PS_NET_WRITE.search(text):
        return _v(ActionType.THIRD_PARTY_COMMUNICATION, "dotnet-network", ".NET/COM code that uploads, posts, mails or opens sockets is outbound communication.")
    if _SETTINGS_PATH.search(text) and _PS_FILE_API.search(text):
        return _v(None, "guard-tamper", "This command touches Claude Code settings or the approval hook itself, which the guard protects.")
    try:
        p = _PsParser(text, 0, depth)
        p.run()
    except ParseError as exc:
        return _unverifiable(f"PowerShell parse error ({exc})")
    for c in p.cmds:
        v = _ps_check_words(list(c.words), c.redirs, c.stdin, depth)
        if v:
            return v
    return None


_PS_KEYWORDS = frozenset(
    "if elseif else foreach for while do until switch try catch finally return throw trap exit break continue "
    "begin process end dynamicparam param clean -not !".split()
)
_PS_DEFINERS = frozenset({"function", "filter", "workflow", "configuration", "class", "enum"})
_PS_ASSIGN_OPS = frozenset({"=", "+=", "-=", "*=", "/=", "%=", "??="})
_PS_ASSIGN = re.compile(r"^(?:\[[^\]]*\])*\$[^\s=]*?(?:[+\-*/%]|\?\?)?=(?!=)(.*)$", re.S)
_PS_ALIASES = {
    "iwr": "invoke-webrequest", "irm": "invoke-restmethod", "iex": "invoke-expression", "saps": "start-process",
    "start": "start-process", "icm": "invoke-command", "sajb": "start-job", "sc": "set-content",
    "ac": "add-content", "gc": "get-content", "type": "get-content", "cat": "get-content", "ri": "remove-item",
    "rm": "remove-item", "del": "remove-item", "erase": "remove-item", "rd": "remove-item", "rmdir": "remove-item",
    "mv": "move-item", "move": "move-item", "mi": "move-item", "cp": "copy-item", "copy": "copy-item",
    "cpi": "copy-item", "ni": "new-item", "rni": "rename-item", "ren": "rename-item", "clc": "clear-content",
    "spsv": "stop-service", "sasv": "start-service", "echo": "write-output", "write": "write-output",
    "%": "foreach-object", "foreach": "foreach-object", "?": "where-object", "where": "where-object",
    "sls": "select-string", "gci": "get-childitem", "dir": "get-childitem", "ls": "get-childitem",
    "gi": "get-item", "ii": "invoke-item",
}
_PS_SERVICE_WRITE = frozenset(
    "stop-service restart-service start-service set-service new-service remove-service suspend-service "
    "resume-service register-scheduledtask unregister-scheduledtask disable-scheduledtask enable-scheduledtask "
    "stop-scheduledtask start-scheduledtask set-scheduledtask".split()
)
_PS_CLOUD = re.compile(
    r"^(?!(get|test|find|show|measure|resolve|select|format|out|compare|search|wait|watch|convertto|convertfrom)-)"
    r"[a-z]+-(az|ec2|s3|iam|cfn|ecs|eks|rds|ddb|sqs|sns|ssm|kms|efs|elb2?|r53|gce|gcs)[a-z0-9]"
)


def _ps_check_words(words: list[str], redirs: list[str], stdin: list[str], depth: int) -> Verdict | None:
    if depth > MAX_DEPTH:
        return _unverifiable("nesting too deep")
    words = [("-" + w[1:]) if w[:1] in _PS_DASHES else w for w in words if w != "--%"]
    while words:  # keywords, definitions and assignments lead to the command they run
        w0 = words[0]
        if w0.lower() in _PS_KEYWORDS:
            words = words[1:]
        elif w0.lower() in _PS_DEFINERS:
            words = words[2:]
        elif len(words) > 1 and words[1] in _PS_ASSIGN_OPS and re.match(r"^(\[[^\]]*\])*\$", w0):
            words = words[2:]
        elif m := _PS_ASSIGN.match(w0):
            words = ([m.group(1)] if m.group(1) else []) + words[1:]
        else:
            break
    if not words:
        return None
    name = words[0]
    if name in ("&", "."):
        if len(words) < 2:
            return _unverifiable("a call operator with nothing to call")
        name, words = words[1], words[1:]
        if name == BLOCK:
            return None  # `& { ... }`: the block body was parsed and is checked on its own
        if SUB in name or "$" in name:
            return _unverifiable("the call operator runs a command named by a variable or expression")
    elif name[:1] in "$[-!" or SUB in name or BLOCK in name or re.search(r"[\s*?\[{}]", name):
        # An expression (variable, type, group, quoted string), not a command. Any command inside a
        # group was parsed and is checked on its own; only a redirect target is left to check.
        return _tamper("write-output", [], redirs)
    low = re.split(r"[\\/]", name)[-1].lower()
    native = low.endswith((".exe", ".cmd", ".bat", ".com"))
    canon = low if native else _PS_ALIASES.get(low, low)
    args = words[1:]

    v = None
    if canon in ("invoke-webrequest", "invoke-restmethod"):
        v = _ps_http(args)
    elif canon in ("curl", "wget"):  # Windows PowerShell 5.1: aliases of Invoke-WebRequest; pwsh: the real tools
        v = _ps_http(args) or _RULES[canon](args, stdin)
    elif canon == "invoke-expression":
        return _ps_iex(args, depth)
    elif canon == "start-process":
        v = _ps_start_process(args, depth)
    elif canon.startswith("send-"):
        v = _v(ActionType.THIRD_PARTY_COMMUNICATION, "ps-send", f"`{canon}` sends a message to real third parties.")
    elif canon.startswith("publish-"):
        v = _v(ActionType.PRODUCTION_DEPLOY, "package-publish", f"`{canon}` publishes a module, script or app.")
    elif canon in _PS_SERVICE_WRITE:
        v = _ps_service(canon, args)
    elif _PS_CLOUD.match(canon):
        gate = ActionType.PRODUCTION_DEPLOY if canon.startswith(("install-", "deploy-")) else ActionType.SPEND_OR_ACCOUNT_CHANGE
        v = _v(gate, "cloud-cmdlet", f"`{canon}` can deploy to production or spend/modify real cloud resources. Only Get-/Test-style cmdlets are routine.")
    if v:
        return v
    # Native programs and everything else: the shared rules (git, gh, npm, cloud CLIs, tamper, ...).
    return _check_words([name if native else canon, *args], redirs, stdin, depth + 1)


def _ps_name(a: str) -> str | None:
    """`-Method:Post` -> 'method'; not a parameter -> None."""
    if len(a) < 2 or a[0] != "-" or a[1] == "-":
        return None
    return a[1:].split(":", 1)[0].lower()


def _ps_value(args: list[str], i: int) -> tuple[str, int]:
    if ":" in args[i]:
        return args[i].split(":", 1)[1], i + 1
    return (args[i + 1] if i + 1 < len(args) else ""), i + 2


def _is(name: str, full: str, min_len: int = 2) -> bool:
    return len(name) >= min_len and full.startswith(name)


_IWR_VALUE_PARAMS = (
    "uri", "url", "method", "body", "infile", "outfile", "headers", "contenttype", "useragent", "websession",
    "sessionvariable", "credential", "proxy", "proxycredential", "timeoutsec", "maximumredirection",
    "maximumretrycount", "retryintervalsec", "transferencoding", "certificate", "certificatethumbprint", "form",
    "custommethod", "authentication", "token", "sslprotocol", "httpversion", "connectiontimeoutseconds",
    "operationtimeoutseconds", "responseheadersvariable", "statuscodevariable", "maximumfollowrellink", "unixsocket",
)
_READ_METHODS = ("GET", "HEAD", "OPTIONS", "DEFAULT", "TRACE")


def _ps_http(args: list[str]) -> Verdict | None:
    if _COMM_ENDPOINT.search(" ".join(args)):
        return _v(ActionType.THIRD_PARTY_COMMUNICATION, "http-comm-endpoint", "That endpoint sends messages to real third parties.")
    if any(re.match(r"^@\w", a) for a in args):
        return _unverifiable("web request parameters come from a splatted variable")
    write, urls, i = False, [], 0
    while i < len(args):
        name = _ps_name(args[i])
        if name is None:
            urls.append(args[i])
            i += 1
            continue
        if _is(name, "method") or _is(name, "custommethod"):
            val, i = _ps_value(args, i)
            write |= SUB in val or "$" in val or val.strip("'\"").upper() not in _READ_METHODS
        elif _is(name, "body", 1) or _is(name, "infile") or _is(name, "form", 3):
            write = True
            i = _ps_value(args, i)[1]
        elif name in ("uri", "url", "ur"):
            val, i = _ps_value(args, i)
            urls.append(val)
        elif any(_is(name, p) for p in _IWR_VALUE_PARAMS):
            i = _ps_value(args, i)[1]
        else:
            i += 1
    if not write:
        return None
    hosts = _hosts(urls)
    if hosts and all(_LOOPBACK.match(h) for h in hosts):
        return None
    return _v(ActionType.THIRD_PARTY_COMMUNICATION, "http-write", "A POST/PUT/PATCH/DELETE (or upload) to a non-local host is outbound communication.")


def _ps_iex(args: list[str], depth: int) -> Verdict | None:
    words = [a for a in args if not (_ps_name(a) and _is(_ps_name(a), "command", 1))]
    if not words:
        return _unverifiable("Invoke-Expression evaluates code from the pipeline")
    text = " ".join(words)
    if SUB in text or BLOCK in text or "$" in text:
        return _unverifiable("Invoke-Expression of a value built from a variable or expression")
    return _ps_check_text(text, depth + 1)


_SAPS_VALUE_PARAMS = ("credential", "workingdirectory", "redirectstandarderror", "redirectstandardinput",
                      "redirectstandardoutput", "windowstyle", "verb", "environment")


def _ps_start_process(args: list[str], depth: int) -> Verdict | None:
    file = argl = None
    pos: list[str] = []
    i = 0
    while i < len(args):
        name = _ps_name(args[i])
        if name is None:
            pos.append(args[i])
            i += 1
        elif _is(name, "filepath", 1) or name in ("path", "pspath"):
            file, i = _ps_value(args, i)
        elif _is(name, "argumentlist", 1) or name == "args":
            argl, i = _ps_value(args, i)
        elif any(_is(name, p) for p in _SAPS_VALUE_PARAMS):
            i = _ps_value(args, i)[1]
        else:
            i += 1
    if file is None and pos:
        file = pos.pop(0)
    if argl is None and pos:
        argl = pos.pop(0)
    if not file:
        return None
    if SUB in file or BLOCK in file or "$" in file:
        return _unverifiable("Start-Process runs a program named by a variable or expression")
    if argl and (SUB in argl or "$" in argl):
        base = _norm(file)
        if base in _RULES or base in _SHELLS or base in _INTERPRETERS or base in ("powershell", "pwsh", "cmd", "wsl"):
            return _unverifiable(f"Start-Process runs {base} with arguments built from a variable or expression")
        return None
    extra = [w for w in re.split(r"[,\s]+", argl or "") if w]
    return _ps_check_words([file, *extra], [], [], depth + 1)


def _ps_service(canon: str, args: list[str]) -> Verdict | None:
    targets = [a for a in args if not a.startswith("-")]
    if canon in ("start-service", "restart-service", "start-scheduledtask") and targets and all("alfred" in t.lower() for t in targets):
        return None
    return _v(ActionType.PRODUCTION_DEPLOY, "windows-service", f"`{canon}` changes a Windows service or scheduled task beyond the standing alfred restart permission.")


_SC_READ = frozenset("query queryex qc qdescription qfailure qfailureflag qsidtype qprivs qtriggerinfo qpreferrednode "
                     "qmanagedaccount qprotection getdisplayname getkeyname enumdepend sdshow showsid /?".split())


def _sc_exe(args: list[str], stdin: list[str]) -> Verdict | None:
    pos = [a for a in args if not a.startswith("\\\\")]  # an optional \\server comes first
    verb = pos[0].lower() if pos else ""
    if not verb or verb in _SC_READ:
        return None
    if verb == "start" and len(pos) > 1 and "alfred" in pos[1].lower():
        return None
    return _v(ActionType.PRODUCTION_DEPLOY, "windows-service", f"`sc {verb}` changes a Windows service beyond the standing alfred restart permission.")


def _schtasks(args: list[str], stdin: list[str]) -> Verdict | None:
    low = [a.lower() for a in args]
    if not low or "/query" in low or "/?" in low:
        return None
    changes = any(a in low for a in ("/create", "/delete", "/change", "/end"))
    if "/run" in low and not changes and any("alfred" in a for a in low):
        return None
    return _v(ActionType.PRODUCTION_DEPLOY, "windows-service", "Creating, changing, ending or running a scheduled task changes a production service.")


_PWSH_VALUE_PARAMS = ("executionpolicy", "windowstyle", "workingdirectory", "configurationname", "outputformat",
                      "inputformat", "settingsfile", "psconsolefile", "custompipename")


def _ps_shell(args: list[str], stdin: list[str], depth: int) -> Verdict | None:
    """powershell.exe / pwsh: judge the command they are given."""
    i = 0
    while i < len(args):
        a = args[i]
        is_opt = len(a) > 1 and (a[0] == "-" or a[0] == "/" and "/" not in a[1:])  # /Command, but not /a/b.ps1
        name = a[1:].split(":", 1)[0].lower() if is_opt else None
        if name is None:  # Windows PowerShell runs a bare argument as a command; pwsh as a script file
            if a == "-":
                break  # read commands from stdin
            if a.lower().endswith(".ps1"):
                return None  # the script body is not inspected (known gap, like `bash script.sh`)
            return _ps_check_text(" ".join(args[i:]), depth + 1)
        if name == "c" or _is(name, "command"):
            rest = args[i + 1 :]
            if not rest or rest == ["-"]:
                break
            return _ps_check_text(" ".join(rest), depth + 1)
        if name == "ep" or _is(name, "executionpolicy", 2) and name.startswith("ex"):
            i += 2
        elif _is(name, "encodedcommand", 1):
            try:
                import base64

                text = base64.b64decode(args[i + 1], validate=True).decode("utf-16-le")
            except (IndexError, ValueError, UnicodeError):
                return _unverifiable("an -EncodedCommand that does not decode")
            return _ps_check_text(text, depth + 1)
        elif name == "f" or _is(name, "file"):
            if args[i + 1 : i + 2] == ["-"]:
                break
            return None  # script file: not inspected (known gap)
        elif name in ("?", "h", "help", "-help"):
            return None
        elif _is(name, "version", 1):
            if not args[i + 1 : i + 2] or not re.fullmatch(r"[\d.]+", args[i + 1]):
                return None  # pwsh -Version prints the version
            i += 2
        elif any(_is(name, p) for p in _PWSH_VALUE_PARAMS):
            i += 2
        else:
            i += 1
    for body in stdin:
        v = _ps_check_text(body, depth + 1)
        if v:
            return v
    if stdin:
        return None
    return _unverifiable("PowerShell is reading commands from a pipe or stdin")


def _cmd_shell(args: list[str], depth: int) -> Verdict | None:
    """cmd.exe /c ... : cmd's own syntax is close enough to the Bash parser for chains and quotes."""
    for i, a in enumerate(args):
        low = a.lower()
        if low[:2] in ("/c", "/k", "/r"):
            rest = ([a[2:]] if len(a) > 2 else []) + args[i + 1 :]
            text = " ".join(rest).replace("^", "")  # ^ is cmd's escape character
            return _check_string(text, depth) if text.strip() else None
        if low == "/?":
            return None
    return _unverifiable("cmd is reading commands from a pipe or stdin")


_WSL_VALUE_OPTS = frozenset({"-d", "--distribution", "-u", "--user", "--cd", "--shell-type", "--distribution-id"})


def _wsl(args: list[str], stdin: list[str], depth: int) -> Verdict | None:
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("-e", "--exec", "--"):
            return _check_words(args[i + 1 :], [], stdin, depth + 1)
        if a in _WSL_VALUE_OPTS:
            i += 2
        elif a.startswith("-"):
            return None  # management: --list, --status, --shutdown, --install, -l, ...
        else:
            return _check_string(" ".join(args[i:]), depth)
    if stdin:
        for body in stdin:
            v = _check_string(body, depth)
            if v:
                return v
        return None
    return _unverifiable("wsl opens a shell that reads from a pipe or stdin")


# --------------------------------------------------------------------------- hook entry point


def main(argv: list[str] | None = None, stdin=None, stderr=None) -> int:
    stdin = stdin or sys.stdin
    stderr = stderr or sys.stderr

    def block(v: Verdict) -> int:
        print(v.message(), file=stderr)
        return 2

    try:
        payload = json.loads(stdin.read())
        if not isinstance(payload, dict):
            return block(_unverifiable("hook input is not a JSON object"))
        tool = payload.get("tool_name")
        if tool not in ("Bash", "PowerShell"):
            return 0
        tool_input = payload.get("tool_input")
        command = tool_input.get("command") if isinstance(tool_input, dict) else None
        if not isinstance(command, str):
            return block(_unverifiable(f"the {tool} tool call has no command string"))
        if not command.strip():
            return 0
        verdict = check(command) if tool == "Bash" else check_powershell(command)
    except Exception as exc:  # fail closed on any bug or odd input
        return block(_unverifiable(f"hook error {type(exc).__name__}"))
    if verdict is None:
        return 0
    if verdict.gate is not None and not requires_approval(verdict.gate):
        return 0
    return block(verdict)


if __name__ == "__main__":
    sys.exit(main())
