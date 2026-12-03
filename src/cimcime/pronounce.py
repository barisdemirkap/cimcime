"""Pronunciation fixes applied to text before TTS (owner feedback m1990/m1993).

The Turkish voice reads acronyms as words ("dns") and may mangle the name. Respell them so
the voice says English letter names. Display text is untouched; only the spoken copy changes."""
import re

NAME_RESPELL = {"Cimcime": "Cimcime"}  # owner demonstrated the name (m1990); tune here after feedback
LETTERS = {
    "A": "ey", "B": "bi", "C": "si", "D": "di", "E": "i", "F": "ef", "G": "ci", "H": "eyç",
    "I": "ay", "J": "cey", "K": "key", "L": "el", "M": "em", "N": "en", "O": "o", "P": "pi",
    "Q": "kyu", "R": "ar", "S": "es", "T": "ti", "U": "yu", "V": "vi", "W": "dabılyu",
    "X": "eks", "Y": "vay", "Z": "zi",
}
# Acronyms spoken as words rather than letters stay as-is.
AS_WORDS = {"NASA", "JSON"}
_ACRONYM = re.compile(r"\b[A-Z]{2,6}s?\b")


def _spell(m: re.Match) -> str:
    word = m.group(0)
    if word in AS_WORDS:
        return word
    plural = word.endswith("s") and len(word) > 2 and word[:-1].isupper()
    core = word[:-1] if plural else word
    return "".join(LETTERS[c] for c in core) + ("'lar" if plural else "")


def apply(text: str) -> str:
    for src, dst in NAME_RESPELL.items():
        text = text.replace(src, dst)
    return _ACRONYM.sub(_spell, text)


# ---- mixed-language spans (owner m2234: read English expressions in English) -------------------
#
# Two ways to mark English in the spoken copy:
#   1. Explicit: "{en}remote code execution{/en}". Always honoured; the markers are never spoken or shown.
#   2. Auto-detect, deliberately conservative. A token counts as English ONLY if its lowercase form is in
#      ENGLISH_WORDS below (a curated list of common English words and tech terms, with every word that
#      is also a Turkish word left out: on, an, in, bin, el, as, at, ...). An English run is two or more
#      such tokens in a row, optionally bridged by "of/the/for/and/to"; a bridge never starts or ends a run.
#      A single token is marked only if it is in ENGLISH_STRONG (unmistakably English, e.g. "vulnerability").
#      Capitalised words that are not in the lists (Ankara, Belediyesi) are never marked, because Turkish
#      proper nouns look identical to English product names. Acronyms (RCE, DNS), CVE ids, versions and
#      anything with Turkish letters break a run and stay on the Turkish voice (acronyms keep the
#      letter-name spelling from apply(), owners m1990/m2003). Unknown product names: wrap them with {en}.
#      A Turkish suffix after an apostrophe ("Tomcat'te") stays on the Turkish voice.
_MARKER = re.compile(r"\{en\}(.*?)\{/en\}", re.IGNORECASE | re.DOTALL)
_STRAY = re.compile(r"\{/?en\}", re.IGNORECASE)
_TOKEN = re.compile(r"[A-Za-z][A-Za-z\-]*(?:\.[A-Za-z]+)*")  # not followed by digits-only/CVE forms: checked below
_BRIDGE = {"of", "the", "for", "and", "to", "with", "without"}

ENGLISH_STRONG = {
    "vulnerability", "vulnerabilities", "execution", "injection", "overflow", "disclosure", "escalation",
    "privilege", "authentication", "authorization", "traversal", "deserialization", "exploit", "exploited",
    "malware", "ransomware", "phishing", "backdoor", "firewall", "framework", "server", "kernel",
    "remote", "arbitrary", "unauthenticated", "zero-day", "patch", "security", "update", "release",
}
ENGLISH_WORDS = ENGLISH_STRONG | {
    # grammar
    "a", "is", "are", "was", "be", "by", "from", "or", "not", "this", "that", "it", "its", "via", "can",
    "may", "when", "which", "all", "any", "new", "multiple", "critical", "high", "low", "medium", "severe",
    # security / tech vocabulary
    "code", "command", "script", "scripting", "cross-site", "site", "request", "forgery", "denial",
    "service", "information", "bypass", "access", "control", "broken", "improper", "missing", "buffer",
    "heap", "stack", "memory", "corruption", "leak", "use-after-free", "out-of-bounds", "path",
    "directory", "file", "upload", "inclusion", "sql", "xml", "external", "entity", "open", "redirect",
    "side", "client", "data", "database", "cloud", "network", "web", "browser", "application", "app",
    "software", "hardware", "driver", "library", "package", "supply", "chain", "attack", "attacker",
    "threat", "risk", "bug", "fix", "flaw", "issue", "advisory", "hijacking", "takeover", "leakage",
    "weak", "default", "credentials", "password", "token", "key", "certificate", "encryption", "cipher",
    "proxy", "gateway", "router", "switch", "load", "balancer", "container", "image", "cluster", "node",
    "management", "manager", "admin", "administrator", "user", "users", "root", "shell", "terminal",
    "engine", "platform", "tool", "tools", "plugin", "extension", "module", "component", "interface",
    "mobile", "desktop", "enterprise", "edition", "community", "standard", "professional", "business",
    "source", "open-source", "operating", "system", "systems", "device", "devices", "cve", "cvss",
    # common product-name words
    "apache", "tomcat", "windows", "linux", "chrome", "chromium", "firefox", "safari", "android", "iphone",
    "microsoft", "google", "amazon", "oracle", "cisco", "fortinet", "ivanti", "vmware", "atlassian",
    "confluence", "jira", "jenkins", "gitlab", "github", "docker", "kubernetes", "nginx", "wordpress",
    "drupal", "joomla", "openssl", "openssh", "exchange", "sharepoint", "office", "outlook", "teams",
    "azure", "spring", "boot", "struts", "log4j", "tensorflow", "pytorch", "python", "java", "node.js",
    "palo", "alto", "networks", "check", "point", "sonicwall", "citrix", "netscaler", "zero", "day",
    "magento", "laravel", "django", "flask", "redis", "mongodb", "postgresql", "mysql", "mariadb",
}
_CVE_LIKE = re.compile(r"^(CVE|CWE|GHSA|KB)-?\d", re.IGNORECASE)


def _is_acronym(tok: str) -> bool:
    return len(tok) >= 2 and tok.rstrip("s").isupper() and tok.rstrip("s").isalpha()


def _auto_spans(text: str) -> list[tuple[str, str]]:
    """Split Turkish text into (lang, text) spans by the conservative auto-detector above."""
    toks = list(re.finditer(r"\S+", text))
    # token -> (core letters or None). Only a bare word (optionally ending in , . ; : ? !) can be English.
    info: list[tuple[int, int, str] | None] = []
    terminal: set[int] = set()
    for m in toks:
        w = m.group(0)
        core = w.rstrip(",.;:?!)")
        lead = len(w) - len(w.lstrip("("))
        core = core.lstrip("(")
        apos = re.match(r"([A-Za-z][A-Za-z\-]*)['\u2019][^\W\d_]+$", core)
        if apos:  # Turkish suffix glued on: the word may end a run, the suffix stays Turkish
            core = apos.group(1)
            terminal.add(len(info))
        if (re.fullmatch(r"[A-Za-z][A-Za-z\-.]*[A-Za-z]|[A-Za-z]", core) and not _is_acronym(core)
                and not _CVE_LIKE.match(core)):
            info.append((m.start() + lead, m.start() + lead + len(core), core.lower()))
        else:
            info.append(None)
    runs: list[tuple[int, int]] = []  # token index ranges [i, j]
    i = 0
    while i < len(toks):
        if info[i] is None or info[i][2] not in ENGLISH_WORDS:
            i += 1
            continue
        j = i
        k = i + 1
        while k < len(toks):
            # a run cannot continue past a token that ended with punctuation
            if toks[k - 1].group(0)[-1] in ",.;:?!)" or (k - 1) in terminal:
                break
            if info[k] is None:
                break
            w = info[k][2]
            if w in ENGLISH_WORDS:
                j = k
                k += 1
            elif w in _BRIDGE and k + 1 < len(toks) and info[k + 1] and info[k + 1][2] in ENGLISH_WORDS:
                k += 1
            else:
                break
        n_tokens = j - i + 1
        if n_tokens >= 2 or info[i][2] in ENGLISH_STRONG:
            runs.append((i, j))
        i = j + 1
    if not runs:
        return [("tr", text)]
    spans: list[tuple[str, str]] = []
    pos = 0
    for i, j in runs:
        start, end = info[i][0], info[j][1]
        if start > pos:
            spans.append(("tr", text[pos:start]))
        spans.append(("en", text[start:end]))
        pos = end
    if pos < len(text):
        spans.append(("tr", text[pos:]))
    return spans


def strip_markers(text: str) -> str:
    """Remove {en}...{/en} markers (and stray ones) leaving the text; use for display and length checks."""
    return _STRAY.sub("", text)


def split_spans(text: str) -> list[tuple[str, str]]:
    """Return [(lang, text)] with lang 'tr' or 'en'. Explicit markers win; the auto-detector only
    runs on the unmarked remainder. Concatenating the span texts gives strip_markers(text)."""
    spans: list[tuple[str, str]] = []
    pos = 0
    for m in _MARKER.finditer(text):
        if m.start() > pos:
            spans.extend(_auto_spans(strip_markers(text[pos:m.start()])))
        if m.group(1):
            spans.append(("en", strip_markers(m.group(1))))
        pos = m.end()
    if pos < len(text):
        spans.extend(_auto_spans(strip_markers(text[pos:])))
    return [(l, t) for l, t in spans if t]


def apply_english(text: str) -> str:
    """Pronunciation prep for an English span: acronyms become spaced capital letters ("RCE" -> "R C E")
    so the English voice says the letter names; AS_WORDS stay as words."""
    def spell(m: re.Match) -> str:
        w = m.group(0)
        if w in AS_WORDS:
            return w
        plural = w.endswith("s") and len(w) > 2 and w[:-1].isupper()
        core = w[:-1] if plural else w
        return " ".join(core) + ("s" if plural else "")
    return _ACRONYM.sub(spell, text)
