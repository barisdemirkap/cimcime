#!/usr/bin/env python3
"""Claude Code PreToolUse hook (Bash matcher) that enforces Cimcime's approval_gate (ADR-0001, ADR-0016).

This is a guard against model mistakes, not a security boundary. A same-user process can always
bypass it (see docs/approval-hook.md for the known bypasses).

Contract (Claude Code hooks): the tool call arrives as JSON on stdin. Exit 0 allows it. Exit 2
blocks it and shows stderr to the model. Any internal error, unparseable input or unverifiable
command exits 2: the hook fails closed.

Standard library only, so it can run as a plain script: `python3 -I approval_hook.py`.
"""
from __future__ import annotations

import io
import itertools
import json
import os
import posixpath
import re
import shlex
import signal
import sys
import tokenize
from dataclasses import dataclass, field
from pathlib import Path

try:
    from cimcime.approval_gate import ActionType, requires_approval
except ImportError:  # run as a bare script, package not installed
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from cimcime.approval_gate import ActionType, requires_approval

CHECKOUT = Path(__file__).resolve().parents[2]
# The published product itself, whoever runs this: only its own CI writes there (ADR-0014).
PUBLIC_MIRROR = re.compile(r"(?i)\bbarisdemirkap/cimcime(\.git)?(?![\w-])")
MAX_DEPTH = 8
SUB = "\x00"  # marks a command/process substitution inside a word: its value is unknown
VAR, QVAR = "\x01", "\x02"  # the `$` of a variable outside and inside double quotes; a literal `$` stays `$`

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
    redirs: list[str] = field(default_factory=list)  # file names; one that is only read starts with "<"
    stdin: list[str] = field(default_factory=list)  # heredoc and here-string bodies
    scope: tuple[int, ...] = ()  # the subshells around it, outermost first
    piped: bool = False  # left side of a `|`


class _Parser:
    """Quote-aware splitter. Pulls commands out of chains, subshells, substitutions and heredocs."""

    def __init__(self, s: str, i: int = 0, depth: int = 0, scope: tuple[int, ...] = ()):
        if depth > MAX_DEPTH:
            raise ParseError("nesting too deep")
        self.s, self.i, self.depth, self.scope = s, i, depth, scope
        self.cases = 0  # open `case` statements
        self.cmds: list[Cmd] = []
        self.cur = Cmd(scope=scope)
        self.pending: list[tuple[str, bool, bool, Cmd]] = []

    def end(self) -> None:
        if self.cur.words or self.cur.redirs or self.cur.stdin:
            self.cmds.append(self.cur)
        self.cur = Cmd(scope=self.scope)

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
                self.cur.piped = c == "|" and s[self.i + 1 : self.i + 2] != "|"
                self.i += 1
                self.end()
                if c == ";" and self.cases and s[self.i : self.i + 1] in (";", "&"):
                    self.i += 1
                    if s[self.i : self.i + 1] == "&":
                        self.i += 1
                    self._case_pattern()
            elif c == "(":
                if not _strip_prefix(self.cur.words) and s.startswith("((", self.i):
                    end = self._arithmetic(self.i + 2)
                    if end:
                        self.i = end
                        continue
                if self.cur.words and s[self.i - 1] == "=" and _ASSIGN.fullmatch(self.cur.words[-1]):
                    self.cur.words[-1] += SUB  # an array: `x=(a b)`
                paren += 1
                self.i += 1
                self.end()
                self.scope += (self.i,)
                self.cur.scope = self.scope
            elif c == ")":
                self.i += 1
                if paren > 0:
                    self.scope = self.scope[:-1]
                self.end()
                if paren > 0:
                    paren -= 1
                elif in_paren:
                    return
            elif c in "<>":
                self._redirect()
            elif re.match(r"\[\[\s", s[self.i : self.i + 3]) and not _strip_prefix(self.cur.words):
                self._condition()
            else:
                w = self._word()
                if w.isdigit() and self.i < n and s[self.i] in "<>":
                    continue  # file descriptor number such as the 2 in 2>&1
                self.cur.words.append(w)
                words = _strip_prefix(self.cur.words)
                if words[:1] == ["case"] and len(words) == 3 and w == "in":
                    self.cases += 1
                    self.end()
                    self._case_pattern()
                elif self.cases and w == "esac" and not words:
                    self.cases -= 1
        if in_paren:
            raise ParseError("unclosed substitution")
        self._heredocs()
        self.end()

    def _case_pattern(self) -> None:
        """Skip `a | b)`, the pattern before the commands of a case branch. A substitution in it is still read."""
        s, n = self.s, len(self.s)
        while self.i < n:
            c = s[self.i]
            if c == "#":
                j = s.find("\n", self.i)
                self.i = n if j < 0 else j
            elif c in " \t\n":
                self.i += 1
            else:
                break
        if re.match(r"esac(?!\w)", s[self.i : self.i + 5]):
            return
        if s[self.i : self.i + 1] == "(":
            self.i += 1
        while self.i < n:
            c = s[self.i]
            if c == ")":
                self.i += 1
                return
            if c in " \t|":
                self.i += 1
            elif c in "\n;&()<>":
                break
            else:
                self._word()
        raise ParseError("unclosed case pattern")

    def _condition(self) -> None:
        """Skip `[[ ... ]]`: its `&&`, `<` and `(` are not shell operators. A substitution in it is still read."""
        s, n = self.s, len(self.s)
        while self.i < n:
            if s[self.i] in " \t\n;|&()<>":
                self.i += 1
            elif self._word() == "]]":
                self.cur.words.append("[[")
                return
        raise ParseError("unclosed [[")

    def _arithmetic(self, start: int) -> int:
        """The index after `))` when the text from `start` is arithmetic, else 0: then it is read as commands."""
        s, i, level = self.s, start, 0
        cmds = len(self.cmds)
        text: list[str] = []
        while i < len(s):
            c = s[i]
            if c == ")" and not level:
                if s[i + 1 : i + 2] == ")" and not re.search(r"\w\s+-*\w*[A-Za-z_]|[;`'\"\\]", "".join(text)):
                    return i + 2
                break
            if s.startswith("$(", i):
                try:
                    i = self._sub(i + 2)
                except ParseError:
                    break
                text.append("0")
                continue
            level += (c == "(") - (c == ")")
            text.append(c)
            i += 1
        del self.cmds[cmds:]
        return 0

    def _sub(self, start: int) -> int:
        p = _Parser(self.s, start, self.depth + 1, (*self.scope, start))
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
        self._nested("".join(inner))
        self.i = i + 1

    def _nested(self, text: str) -> None:
        scope = (*self.scope, self.i)
        for c in parse(text, self.depth + 1):
            c.scope = scope + c.scope
            self.cmds.append(c)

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
        read = "<" if c == "<" and nxt != ">" else ""
        while self.i < n and s[self.i] in "<>&|":
            self.i += 1
        self._skip_ws()
        if self.i < n and s[self.i] not in "\n;|&()<>":
            w = self._word()
            if w:
                self.cur.redirs.append(read + w)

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
            p = _Parser(text, j + 2, self.depth + 1, (*self.scope, self.i, j))
            p.run(True)
            self.cmds.extend(p.cmds)
            i = p.i
        for m in re.finditer(r"`([^`]*)`", text):
            self._nested(m.group(1))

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
                    self._dollar_paren(out)
                elif nx == "'":
                    out.append(self._ansi_c())
                elif nx == '"':
                    self.i += 1
                else:
                    self._variable(out, VAR)
            elif c == "`":
                self._backtick()
                out.append(SUB)
            else:
                out.append(c)
                self.i += 1
        return "".join(out)

    def _dollar_paren(self, out: list[str]) -> None:
        end = self._arithmetic(self.i + 3) if self.s.startswith("$((", self.i) else 0
        out.append("0" if end else SUB)
        self.i = end or self._sub(self.i + 2)

    def _variable(self, out: list[str], mark: str) -> None:
        """`$` at the current index: `$name`, `${...}` as one piece, or a plain dollar sign."""
        s = self.s
        nx = s[self.i + 1 : self.i + 2]
        self.i += 1
        if nx != "{":
            out.append(mark if nx == "_" or nx.isalpha() else "$")
            return
        out.append(mark + "{")
        self.i += 1
        while self.i < len(s):
            c = s[self.i]
            if c == "}":
                out.append(c)
                self.i += 1
                return
            if c == "\\":
                out.append(s[self.i : self.i + 2])
                self.i += 2
            elif c == "'" and mark == VAR:
                j = s.find("'", self.i + 1)
                if j < 0:
                    break
                out.append(s[self.i + 1 : j])
                self.i = j + 1
            elif c == '"':
                self._dquote(out)
            elif s.startswith("$(", self.i):
                self._dollar_paren(out)
            elif c == "$":
                self._variable(out, mark)
            elif c == "`":
                self._backtick()
                out.append(SUB)
            else:
                out.append(c)
                self.i += 1
        raise ParseError("unclosed ${")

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
            text = raw.encode("utf-8").decode("unicode_escape")
        except (UnicodeError, ValueError):
            return raw
        if re.search("[\x00-\x02]", text):
            raise ParseError("control character")
        return text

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
                self._dollar_paren(out)
            elif c == "$":
                self._variable(out, QVAR)
            elif c == "`":
                self._backtick()
                out.append(SUB)
            else:
                out.append(c)
                self.i += 1


def parse(command: str, depth: int = 0) -> list[Cmd]:
    if re.search("[\x00-\x02]", command):
        raise ParseError("control character")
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
_RESERVED = frozenset({"{", "}", "!", "if", "then", "else", "elif", "fi", "do", "done", "while", "until", "esac",
                       "noglob", "nocorrect", "coproc"})
_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\+?=")
_SHELLS = frozenset({"bash", "sh", "zsh", "dash", "ksh", "fish", "ash"})
_INTERPRETERS = frozenset({"python", "node", "nodejs", "deno", "bun", "ruby", "perl", "php", "lua"})
_OPT_VALUES = {
    "sudo": {"-u", "-g", "-h", "-p", "-C", "-D", "-R", "-T", "-U", "-r", "-t", "--user", "--group", "--host", "--prompt", "--close-from",
             "--chdir", "--chroot", "--command-timeout", "--other-user", "--role", "--type"},
    "doas": {"-u", "-C"},
    "env": {"-u", "-C", "-P", "-a", "--unset", "--chdir", "--argv0"},
    "nice": {"-n", "--adjustment"},
    "ionice": {"-c", "-n", "-p", "--class", "--classdata", "--pid"},
    "timeout": {"-s", "-k", "--signal", "--kill-after"},
    "stdbuf": {"-i", "-o", "-e", "--input", "--output", "--error"},
    "xargs": {"-I", "-J", "-n", "-P", "-d", "-L", "-R", "-S", "-s", "-E", "-a", "--max-args", "--max-procs", "--delimiter", "--max-chars",
              "--arg-file", "--process-slot-var"},
    "watch": {"-n", "-q", "-s", "--interval", "--equexit", "--shotsdir"},
    "exec": {"-a"},
    "caffeinate": {"-t", "-w"},
    "time": {"-o", "-f", "--output", "--format"},
    "arch": {"-arch", "-d", "-e"},
}
_SIMPLE_WRAPPERS = frozenset(
    {"sudo", "doas", "env", "nohup", "nice", "ionice", "timeout", "stdbuf", "xargs", "watch", "exec", "builtin",
     "command", "setsid", "caffeinate", "unbuffer", "chronic", "time", "arch"}
)
_UV_VALUE_OPTS = {"--with", "--python", "-p", "--directory", "--project", "--env-file", "--extra", "--group",
                  "--package", "--from", "--with-requirements", "--with-editable", "--index", "-w"}

_OPT_VALUES["uvx"] = _UV_VALUE_OPTS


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


def _opt_len(name: str, a: str) -> int:
    """2 when the option `a` of the wrapper takes the next argument as its value, also in `-nu root` or `--us root`, else 1."""
    vals = _OPT_VALUES.get(name, set())
    if a in vals:
        return 2
    if a.startswith("--"):
        return 2 if "=" not in a and any(v.startswith(a) for v in vals) else 1
    if name != "arch":  # `arch -arm64e` is one word
        for i, ch in enumerate(a[1:], 2):
            if f"-{ch}" in vals:
                return 2 if i == len(a) else 1
    return 1


def _env_split(args: list[str]) -> str | None:
    """The command line of `env -S'git push' -f`, None without that option."""
    i = 0
    while i < len(args) and args[i] != "--":
        a = args[i]
        name, eq, value = a.partition("=")
        short = re.fullmatch(r"-[i0v]*S(.*)", a, re.S)
        if short or len(name) > 2 and "--split-string".startswith(name):
            text = short.group(1) if short else value
            following = args[i + 1 :]
            if not text and not eq:
                text, following = "".join(following[:1]), following[1:]
            return " ".join(["env", text, *map(shlex.quote, following)])
        if a.startswith("-") and len(a) > 1:
            i += _opt_len("env", a)
        elif a == "-" or _ASSIGN.match(a):
            i += 1
        else:
            break
    return None


def _skip_opts(name: str, args: list[str]) -> list[str]:
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--":
            i += 1
            break
        if a.startswith("-") and len(a) > 1:
            i += _opt_len(name, a)
            continue
        if name == "env" and (a == "-" or _ASSIGN.match(a)):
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
    base = os.path.basename(name).lower()
    base = re.sub(r"(?<=\w)(@|[=~<>!]=).*", "", base)  # `uvx tool@latest`, `pipx run tool==1.2`
    if base.endswith(".exe"):
        base = base[:-4]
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
        return _skip_opts("uvx" if base == "uvx" else "x", args) if base != "npx" else _skip_npx(args)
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


def check(command: str, cwd: str = "") -> Verdict | None:
    """Return a Verdict if the command crosses an approval gate (or cannot be verified), else None.
    `cwd` is the folder the command starts in: a relative path is judged from there."""
    _GH_REPO.clear()
    _CWD[:] = [cwd]
    try:
        cmds = parse(command)
    except ParseError as exc:
        return _unverifiable(f"shell parse error ({exc})")
    return _check_cmds(cmds, 0)


_GH_REPO: list[str] = []  # what the command being checked sets GH_REPO to: gh writes there as with `-R`
_CWD: list[str] = [""]  # the folder the command being checked runs in, as far as `cd` tells


def _check_cmds(cmds: list[Cmd], depth: int) -> Verdict | None:
    variables = _Variables(cmds)
    start = _CWD[0]
    folders: list[tuple[tuple[int, ...], str]] = []
    try:
        for i, c in enumerate(cmds):
            _CWD[0] = next((d for scope, d in reversed(folders) if scope == c.scope[: len(scope)]), start)
            for n, (words, redirs, stdin) in enumerate(variables.expand(i, c)):
                _GH_REPO.extend(w.partition("=")[2] for w in words if w.startswith(("GH_REPO=", "GH_REPO+=")))
                v = (_check_words(words, redirs, stdin, depth) or _git_environment(words) or _xargs(words, cmds[i:])
                     or _xargs_printed(words, i, cmds, variables, depth) or _substituted(words, redirs, i, cmds, variables, depth))
                if v:
                    return v
                moved = _strip_prefix(words)
                if (moved[:2] == ["cd", "-"] or moved[:1] == ["popd"]) and not n:
                    folders.append((c.scope, folders[-2][1] if len(folders) > 1 else start))
                elif moved[:1] in (["cd"], ["pushd"]) and not n:
                    to = ([a for a in moved[1:] if not re.fullmatch(r"-[A-Za-z]*|--", a)] or ["~"])[0]
                    folders.append((c.scope, to if to.startswith(("/", "~", "$", SUB)) else posixpath.join(_CWD[0], to)))
    finally:
        _CWD[0] = start
    return None


class _Variables:
    """Values that the command line itself gives its variables, so that `S=/x; $S/run.sh` is judged as `/x/run.sh`.

    Only a plain `$name` or `${name}` is replaced. Every value the name can have is tried and one bad value blocks. A
    name that is not set before its use, or not in this command line, stays `$name`: unknown, as before."""

    _USE = re.compile(f"([{VAR}{QVAR}])(?:([A-Za-z_]\\w*)(?![\\w:\\[])|\\{{([A-Za-z_]\\w*)\\}})")
    _SETTERS = frozenset({"read", "mapfile", "readarray", "printf", "getopts", "select", "let", "vared", "unset"})
    _DECLARE = frozenset({"export", "local", "declare", "typeset", "readonly"})
    _ENV = {"HOME": ["~"], "PWD": ["."], "TMPDIR": ["/tmp"]}
    MAX_VARIANTS = 128

    def __init__(self, cmds: list[Cmd]):
        self.values: dict[str, list[tuple[int, tuple[int, ...], str]]] = {}
        self.frozen = False  # an `eval` may set anything
        for i, c in enumerate(cmds):
            words = _strip_prefix(c.words)
            for m in re.finditer(r"\{([A-Za-z_]\w*):?=", "\n".join([*c.words, *c.redirs])):
                self._set(m.group(1), i, c, SUB)  # ${x:=value}
            if not words:
                for w in c.words if not c.piped else ():
                    if _ASSIGN.match(w):
                        name, _, value = w.partition("=")
                        self._set(name.rstrip("+"), i, c, SUB if name.endswith("+") else value)
                continue
            name, args = words[0], words[1:]
            if name == "for" and args:
                if args[1:2] == ["in"]:
                    for item in args[2:] or [""]:
                        self._set(args[0], i, c, item, item=True)
                else:
                    for a in args:
                        self._set(a, i, c, SUB)
            elif name in self._DECLARE:
                for a in args:
                    if _ASSIGN.match(a):
                        key, _, value = a.partition("=")
                        self._set(key.rstrip("+"), i, c, SUB if key.endswith("+") else value)
                    else:
                        self._set(a, i, c, SUB)
            elif name in self._SETTERS:
                for a in args:
                    self._set(re.split(r"\W", a)[0], i, c, SUB)
            elif name in ("eval", "builtin") and "=" in " ".join(args):
                self.frozen = True

    def _set(self, name: str, i: int, c: Cmd, value: str, item: bool = False) -> None:
        self.values.setdefault(name, []).append((i, c.scope, value if not item else "\n" + value))

    def _lookup(self, name: str, i: int, scope: tuple[int, ...], seen: tuple[str, ...]) -> list[str] | None:
        if self.frozen or name in seen or len(seen) > 5:
            return None
        found = [(at, v) for at, where, v in self.values.get(name, ()) if where == scope[: len(where)]]
        if not found:
            return self._ENV.get(name) if name not in self.values else None
        if min(at for at, _ in found) >= i:
            return None
        out: list[str] = []
        for _, value in found:
            loop_item = value.startswith("\n")
            for text in self._texts(value[1:] if loop_item else value, i, scope, (*seen, name)):
                out.append(text)
                if loop_item and VAR in value:
                    out += text.split()  # `for x in $list`
        return list(dict.fromkeys(out))

    def _texts(self, value: str, i: int, scope: tuple[int, ...], seen: tuple[str, ...]) -> list[str]:
        names = list(dict.fromkeys(m.group(2) or m.group(3) for m in self._USE.finditer(value)))
        known = {n: v for n in names if (v := self._lookup(n, i, scope, seen)) is not None}
        return [self._USE.sub(lambda m, e=env: e.get(m.group(2) or m.group(3), "$" + m.group(0)[1:]), value)
                for env in self._choices(known)]

    def _choices(self, known: dict[str, list[str]]) -> list[dict[str, str]]:
        total = 1
        for v in known.values():
            total *= len(v)
        if total <= self.MAX_VARIANTS:
            return [dict(zip(known, combo)) for combo in itertools.product(*known.values())]
        first = {n: v[0] for n, v in known.items()}
        return [{**first, n: value} for n, v in known.items() for value in v]

    def expand(self, i: int, c: Cmd) -> list[tuple[list[str], list[str], list[str]]]:
        """(words, redirects, stdin) for every value; a value with blanks once split (bash) and once whole (zsh)."""
        plain = lambda ws: [w.replace(VAR, "$").replace(QVAR, "$") for w in ws]  # noqa: E731
        names = list(dict.fromkeys(m.group(2) or m.group(3) for w in [*c.words, *c.redirs, *c.stdin] for m in self._USE.finditer(w)))
        known = {n: v for n in names if (v := self._lookup(n, i, c.scope, ())) is not None}
        if not known:
            return [(plain(c.words), plain(c.redirs), plain(c.stdin))]
        out = []
        for env in self._choices(known):
            for split in (True, False) if any(re.search(r"\s", v) for v in env.values()) else (True,):
                def put(w: str) -> str:
                    def one(m: re.Match) -> str:
                        value = env.get(m.group(2) or m.group(3))
                        if value is None:
                            return m.group(0)
                        return re.sub(r"\s+", VAR + " ", value) if split and m.group(1) == VAR else value
                    return self._USE.sub(one, w)

                words = []
                for w in c.words:
                    text = put(w)
                    if _ASSIGN.match(w):
                        words.append(text.replace(VAR + " ", " "))
                    elif text or not w.startswith(VAR):
                        words += [t for t in text.split(VAR + " ") if t] if VAR + " " in text else [text]
                rest = [[put(w).replace(VAR + " ", " ") for w in ws] for ws in (c.redirs, c.stdin)]
                out.append((plain(words), plain(rest[0]), plain(rest[1])))
        return out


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
    if any(_protected(f) for f in redirs if not f.startswith("<")):
        return _TAMPER  # whatever writes there: `cat > file`, `(...) > file`
    words = _strip_prefix(words)
    if not words:
        return None
    name = words[0]
    if name in ("[", "[["):
        return None
    if any(ch in name for ch in (SUB, "$", "{")) or any(ch in os.path.basename(name) for ch in "*?["):
        return _unverifiable("the command name is built from a variable, glob or substitution")
    base = _norm(name)
    args = words[1:]

    # ---- wrappers: judge the command they run
    if base == "command" and any(a in ("-v", "-V") for a in args):
        return None
    if base == "env" and (line := _env_split(args)) is not None:
        return _check_string(line, depth)
    if base in _SIMPLE_WRAPPERS:
        rest = _skip_opts(base, args)
        if base == "timeout" and rest:
            rest = rest[1:]
        if base == "watch" and len(rest) == 1:
            return _check_string(rest[0], depth)
        return _check_words(rest, redirs, stdin, depth + 1)
    rest = _runner_rest(base, args)
    if rest is not None:
        rest = [re.sub(r"(?<=\w)[=~<>!]=.*", "", w) for w in rest[:1]] + rest[1:]  # `tool==1.2` is no assignment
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
    if args and all(a in ("-n", "--version", "--help") for a in args):
        return None  # `bash -n` checks the syntax and runs nothing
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
    r"\b(requests|httpx|urllib\d?(?!\.parse\b)|http\.client|httplib|aiohttp|smtplib|imaplib|ftplib|poplib|paramiko|boto3|"
    r"botocore|stripe|twilio|sendgrid|socket|telebot|nodemailer|axios|XMLHttpRequest|child_process|subprocess|"
    r"os\.system|os\.popen|Net::HTTP|LWP|IO::Socket)\b|\bfetch\s*\(|\bhttps?\.request|\bexecSync\b|\b(posix_)?spawn\w*\s*\(|"
    r"\bfrom\s+os\s+import\b(\s*\([^)]*|[^;\n]*)\b(system|popen|(posix_)?spawn\w*)\b|"
    r"\bsystem\s*\(|\bProcess\.spawn|\bgetattr\s*\([^)]*['\"](system|popen|exec\w*|spawn\w*)['\"]"
)
_RUNS_BACKTICKS = frozenset({"perl", "ruby", "php"})  # elsewhere a backtick is text (Python) or a string (Node)
# Python that can run a string as code: then its strings are read as well.
_RUNS_STRINGS = re.compile(r"\b(exec|eval|compile|getattr|globals|locals|vars|builtins|__\w+__|importlib|import_module|runpy|pickle|marshal|ctypes|"
                           r"types|code|codeop|pty|posix|cffi|modules)\b")


def _python_without_text(code: str) -> str:
    """Python source without its plain strings and comments: a word in a text that is written to a file is no
    network use. The whole source when it does not tokenize or can run a string as code."""
    keep = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(code).readline):
            if tok.type == tokenize.COMMENT:
                continue
            if tok.type == tokenize.STRING and not re.match(r"(?i)[rb]*[ft]", tok.string):
                keep.append('""')
            else:
                keep.append(tok.string)
    except (tokenize.TokenError, SyntaxError, ValueError):
        return code
    text = re.sub(r" ?\. ?", ".", " ".join(keep))
    return code if _RUNS_STRINGS.search(re.sub(r"\b__(name|file|main|init|future)__", "", text)) else text


def _own_cli_args(args: list[str]) -> list[str]:
    """What Cimcime's own command line gets from `python -Im cimcime.cli ...`, `-mcimcime.cli` or its file name."""
    for i, a in enumerate(args):
        m = re.fullmatch(r"-[A-Za-ln-z]*m(.*)", a)
        if m and (m.group(1) or "".join(args[i + 1 : i + 2])) == "cimcime.cli":
            return args[i + (1 if m.group(1) else 2) :]
        if re.search(r"(^|/)cimcime/cli\.py$", a):
            return args[i + 1 :]
    return []


def _interpreter(base: str, args: list[str], stdin: list[str], depth: int) -> Verdict | None:
    if base == "python" and "-m" in args:
        i = args.index("-m")
        if i + 1 < len(args):
            return _check_words(args[i + 1 :], [], stdin, depth + 1)
    if base == "python":
        for i, a in enumerate(args):
            if not a.startswith("-") or a == "-":
                break
            if m := re.fullmatch(r"-[bBdEiIOPqsSuvx]*m\s*(\S.*)", a):  # `-mtwine`
                return _check_words([*m.group(1).split(), *args[i + 1 :]], [], stdin, depth + 1)
        v = _cimcime(_own_cli_args(args), stdin)
        if v:
            return v
    code = list(stdin)
    for i, a in enumerate(args):
        if a in _INLINE_FLAGS and i + 1 < len(args):
            code.append(args[i + 1])
        elif base == "python" and re.fullmatch(r"-[A-Za-ln-z]*c", a) and i + 1 < len(args):
            code.append(args[i + 1])  # `python -Ic`
    for text in code:
        if _NET_CODE.search(_python_without_text(text) if base == "python" else text) or (
            base in _RUNS_BACKTICKS and "`" in text
        ):
            return _v(
                ActionType.THIRD_PARTY_COMMUNICATION,
                "inline-network-code",
                f"Inline {base} code that uses the network, mail or a subprocess cannot be verified as routine.",
            )
    pos = [p for p in _positionals(args, _INLINE_FLAGS) if p != "-"]
    if not code and not pos and not any(a in ("-h", "--help", "-V", "--version", "-v", "-i") for a in args):
        return _unverifiable(f"{base} is reading a program from a pipe or stdin")
    return None


# The files that say whose repositories are routine (`_owner`): the user's cimcime.toml, and the git config that holds
# or rewrites the `origin` of the checkout. A path, not a sentence that ends in one.
_OWNER_FILE = (r"(?i:(^(-\w)?|[/=\\])(cimcime\.toml|\.git/config(\.worktree)?|\.gitconfig|\.config/git/config)$"
               r"|\$\{?CIMCIME_CONFIG\}?$)")
_OWNER_PATH = re.compile(_OWNER_FILE)
_SETTINGS_PATH = re.compile(r"\.claude/(settings[^/\s]*\.json(?![\w.-])|hooks/)|(^|/)approval_hook\.py$|" + _OWNER_FILE)
_READONLY_FOR_TAMPER = frozenset(
    "cat less more head tail grep egrep fgrep rg ls diff cmp jq wc file stat bat python pytest cimcime".split()
)


# These only read or print what they are given; what they are redirected to is checked before.
_PATH_READERS = frozenset(
    "test echo printf find for case shasum md5 md5sum sha1sum sha256sum cksum od hexdump nl cut tac column strings "
    "realpath readlink basename dirname cimcime.cli".split()
)
_FIND_WRITES = ("-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0", "-fprintf", "-fls")
_GIT_READERS = frozenset({"diff", "log", "show", "status", "blame", "grep", "ls-files", "ls-tree", "cat-file", "rev-parse", "check-ignore"})
_GIT_INDEX = frozenset({"add", "commit"})  # they copy the file into the repository and leave it as it is
_TAMPER = _v(None, "guard-tamper", "This command touches Claude Code settings, the approval hook itself or the files that say whose "
             "repositories are routine (cimcime.toml, git config), which the guard protects. Reading them with `cat` is fine.")


def _protected(word: str) -> bool:
    """Does the word name a protected file, as written or seen from the current folder?"""
    if _SETTINGS_PATH.search(word):
        return True
    path = word.rpartition("=")[2]
    if not path or path.startswith("-") or re.search(r"\s", path):
        return False
    if not path.startswith(("/", "~", "$")):
        path = posixpath.join(_CWD[0], path)
    return bool(_SETTINGS_PATH.search(posixpath.normpath(path)))


def _without_text(args: list[str], flags: str, long: tuple[str, ...]) -> list[str]:
    """The arguments without message texts such as `-m "..."`, `-am "..."`, `--body=...`: a text names no file."""
    out, i = [], 0
    while i < len(args):
        a = args[i]
        if a == "--":
            return out + args[i:]
        if a in long or re.fullmatch(f"-[a-zA-Z]*[{flags}]", a):
            i += 2
        elif a.startswith(tuple(f"{name}=" for name in long)) or re.match(f"-[{flags}].", a):
            i += 1
        else:
            out.append(a)
            i += 1
    return out


def _sed_awk_writes(base: str, args: list[str]) -> list[str]:
    """The arguments of sed or awk that may write: all of them unless it plainly reads its input files."""
    program: list[str] = []
    i = 0
    while i < len(args) and args[i].startswith("-") and len(args[i]) > 1:
        a = args[i]
        if a == "--":
            i += 1
            break
        if base == "sed" and (m := re.fullmatch(r"-[nErsuz]*(e?)|--quiet|--silent|--regexp-extended", a)):
            if m.group(1):
                program += args[i + 1 : i + 2]
                i += 1
        elif base == "awk" and (m := re.fullmatch(r"-([Fv])(.*)", a)):
            if not m.group(2):
                i += 1
        else:
            return args  # `-i`, a program file, or an option not known here
        i += 1
    if not program:
        program = args[i : i + 1]
    if any(re.match(r"-[a-zA-Z-]", a) for a in args[i:]):
        return args  # GNU also takes options after the program
    if base == "sed":  # `w file`, also as a flag of `s`
        program += [name for text in program for name in re.findall(r"w\s*([^\s;}]+)", text)]
    if base == "awk" and re.search(r"[>|]|system|ARGV", " ".join(program)):
        return args
    return program


def _copy_writes(args: list[str]) -> list[str]:
    """`cp a b` only reads a."""
    pos = _positionals(args)
    return pos[-1:] if len(pos) > 1 and all(re.fullmatch(r"-[pRrfavnc]+", a) for a in args if a.startswith("-")) else args


_COPIERS = frozenset({"cp", "mv", "install", "ln", "rsync", "ditto", "scp"})


def _copied_into(base: str, args: list[str]) -> list[str]:
    """`cp a/config .git/` writes `.git/config`: the name each source gets in the target folder."""
    pos = _positionals(args)
    folders = []
    for a, following in zip(args, [*args[1:], ""]) if base not in ("rsync", "ditto", "scp") else ():
        name, eq, value = a.partition("=")
        if len(name) > 2 and "--target-directory".startswith(name):
            folders.append(value if eq else following)
        elif m := re.fullmatch(r"-[a-zA-Z]*?t(.*)", a):
            folders.append(m.group(1) or following)
    if len(pos) > 1:
        last = pos[-1]
        # `cp cimcime.toml /tmp/old.toml`: one source and a name with an extension that is no folder is a file
        if len(pos) > 2 or not posixpath.splitext(last)[1] or os.path.isdir(os.path.expanduser(posixpath.join(_CWD[0], last))):
            folders.append(last)
    return [posixpath.join(f, re.split(r"[/:]", p.rstrip("/"))[-1]) for f in folders if f for p in pos if p != f]


def _xargs(words: list[str], pipeline: list[Cmd]) -> Verdict | None:
    """`echo .git/config | xargs rm`: the command behind xargs gets the names that the pipe prints."""
    names = [w for w in words if _protected(w)] if pipeline[0].piped else []
    for before, c in zip(pipeline, pipeline[1:]) if names else ():
        if not before.piped:
            break
        words = _strip_prefix(c.words)
        if words and _norm(words[0]) == "xargs":
            rest = _skip_opts("xargs", words[1:]) or ["echo"]
            args = [w for a in rest[1:] for w in ([a, *names] if "{}" in a else [a])]
            if v := _tamper(_norm(rest[0]), [*args, *names], []):
                return v
    return None


def _printed(words: list[str]) -> list[str]:
    """The lines that a plain `echo` or `printf` prints, [] for another command. An unknown part becomes `$x`."""
    words = [w.replace(SUB, "$x") for w in _strip_prefix(words)]
    name = _norm(words[0]) if words else ""
    args = words[1:]
    if name == "echo":
        while args and re.fullmatch(r"-[neE]+", args[0]):
            args = args[1:]
        text = " ".join(args)
    elif name == "printf":
        args = args[1:] if args[:1] == ["--"] else args
        text = "\n".join(args[1:] if "%" in "".join(args[:1]) else args[:1])
    else:
        return []
    return [line for line in text.replace("\\n", "\n").split("\n") if line.strip()]


def _xargs_printed(words: list[str], i: int, cmds: list[Cmd], variables: _Variables, depth: int) -> Verdict | None:
    """`echo --force | xargs git push`: judge the command behind xargs with the arguments that the pipe prints."""
    lines = _printed(words) if cmds[i].piped and i + 1 < len(cmds) else []
    for behind, _, _ in variables.expand(i + 1, cmds[i + 1]) if lines else ():
        behind = _strip_prefix(behind)
        if not behind or _norm(behind[0]) != "xargs":
            continue
        rest = _skip_opts("xargs", behind[1:])
        opts = behind[1 : len(behind) - len(rest)]
        marks = []
        for a, following in zip(opts, [*opts[1:], ""]):
            if m := re.fullmatch(r"-[0rtpx]*([IJi])(.*)", a):
                marks.append(m.group(2) or (following if m.group(1) != "i" else "{}"))
            elif a.startswith("--replace"):
                marks.append(a.partition("=")[2] or "{}")
        mark = next((m for m in marks if m and any(m in a for a in rest)), None)
        if mark:
            tries = [[a.replace(mark, line) for a in rest] for line in lines]
            tries += [[w for a in rest for w in (line.split() if a == mark else [a])] for line in lines]
        else:
            printed = [w.strip("'\"") for line in lines for w in line.split()]
            tries = [[*rest, *printed], *([*rest, w] for w in printed)] if rest else []
        for t in tries:
            if v := _check_words(t, [], [], depth + 1):
                return v
    return None


def _substituted(words: list[str], redirs: list[str], i: int, cmds: list[Cmd], variables: _Variables, depth: int) -> Verdict | None:
    """`rm $(echo .git/config)`: the names that an `echo` in a substitution of this command prints."""
    if not any(SUB in w for w in [*words, *redirs]):
        return None
    scope = cmds[i].scope
    for j in range(i - 1, -1, -1):
        if len(cmds[j].scope) <= len(scope) or cmds[j].scope[: len(scope)] != scope:
            break
        for inner, _, _ in variables.expand(j, cmds[j]):
            for name in dict.fromkeys(w for line in _printed(inner) for w in line.split()):
                put = [[w.replace(SUB, name) for w in ws] for ws in (words, redirs)]
                v = _check_words(put[0], put[1], [], depth + 1)
                if v and v.rule == _TAMPER.rule:
                    return v
    return None


def _tamper(base: str, args: list[str], redirs: list[str]) -> Verdict | None:
    if base in _READONLY_FOR_TAMPER:
        return None
    if base == "git":
        sub, rest = _git_command(args)
        if not any(a.startswith("--ou") for a in rest):  # `--output=file`, also shortened
            if sub in _GIT_READERS or sub in _GIT_INDEX or sub == "config" and _git_config_reads(rest):
                return None
        if sub in ("tag", "merge", "notes", "stash"):
            args = _without_text(args, "m", ("--message",))
    elif base == "gh":
        args = _gh_without_text(args)
    elif base in ("sed", "awk"):
        args = _sed_awk_writes(base, args)
    elif base in _COPIERS:
        args = [*(_copy_writes(args) if base == "cp" else args), *_copied_into(base, args)]
    elif base == "json.tool":
        args = _positionals(args)[1:]  # the output file
    elif base in _PATH_READERS and not any(a in _FIND_WRITES for a in args):
        return None
    return _TAMPER if any(_protected(w) for w in args) else None


def _cimcime(args: list[str], stdin: list[str]) -> Verdict | None:
    if args[:1] != ["init"] or any(a in ("-h", "--help") for a in args):
        return None
    return _v(None, "owner-change", "`cimcime init` sets whose GitHub repositories count as the owner's, so an agent may not run it. "
              "The user runs it himself in a normal terminal, outside Claude Code: `cimcime init owner/name`.")


_GIT_VALUE_OPTS = frozenset({"-c", "-C", "--config-env", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--super-prefix", "--attr-source"})
_RETARGET = re.compile(r"(?i)(alias\.|remote\..*\.(push)?url\b|remote\..*\.vcs\b|url\..*insteadof|include(if\..*)?\.path\b)")
_PUSH_TARGET = re.compile(r"(?i)(remote\.pushdefault|branch\..*\.(push)?remote)$")


def _git_command(args: list[str]) -> tuple[str | None, list[str]]:
    i = 0
    while i < len(args):
        if not args[i].startswith("-"):
            return args[i], args[i + 1 :]
        i += 2 if args[i] in _GIT_VALUE_OPTS else 1
    return None, []


_CONFIG_READS = frozenset({"-l", "--list", "--get", "--get-all", "--get-regexp", "--get-urlmatch", "--get-color", "--get-colorbool"})
_CONFIG_NEUTRAL = frozenset({"--global", "--system", "--local", "--worktree", "-z", "--null", "--name-only", "--show-origin", "--show-scope",
                             "--includes", "--no-includes", "--bool", "--int", "--bool-or-int", "--path", "--expiry-date", "--all", "--regexp"})
_CONFIG_VALUES = frozenset({"-f", "--file", "--blob", "--type", "--default"})


def _git_config_reads(rest: list[str]) -> bool:
    """Git reads options only up to the first name: in `git config name value -l` the `-l` is one more argument of a write."""
    i, reads = 0, False
    while i < len(rest) and rest[i].startswith("-"):
        a = rest[i]
        if a in _CONFIG_VALUES:
            i += 1
        elif a in _CONFIG_READS:
            reads = True
        elif a not in _CONFIG_NEUTRAL and a.partition("=")[0] not in ("--file", "--blob", "--type", "--default"):
            return False
        i += 1
    pos = rest[i:]
    return reads or len(pos) == 1 and pos[0] != "edit" or pos[:1] == ["get"]


def _git_environment(words: list[str]) -> Verdict | None:
    """`GIT_CONFIG_KEY_0=remote.origin.url ... git push` is `git -c` in another form."""
    for w in words:
        m = re.match(r"GIT_CONFIG_(KEY_\d+|PARAMETERS)=(.*)", w, re.S)
        if m and (_RETARGET.search(m.group(2)) or re.search(r"(?i)pushdefault|branch\..*remote", m.group(2))):
            return _v(ActionType.PRODUCTION_DEPLOY, "git-retarget", "Git config from the environment that aliases commands or retargets a remote.")
    return None


def _git(args: list[str], stdin: list[str]) -> Verdict | None:
    for a, following in zip(args, [*args[1:], ""]):
        if not a.startswith("-"):
            break  # the subcommand, or the value of an option that is checked with it
        setting = following if a in ("-c", "--config-env") else a.partition("=")[2] if a.startswith("--config-env=") else ""
        key, _, value = setting.partition("=")
        if _RETARGET.match(key) or _PUSH_TARGET.match(key) and value != "origin":
            return _v(ActionType.PRODUCTION_DEPLOY, "git-retarget", "Per-command git config that aliases commands or retargets a remote.")
    sub, rest = _git_command(args)
    if sub == "push":
        return _git_push(rest)
    if sub == "send-email":
        return _v(ActionType.THIRD_PARTY_COMMUNICATION, "git-send-email", "git send-email mails real third parties.")
    if sub == "remote":
        pos = _positionals(rest)
        if pos[:1] and pos[0] in ("add", "set-url", "rename", "remove", "rm"):
            return _v(ActionType.PRODUCTION_DEPLOY, "git-retarget", "Changing a git remote can redirect pushes to the public mirror or another repo.")
    if sub == "config" and not _git_config_reads(rest):
        pos = _positionals(rest)
        if any(a in ("-e", "--edit") for a in rest) or pos[:1] == ["edit"]:
            return _v(ActionType.PRODUCTION_DEPLOY, "git-retarget", "Editing the whole git config can change a remote.")
        section = any(a in ("--rename-section", "--remove-section") for a in rest) or pos[:1] in (["rename-section"], ["remove-section"])
        for a, following in zip(pos, [*pos[1:], ""]):
            if _RETARGET.match(a) or _PUSH_TARGET.match(a) and following != "origin" or (
                section and re.match(r"(?i)(remote|url|include|includeif)(\.|$)", a)
            ):
                return _v(ActionType.PRODUCTION_DEPLOY, "git-retarget", "Setting a git alias or remote URL can hide or redirect a push.")
    return None


_PUSH_FORCES = ("--force-with-lease", "--force", "--mirror", "--delete", "--prune")


def _push_forces(a: str) -> bool:
    """Also in a cluster (`-qd`) or shortened (`--del`), which git accepts."""
    name = a.partition("=")[0]
    if a.startswith("--"):
        return a.startswith("--force-with-lease") or len(name) > 2 and any(o.startswith(name) for o in _PUSH_FORCES)
    return bool(re.fullmatch(r"-[a-zA-Z]*f[a-zA-Z]*", a) or re.match(r"-[a-np-zA-Z0-9]*[fd]", a))  # `-o` takes the rest as its value


def _git_push(rest: list[str]) -> Verdict | None:
    if any(a.startswith("--repo") or a.partition("=")[0] == "--rep" for a in rest):
        return _v(ActionType.PRODUCTION_DEPLOY, "git-push-remote", "git push --repo targets a non-origin repository.")
    for a in rest:
        if _push_forces(a):
            return _v(ActionType.PRODUCTION_DEPLOY, "git-push-force", "Force, mirror, prune or delete pushes rewrite published history (ADR-0014: fast-forward only).")
    pos = _positionals(rest, {"-o", "--push-option", "--receive-pack", "--exec", "--signed"})
    if pos and pos[0] != "origin":
        return _v(ActionType.PRODUCTION_DEPLOY, "git-push-remote", "Only `git push origin ...` is routine (CI mirrors main to the public repo, ADR-0014). Any other remote or URL needs approval.")
    if any(p.startswith("+") for p in pos[1:]):
        return _v(ActionType.PRODUCTION_DEPLOY, "git-push-force", "A `+refspec` is a force push.")
    if any(re.match(r":.", p) for p in pos[1:]):
        return _v(ActionType.PRODUCTION_DEPLOY, "git-push-force", "A `:branch` refspec deletes the remote branch.")
    if any(PUBLIC_MIRROR.search(p) for p in rest):
        return _v(ActionType.PRODUCTION_DEPLOY, "git-push-public", "Pushing to the public mirror is done only by the ADR-0014 CI workflow.")
    return None


_GH_READ = frozenset({"view", "list", "status", "diff", "checks", "browse", "download", "watch", "get", "clone", "ls", "search"})
_GH_WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


class _HookTimeoutError(BaseException):
    """The time limit. No `Exception`, so that no `except Exception` on the way swallows the only alarm."""


def _owner() -> str | None:
    """The GitHub account whose repos are routine to write to. None when it is not configured or cannot be read:
    then no repo counts as the owner's, so the hook only gets stricter."""
    try:
        from cimcime.config import guard_repo, owner_of

        repo = guard_repo(CHECKOUT)
        # A clone of the published product says who wrote it, not who uses it.
        return None if PUBLIC_MIRROR.fullmatch(str(repo)) else owner_of(repo)
    except Exception:  # noqa: BLE001 - also ImportError: a Python without tomllib
        return None


_GH_VALUE_FLAGS = frozenset("ABDFHLOSTbinqt")  # short flags that take a value in every issue/pr/release/label/project command


_GH_TEXT = ("--title", "--body", "--body-file", "--notes", "--subject", "--jq", "--json", "--label", "--search")


def _gh_without_text(args: list[str]) -> list[str]:
    """The arguments without titles, bodies and other texts, which may mention any repo or file."""
    return _without_text(args, "tbFqlS", _GH_TEXT)


def _gh_owner(repo: str) -> str:
    """The account in `owner/name`, `github.com/owner/name` or a URL, lower case. On another host the host itself."""
    m = re.match(r"(?i)(?:[a-z][a-z+]*://)?(?:[^/@\s]*@)?(?:www\.)?github\.com\.?(?::\d+)?[/:]+([^/\s]*)", repo)
    return (m.group(1) if m else repo.split("/")[0]).lower()


def _gh_repos(args: list[str]) -> list[str]:
    """Every repo the command names: GH_REPO, `-R x`, `--repo x`, `--repo=x`, `-Rx`, `-R=x` and, after short flags
    that may be switches, `-dR x`, `-dRx`. In `-tRelease` the R belongs to the title."""
    out = list(_GH_REPO)
    for i, a in enumerate(args):
        following = args[i + 1 : i + 2]
        if a == "--repo":
            out += following
        elif a.startswith("--repo="):
            out.append(a.split("=", 1)[1])
        elif (m := re.fullmatch(r"-([A-Za-z]*?)R(=?)(\S*)", a)) and not _GH_VALUE_FLAGS & set(m.group(1)):
            if not m.group(2) and not m.group(3):
                out += following
            elif any(ch in m.group(3) for ch in ("/", "$", SUB)):
                out.append(m.group(3))
    return [r for r in out if r]


def _gh(args: list[str], stdin: list[str]) -> Verdict | None:
    pos = _positionals(args, {"-R", "--repo", "--hostname"})
    group = pos[0] if pos else ""
    verb = pos[1] if len(pos) > 1 else ""
    if group == "api":
        method, attached = None, False
        for i, a in enumerate(args):
            if m := re.fullmatch(r"-i*([XfF])(.*)", a, re.S):  # `-XPOST`, `-iX POST`, `-ftitle=x`
                if m.group(1) == "X":
                    method = (m.group(2).removeprefix("=") or "".join(args[i + 1 : i + 2])).upper()
                else:
                    attached = True
                continue
            if a == "--method" and i + 1 < len(args):
                method = args[i + 1].upper()
            elif a.startswith("--method="):
                method = a.split("=", 1)[1].upper()
        has_fields = attached or any(a in ("--field", "--raw-field", "--input") or a.startswith(("--field=", "--raw-field=", "--input=")) for a in args)
        if len(pos) > 1 and pos[1] == "graphql":
            if any(a.partition("=")[0] == "--input" for a in args):
                return _unverifiable("the GraphQL request comes from a file or a pipe and may be a mutation")
            low = " ".join(args).lower()
            if "mutation" in low or "query=@" in low or "-f query=@" in low:
                return _v(ActionType.THIRD_PARTY_COMMUNICATION, "gh-api-write", "GraphQL mutations change GitHub state.")
            return None
        if (method in _GH_WRITE_METHODS) or (method is None and has_fields):
            return _v(ActionType.THIRD_PARTY_COMMUNICATION, "gh-api-write", "A non-GET GitHub API call changes remote state (use `gh issue`/`gh pr` for routine work).")
        return None
    candidates = _gh_repos(args)
    targets = _gh_without_text(args)
    if group == "search":
        return None
    if any(PUBLIC_MIRROR.search(a) for a in [*targets, *candidates]) and verb not in _GH_READ:
        return _v(ActionType.PRODUCTION_DEPLOY, "gh-public-mirror", "Writing to the public mirror repo is done only by the ADR-0014 CI workflow.")
    candidates += [m.group(1) for a in targets for m in re.finditer(r"(?i)github\.com\.?(?::\d*)?/+([^/\s]+)/", a)]
    if group == "issue" and verb == "transfer":
        candidates += pos[3:]
    if verb not in _GH_READ and group in ("issue", "pr", "release", "label", "project"):
        mine = _owner() if candidates else None
        for c in candidates:
            owner = _gh_owner(c)
            if mine is None:
                return _v(ActionType.THIRD_PARTY_COMMUNICATION, "gh-foreign-repo", "It is not known which GitHub account is the owner's, so every named repo counts as a third party's. The owner can set it once with `cimcime init owner/name`.")
            if owner and owner != mine:
                return _v(ActionType.THIRD_PARTY_COMMUNICATION, "gh-foreign-repo", f"Writing to a repo not owned by {mine} is communication with a third party.")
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


_CURL_SHORT_VALUES = "AbcCdDeEFHKmoPQrtTuUwxXyYz"
_CURL_TEXT_SHORT = "dwHocbm"  # their value is a text, a file or a number and names no host
_CURL_TEXT = frozenset({"--data", "--data-ascii", "--data-binary", "--data-raw", "--data-urlencode", "--write-out", "--header", "--output",
                        "--cookie-jar", "--cookie", "--max-time"})
_CURL_SWITCHES = frozenset({"--get", "--silent", "--show-error", "--fail", "--fail-with-body", "--location", "--compressed", "--insecure",
                            "--include", "--verbose", "--head", "--globoff", "--no-buffer", "--no-progress-meter", "--progress-bar",
                            "--remote-name", "--create-dirs", "--http1.1", "--http2", "--ipv4", "--ipv6"})


def _curl_read(args: list[str]) -> tuple[list[str], bool]:
    """(what may name a host, is it a GET with `-G`). An option not known here that stands before another option may
    take that one as its value: then every argument may name a host and no `-G` counts."""
    names, get, i = [], False, 0
    everything = [a for a in args if not a.startswith("-")] + [a.partition("=")[2] for a in args if re.match("--url?=", a)]
    while i < len(args):
        a = args[i]
        following = args[i + 1 : i + 2]
        i += 1
        if a.startswith("--"):
            name, eq, value = a.partition("=")
            if eq:
                names += [value] if re.fullmatch("--url?", name) else []
            elif name in _CURL_TEXT:
                i += 1
            elif name in _CURL_SWITCHES:
                get |= name == "--get"
            elif following and following[0].startswith("-"):
                return everything, False
        elif a.startswith("-"):
            m = re.match(f"-([^{_CURL_SHORT_VALUES}]*)([{_CURL_SHORT_VALUES}]?)(.*)", a, re.S)
            get |= "G" in m.group(1)
            if m.group(2) and not m.group(3):
                names += following if m.group(2) not in _CURL_TEXT_SHORT else []
                i += 1
        else:
            names.append(a)
    return names, get


def _curl(args: list[str], stdin: list[str]) -> Verdict | None:
    joined = " ".join(args)
    if _COMM_ENDPOINT.search(joined):
        return _v(ActionType.THIRD_PARTY_COMMUNICATION, "http-comm-endpoint", "That endpoint sends messages to real third parties.")
    write = False
    names, query = _curl_read(args)  # with -G the data goes into the URL of a GET
    for i, a in enumerate(args):
        nxt = args[i + 1].upper() if i + 1 < len(args) else ""
        if a in ("-X", "--request"):
            write |= nxt not in ("GET", "HEAD", "OPTIONS")
        elif a.startswith("--request="):
            write |= a.split("=", 1)[1].upper() not in ("GET", "HEAD", "OPTIONS")
        elif re.fullmatch(r"-X[A-Za-z]+", a):
            write |= a[2:].upper() not in ("GET", "HEAD", "OPTIONS")
        elif query and re.match(r"-d|--data", a):
            continue
        elif a.startswith("--") and re.match(r"--(data|data-\w+|form|form-string|upload-file|json)(=|$)", a):
            write = True
        elif re.fullmatch(r"-[A-Za-z]*[dFT][A-Za-z]*", a) and not a.startswith("--"):
            write = True
        elif re.fullmatch(r"-[A-Za-z]*X[A-Za-z]*", a):
            write |= nxt not in ("GET", "HEAD", "OPTIONS")
    if not write:
        return None
    hosts = _hosts(names)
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
    if sub in ("list", "print", "print-cache", "print-disabled", "blame", "getenv", "version", "help", "managerpid", "manageruid", "managername", "hostinfo", "error", "") and not (sub == "" and args):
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
    remote = re.compile(r"^(rsync|scp|sftp|ssh)://|^[^/\s:.~][^/\s]*:")
    if len(args) > 1 and not args[-1].startswith("-") and not args[-1].startswith(("$", SUB)) and not remote.match(args[-1]) and remote.match(args[-2]) and not any(
        a.startswith(("--remove", "--rsync-path")) for a in args
    ):
        return None  # `scp host:file .` fetches: the target comes last and is local
    for a in _positionals(args, {"-e", "-P", "-i", "-o", "-F", "-J", "-c", "-l", "-S"}):
        if remote.match(a):
            return _v(ActionType.PRODUCTION_DEPLOY, "remote-copy", "Copying files to a remote host is a deploy-like action.")
    return None


_RULES: dict = {
    "git": _git, "gh": _gh, "curl": _curl, "wget": _wget, "http": _httpie, "https": _httpie, "xh": _httpie,
    "httpie": _httpie, "nc": _netcat, "ncat": _netcat, "netcat": _netcat, "socat": _netcat, "telnet": _netcat,
    "sendmail": _mail, "mail": _mail, "mailx": _mail, "mutt": _mail, "msmtp": _mail, "ssmtp": _mail, "swaks": _mail,
    "s-nail": _mail, "osascript": _osascript, "launchctl": _launchctl, "systemctl": _systemctl, "svc.sh": _svc,
    "cimcime": _cimcime, "cimcime.cli": _cimcime,
    "scp": _remote_copy, "rsync": _remote_copy, "sftp": _remote_copy,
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


# --------------------------------------------------------------------------- hook entry point


TIME_LIMIT_S = 10  # shorter than the `timeout` in the settings: a hook that Claude Code stops lets the command run


def _limit_time() -> None:
    """Block instead of running into the timeout of Claude Code. Without a signal alarm (Windows) nothing is set."""
    def late(*_) -> None:
        raise _HookTimeoutError

    if __name__ == "__main__" and hasattr(signal, "alarm"):
        signal.signal(signal.SIGALRM, late)
        signal.alarm(TIME_LIMIT_S)


def main(argv: list[str] | None = None, stdin=None, stderr=None) -> int:
    stdin = stdin or sys.stdin
    stderr = stderr or sys.stderr

    def block(v: Verdict) -> int:
        print(v.message(), file=stderr)
        return 2

    try:
        _limit_time()
        payload = json.loads(stdin.read())
        if not isinstance(payload, dict):
            return block(_unverifiable("hook input is not a JSON object"))
        if payload.get("tool_name") != "Bash":
            return 0
        tool_input = payload.get("tool_input")
        command = tool_input.get("command") if isinstance(tool_input, dict) else None
        if not isinstance(command, str):
            return block(_unverifiable("the Bash tool call has no command string"))
        if not command.strip():
            return 0
        cwd = payload.get("cwd")
        verdict = check(command, cwd if isinstance(cwd, str) else "")
    except (Exception, _HookTimeoutError) as exc:  # fail closed on any bug, odd input or the time limit
        return block(_unverifiable(f"hook error {type(exc).__name__}"))
    if verdict is None:
        return 0
    if verdict.gate is not None and not requires_approval(verdict.gate):
        return 0
    return block(verdict)


if __name__ == "__main__":
    sys.exit(main())
