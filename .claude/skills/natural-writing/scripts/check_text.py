#!/usr/bin/env python3
"""Two reports on a text file, for the natural-writing skill. Standard library only, no network.

  check_text.py check FILE --lang tr|en [--json]           wording patterns worth a second look
  check_text.py compare BEFORE AFTER --lang tr|en [--json] numbers, URLs and quotes that differ

It reports; it does not judge. A finding is not proof of who or what wrote a text, and a text with no
findings is not thereby good. Exit code 0 means the report ran, 2 means bad usage or an unreadable file.
"""
import argparse
import json
import re
import sys
import unicodedata
from bisect import bisect_left
from collections import Counter
from dataclasses import asdict, dataclass

WINDOW = 150  # words; density rules count hits inside a stretch this long


@dataclass
class Finding:
    line: int
    rule: str
    text: str
    note: str


@dataclass
class Difference:
    status: str  # changed, lost, added, fewer, more
    kind: str    # url, quote, number
    before: str
    after: str


@dataclass(frozen=True)
class Number:
    value: str
    unit: str = ""

    def __str__(self):
        return f"{self.value} {self.unit}".strip()


# --- text preparation: every step keeps the length, so offsets map back to the original -------------

def lower(text, lang):
    """Lowercase without changing length. Turkish pairs are I/ı and İ/i."""
    special = {"I": "ı", "İ": "i"} if lang == "tr" else {"İ": "i"}
    return "".join(special.get(c) or (c.lower() if len(c.lower()) == 1 else c) for c in text)


URL = re.compile(
    r"https?://(?:[^\s<>()\[\]\"'“”‘’]|\([^\s()]*\))+|[\w.+-]+@[\w-]+(?:\.[\w-]+)+"
    r"|(?<![\w@.-])(?:[a-zA-Z0-9-]+\.)+(?:com|org|net|io|dev|gov|edu)(?:\.[a-z]{2})?\b(?:/[^\s<>()\[\]\"'“”‘’]*)?")
CODE = re.compile(r"^(```|~~~).*?^\1[^\n]*$|<!--.*?-->|`[^`\n]+`", re.S | re.M)
QUOTE = re.compile(r'"((?:[^"\n]|\n(?!\s*\n)){1,600})"|“((?:[^”\n]|\n(?!\s*\n)){1,600})”'
                   r'|„((?:[^“”\n]|\n(?!\s*\n)){1,600})[“”]|«((?:[^»\n]|\n(?!\s*\n)){1,600})»')
BLOCK_START = re.compile(r"\s*(?:#{1,6} |[-*+•] |\d+[.)] |>|\||\x00)")


def _blank(pattern, text):
    return pattern.sub(lambda m: re.sub(r"[^\n]", "\x00", m.group()), text)


def _join_wrapped(text):
    """Turn a line break inside a paragraph into a space, so a phrase can span two lines."""
    lines = text.split("\n")
    out = []
    for this, following in zip(lines, lines[1:] + [""]):
        ends = (not this.strip() or not following.strip() or BLOCK_START.match(following)
                or re.match(r"\s*(?:#{1,6} |\|)", this))
        out.append(this + ("\n" if ends else " "))
    return "".join(out)[:len(text)]


def _p(*alternatives):
    """Join alternatives. A space also matches a bold or italic marker (\\x01), which may sit between two
    words; ' ?' is an optional space. Inside a character class write \\x20, not a space."""
    joined = "|".join(f"(?:{a})" for a in alternatives)
    return re.compile(re.sub(r" (\??)", lambda m: "[\\x20\\x01]" + ("*" if m.group(1) else "+"), joined))


# --- phrase rules: one match is one finding ----------------------------------------------------------

PHRASES = {
    "en": {
        "en-significance": (_p(
            r"\b(?:mark|represent)(?:s|ed|ing)? an? (?:\w+ )?(?:pivotal|significant|key|major|important|crucial|historic) (?:\w+ )?(?:moment|shift|milestone|step|turning point)\b",
            r"\bplay(?:s|ed|ing)? an? (?:\w+ )?(?:vital|pivotal|crucial|key|significant|central|important) role\b",
            r"\bpivotal role\b", r"\btestament to\b", r"\b(?:evolving|changing|shifting) (?:\w+ )?landscape\b",
            r"\bindelible mark\b", r"\b(?:enduring|lasting) (?:legacy|impact)\b", r"\bset(?:s|ting)? the stage for\b"),
            "says it matters; say what happened instead"),
        "en-ing-tail": (_p(
            r", (?:thereby |thus |further |also )?(?:highlighting|underscoring|emphasi[sz]ing|reflecting|symboli[sz]ing|showcasing|fostering|cultivating|contributing to|ensuring|demonstrating|solidifying|cementing|reinforcing|illustrating|signall?ing|enhancing)\b"),
            "comment tacked on with -ing; cut it or give the fact behind it"),
        "en-not-just": (_p(
            r"(?:\bnot|n't) (?:just|only|merely|simply) [^.!?\n]{1,100}?(?:,? but\b|[,;—–]+ ?(?:it|they|this|that|he|she|we)(?:'s|'re| is| are)\b)"),
            "not just X but Y; state the point directly"),
        "en-not-x-but-y": (_p(
            r"\b(?:it|this|that|they)(?:(?:'s| is|'re| are) not| isn't| aren't) [^.!?\n]{1,60}?[,;.—–]+ ?(?:it|this|that|they)(?:'s| is|'re| are)\b",
            r"\bno [\w'\x20-]{1,30}[,.] no [\w'\x20-]{1,30}[,.—–]+ ?(?:just|only)\b"),
            "denies something nobody claimed; state the point directly"),
        "en-copula": (_p(r"\b(?:serves|stands|functions) as an? \w+", r"\bboasts? (?:an?|the|over|more)\b"),
                      "plain 'is' or 'has' usually works"),
        "en-vague-source": (_p(
            r"\b(?:experts|critics|analysts|observers|scholars|researchers|many|some) (?:have )?(?:argued?|believed?|suggest(?:ed)?|noted?|agreed?)\b",
            r"\b(?:studies|research|industry reports) (?:shows?|suggests?|indicates?)\b",
            r"\bwidely (?:regarded|considered|recogni[sz]ed)\b"),
            "who says so? name the source or drop the claim"),
        "en-challenges": (_p(
            r"\bdespite (?:these|its|the|this|their|such|facing)\b[^.!?\n]{0,40}\b(?:challenges?|obstacles|hurdles|setbacks)\b",
            r"\bfaces? (?:several|many|numerous|significant) challenges\b",
            r"\b(?:future|outlook)\b[^.!?\n]{0,15} (?:looks?|is|remains) (?:bright|promising)\b"),
            "stock problems-then-hope passage; name the problem or cut"),
        "en-filler": (_p(
            r"\bit(?:'s| is) (?:important|worth|crucial|essential) (?:to note|noting|to remember|mentioning)\b",
            r"\bin today's (?:fast-paced|ever-\w+|digital|modern|rapidly \w+)\b", r"\bin the realm of\b",
            r"\bat the end of the day\b", r"\bhere's the thing\b", r"\blet that sink in\b", r"\bmake no mistake\b",
            r"\bat its core\b", r"\blet's dive in\b", r"\bdeep dive\b", r"\bneedless to say\b"),
            "opener with no content; start with the point"),
        "en-disclaimer": (_p(
            r"\bshould (?:therefore )?be (?:treated|read|understood|seen|regarded|taken|interpreted) as [^.!?\n]{1,80}? (?:rather than|not as)\b",
            r"\bdo(?:es)? not (?:by itself |necessarily |on its own )?(?:establish|prove|imply) that\b",
            r"\bwhile (?:specific|exact|precise) details (?:are|remain) (?:limited|scarce|unclear)\b",
            r"\bas of my last\b", r"\bknowledge cutoff\b"),
            "hedge about the text itself; keep it only if it states a real limit"),
        "en-promo": (_p(
            r"\bnestled\b", r"\bbreathtaking\b", r"\bstunning\b", r"\bworld-class\b", r"\bcutting-edge\b",
            r"\bstate-of-the-art\b", r"\bgame-chang(?:er|ing)\b", r"\bgroundbreaking\b", r"\bunparalleled\b",
            r"\bunlock(?:s|ing)? the (?:power|potential|future)\b", r"\bmust-(?:visit|have)\b", r"\belevate your\b"),
            "brochure wording; give the detail that would impress"),
        "en-chatbot": (_p(
            r"\bi hope this (?:helps|email finds you well)\b", r"\b(?:certainly|absolutely|great question)!",
            r"\blet me know if you(?:'d| would) like (?:me|any)\b", r"\bwould you like me to\b",
            r"\bas an ai (?:language )?model\b", r"\bhere(?:'s| is) (?:a|the|your) (?:\w+ )?(?:draft|rewrite|breakdown)\b"),
            "talk addressed to the person who ordered the text"),
    },
    "tr": {
        "tr-sadece-degil": (_p(
            r"\b(?:sadece|yalnızca|yalnız) [^.!?\n]{1,120}?(?:değil|kalmayıp|kalmıyor|kalmaz|kalmamakta)[,;]? (?:aynı zamanda|bunun yanı sıra)\b"),
            "'not only ... but also' kalıbı; asıl söyleneni doğrudan yaz"),
        "tr-onem": (_p(
            r"\b(?:önemli|kritik|hayati|kilit|büyük) (?:bir )?(?:rolü? (?:oyna|üstlen)\w*|öneme sahip\w*|önem (?:taşı|arz)\w*)",
            r"\bdönüm noktası\w*", r"\bvazgeçilmez (?:bir )?(?:parça|unsur)\w*", r"\byön vermeye devam\b"),
            "önemli olduğunu söylüyor; ne olduğunu, ne işe yaradığını yaz"),
        "tr-olarak": (_p(
            r"\bolarak (?:hizmet ver|öne çık|ön plana çık|karşımıza çık|konumlan)\w*", r"\b(?:niteliği|özelliği)(?:ni)? taşı\w*"),
            "düz '-dır' ya da 'var' çoğu zaman yeter"),
        "tr-dolgu": (_p(
            r"\bgünümüz\w* [^.!?\n]{0,25}?(?:dünyasında|koşullarında|çağında)\b", r"\bhızla (?:değişen|gelişen|dijitalleşen) \w+",
            r"\b(?:belirtmek|vurgulamak|unutmamak) gerekir\b", r"\b(?:unutulmamalıdır|belirtilmelidir|bilinmelidir) ki\b",
            r"\bgünün sonunda,", r"\bdijital çağda\b"),
            "içi boş giriş; doğrudan konuya gir"),
        "tr-ceviri": (_p(
            r"\bbir (?:üst|sonraki) seviyeye (?:taşı|çıkar)", r"\bbir adım (?:öteye|ileriye) (?:taşı|götür)",
            r"\bpotansiyel\w* (?:ortaya|açığa) çıkar", r"\bpotansiyel\w* serbest bırak", r"\bkapı(?:ları|sı)\w* arala",
            r"\boyunun kurallarını (?:değiştir|yeniden yaz)", r"\bbaşarı yolculuğu"),
            "İngilizceden çevrilmiş deyim; ne değişeceğini yaz"),
        "tr-kaynaksiz": (_p(
            r"\buzmanlara göre\b", r"\b(?:uzmanlar|araştırmacılar) [^.!?\n]{0,60}?(?:belirt|söylü|vurgul|düşünü)\w*",
            r"\b(?:araştırmalar|çalışmalar) [^.!?\n]{0,40}?(?:gösteriyor|göstermektedir|ortaya koy\w*)", r"\bbilindiği (?:gibi|üzere)\b"),
            "kim söylüyor? kaynağı yaz ya da iddiayı çıkar"),
        "tr-zorluk": (_p(
            r"\bzorluklara rağmen\b", r"\bgelece[kğ]\w* [^.!?\n]{0,30}(?:umut verici|parlak)\b"),
            "kalıp 'zorluklar ve umut' cümlesi; sorunu adıyla yaz ya da çıkar"),
        "tr-tanitim": (_p(
            r"\beşsiz\b", r"\b(?:kusursuz|benzersiz) bir (?:deneyim|fırsat|çözüm)\w*", r"\bçığır aç\w*", r"\bson teknoloji\b",
            r"\bışıltılı\b", r"\bbüyüleyici\b", r"\bgöz alıcı\b", r"\bdevrim niteliğinde\b", r"\bdünya standartlarında\b"),
            "broşür dili; etkileyecek ayrıntıyı yaz"),
        "tr-sohbet": (_p(
            r"\bumarım [^.!?\n]{0,40}yardımcı ol\w*", r"\b(?:elbette|tabii ki|harika bir soru|memnuniyetle)!",
            r"\bisterseniz [^.!?\n]{0,50}(?:hazırlayabilir|yazabilir|ekleyebilir)im\b", r"\byapay zek[aâ] (?:dil )?modeli olarak\b"),
            "metni sipariş edene söylenmiş söz"),
    },
}
CLOSING = {
    "en": ("en-summary", _p(r"(?:in conclusion|in summary|to sum up|to conclude)\b"), _p(r"(?:overall|ultimately),"),
           "closing that repeats the text; stop when you are done"),
    "tr": ("tr-kapanis", _p(r"(?:sonuç olarak|özetlemek gerekirse|sonuç itibarıyla)\b"), _p(r"(?:özetle|kısacası)\b"),
           "metni tekrar eden kapanış; söz bitince dur"),
}
VOCABULARY = re.compile(
    r"\b(additionally|bolster|boast|crucial|delv|empower|enduring|enhanc|foster(?=s|ed|ing)|garner|highlight|holistic|"
    r"interplay|intrica|leverag|meticulous|pivotal|robust|seamless|showcas|streamlin|tapestry|testament|"
    r"transformative|underscor|vibrant)\w*")

# --- density rules: normal once, a habit when repeated --------------------------------------------------

_ITEM = r"[\w'-]+(?:[ \x01]+[\w'-]+){0,2}"
DENSITY = {  # rule: (languages, pattern, hits within WINDOW words, note)
    "three-lists": ("en tr", re.compile(rf"\b{_ITEM}, {_ITEM},? (?:and|or|ve|veya|ya da) \w+"), 3,
                    "lists of three keep coming; use as many items as there are"),
    "dash-density": ("en tr", re.compile(r"—| – | -- "), 3, "many dashes; try a full stop, comma or brackets"),
    "en-vague-link": ("en", _p(r"\b(?:associated with|in connection with)\b"), 2, "what exactly is the link?"),
    "tr-tarafindan": ("tr", re.compile(r"\btarafından\b"), 3, "edilgen yığılması; işi yapanı özne yap"),
    "tr-baglac": ("tr", re.compile(
        r"(?:(?<=[.!?] )|(?<=\n)|^)(?:ayrıca|bununla birlikte|bunun yanı sıra|öte yandan|dolayısıyla|bu bağlamda|buna ek olarak|aynı zamanda)\b"),
        3, "her cümle bağlaçla başlıyor; çoğunu sil"),
}
# Encyclopedia articles by people list things in threes too, but rarely three times this close together.
TIGHTER = {"three-lists": 60}
FORMAL = re.compile(r"\b\w+m[ae]kt[ae]d[ıi]r(?:l[ae]r)?\b")
GENITIVE = re.compile(r"\w{2,}(?:n[ıiuü]n|l[ae]r[ıi]n)")

PLACEHOLDER = re.compile(
    r"(?<!\[)\[(?:your|[iı]nsert|name|company|customer|date|adınız|ad soyad|[iı]sim|müşteri|şirket|firma|tarih|buraya)\b[^\]\n]{0,40}\](?![(\[:])"
    r"|\b(?:19|20)\d\d-xx(?:-xx)?\b|\b[iı]nsert_\w+|https?://(?:www\.)?example\.(?:com|org)/\w[^\s)]*")
TOOL_MARK = re.compile(r"oaicite|contentreference|\bturn\d+search\d+|utm_source=(?:chatgpt\.com|openai|copilot\.com)|referrer=grok\.com")
BOLD_BULLET = re.compile(r"[ \t]*(?:[-*+•]|\d+[.)])[ \t]+\*\*[^*\n]{1,60}(?::\*\*|\*\*[ \t]*[:—–-])")
EMOJI_MARKER = re.compile(r"^[ \t]*(?:#{1,6}|[-*+•])[ \t]+[\U0001F300-\U0001FAFF\u2600-\u27BF]", re.M)
OTHER_RULES = {"en": ["en-vocabulary", "en-title-case"], "tr": ["tr-resmi-ek", "tr-isim-zinciri"]}
COMMON_RULES = ["placeholder", "tool-mark", "bold-bullets", "emoji-marker"]


def rule_ids(lang):
    density = [r for r, (langs, *_) in DENSITY.items() if lang in langs.split()]
    return sorted([*PHRASES[lang], CLOSING[lang][0], *OTHER_RULES[lang], *COMMON_RULES, *density])


def _clusters(hits, positions, need, key=lambda m: m.start(), window=WINDOW):
    """Runs of hits that reach `need` distinct keys inside `window` words. One run, one finding."""
    i = 0
    while i < len(hits):
        first = bisect_left(positions, hits[i].start())
        run = [h for h in hits[i:] if bisect_left(positions, h.start()) - first < window]
        if len({key(h) for h in run}) >= need:
            yield run
            i += len(run)
        else:
            i += 1


def check(text, lang):
    text = unicodedata.normalize("NFC", text)
    no_code = lower(_blank(CODE, text), lang)
    prose = _blank(QUOTE, _blank(URL, _blank(CODE, text))).replace("’", "'")
    prose = re.sub(r"\*+|(?<!\w)_+|_+(?!\w)", lambda m: "\x01" * len(m.group()),
                   re.sub(r"(?m)^([ \t]*)\*(?= )", r"\1-", prose))
    prose = _join_wrapped(prose)
    low = lower(prose, lang)
    words = [m.start() for m in re.finditer(r"\w+", low)]
    found = []

    def line_of(position):
        return text.count("\n", 0, position) + 1

    def add(rule, start, end, note, shown=None):
        shown = " ".join((shown or text[start:end]).split())
        found.append((start, Finding(line_of(start), rule, shown, note)))

    for rule, (pattern, note) in PHRASES[lang].items():
        for m in pattern.finditer(low):
            add(rule, m.start(), m.end(), note)

    rule, anywhere, last_only, note = CLOSING[lang]
    blocks = [m for m in re.finditer(r"[^\n]+", low) if m.group().strip(" \x00\x01")]
    for block in blocks[1:]:
        m = anywhere.match(low, block.start()) or (block is blocks[-1] and last_only.match(low, block.start()))
        if m:
            add(rule, m.start(), m.end(), note)

    for rule, (langs, pattern, need, note) in DENSITY.items():
        if lang not in langs.split():
            continue
        hits = [m for m in pattern.finditer(low)
                if rule != "three-lists" or not low[:m.start()].rstrip().endswith(",")]
        window = TIGHTER.get(rule, WINDOW)
        for run in _clusters(hits, words, need, window=window):
            shown = " | ".join(text[h.start():h.end()].strip() for h in run[:3])
            add(rule, run[0].start(), run[0].end(), f"{note} ({len(run)} in {window} words)", shown)

    if lang == "en":
        hits = list(VOCABULARY.finditer(low))
        for run in _clusters(hits, words, 3, key=lambda m: m.group(1)):
            add("en-vocabulary", run[0].start(), run[0].end(), "words that rarely crowd together in plain prose",
                ", ".join(dict.fromkeys(h.group() for h in run)))
        for m in re.finditer(r"^#{1,6} +([^\n]+)", prose, re.M):
            long_words = [w for w in re.findall(r"[^\W\d_][\w'-]*", m.group(1))[1:] if len(w) > 3]
            if len(long_words) >= 3 and all(w[0].isupper() for w in long_words):
                add("en-title-case", m.start(1), m.end(1), "sentence case reads more naturally in a heading")
    else:
        _turkish_structure(low, words, add, line_of)

    for pattern, rule, note in ((PLACEHOLDER, "placeholder", "unfilled slot; ask for the fact"),
                                (TOOL_MARK, "tool-mark", "left behind by a chat tool; remove")):
        for m in pattern.finditer(no_code):
            add(rule, m.start(), m.end(), note)
    for m in EMOJI_MARKER.finditer(no_code):
        add("emoji-marker", m.start(), m.end(), "emoji used as a bullet or heading mark")
    run = []
    offset = 0
    for line in [*no_code.split("\n"), "end"]:
        if BOLD_BULLET.match(line):
            run.append((offset, line))
        elif line.strip() and not line.startswith((" ", "\t")):
            if len(run) >= 3:
                add("bold-bullets", run[0][0], run[0][0] + len(run[0][1]),
                    f"{len(run)} bullets with a bold label; would sentences or a table do?")
            run = []
        offset += len(line) + 1
    return [f for _, f in sorted(found, key=lambda x: (x[0], x[1].rule))]


def _turkish_structure(low, words, add, line_of):
    hits = list(FORMAL.finditer(low))
    groups = []
    for h in hits:  # same or neighbouring sentence
        gap = low[groups[-1][-1].end():h.start()] if groups else ""
        if groups and "\n" not in gap and len(re.findall(r"[.!?](?=\s)", gap)) <= 1:
            groups[-1].append(h)
        else:
            groups.append([h])

    def enough(group):  # two in a short paragraph are a habit; a long formal one may well hold two
        start = low.rfind("\n", 0, group[0].start()) + 1
        end = low.find("\n", group[-1].end())
        paragraph = low[start:end if end >= 0 else len(low)]
        return len(group) >= (2 if len(re.findall(r"[.!?](?=\s|$)", paragraph)) <= 3 else 3)

    runs = [g for g in groups if enough(g)] or list(_clusters(hits, words, 3))
    if runs:  # a matter of register, so one finding for the whole text
        lines = sorted({line_of(run[0].start()) for run in runs[1:]})
        more = f" (ayrıca satır {', '.join(map(str, lines))})" if lines else ""
        add("tr-resmi-ek", runs[0][0].start(), runs[0][0].end(),
            "-mektedir/-maktadır üst üste; -iyor ya da -ir dene" + more, ", ".join(h.group() for h in runs[0]))

    tokens = list(re.finditer(r"\w+(?:'\w+)?", low))
    chain = []
    for i, token in enumerate(tokens):
        if not GENITIVE.fullmatch(token.group()):
            continue
        between = low[tokens[chain[-1]].end():token.start()] if chain else ""
        if chain and (i - chain[-1] > 2 or re.search(r"[^\w\s\x01]|\bve\b", between)):
            _report_chain(tokens, chain, add)
            chain = []
        chain.append(i)
    _report_chain(tokens, chain, add)


def _report_chain(tokens, chain, add):
    if len(chain) >= 3:
        add("tr-isim-zinciri", tokens[chain[0]].start(), tokens[chain[-1]].end(),
            "-nın -nın zinciri; cümleyi böl ya da fiil kullan")


# --- facts -------------------------------------------------------------------------------------------

UNITS = [(re.compile(p), name) for p, name in (
    (r"(?:TL|TRY)\b|₺|[Ll]ira\w{0,6}\b", "TRY"), (r"\$|USD\b|[Dd]olar\w{0,6}\b|[Dd]ollars?\b", "USD"),
    (r"€|EUR\b|[Ee]uro\w{0,4}\b|[Aa]vro\w{0,4}\b", "EUR"), (r"£|GBP\b|[Ss]terlin\w{0,4}\b|pounds?\b", "GBP"),
    (r"%|per ?cent\b", "%"),
    (r"(?:sn|saniye\w{0,5}|seconds?)\b", "second"), (r"(?:dk|dakika\w{0,5}|minutes?)\b", "minute"),
    (r"(?:saat(?:lik|te|ten|i|e)?|hours?)\b", "hour"), (r"(?:gün(?:lük|de|den|ü|e)?|days?)\b", "day"),
    (r"(?:hafta(?:lık|da|dan|yı|ya)?|weeks?)\b", "week"), (r"(?:ay(?:lık|da|dan|ı|a)?|months?)\b", "month"),
    (r"(?:yıl(?:lık|da|dan|ı|a)?|years?)\b", "year"),
    (r"(?:mg|µg|kg|g|km|cm|mm|m|ml|mL|l|L|kWh|kW|MW|mW|W|mV|V|mA|A|Hz|bar|ppm|GB|MB|KB|TB)\b|°C|°F", ""))]
SCALE = re.compile(r"(?:(million|milyon)|(billion|milyar)|(thousand|bin))\b")
COMPARATORS = "<>≤≥~±"
NUMBER = re.compile(r"(?<![\d.,])(?:\d{4}-\d\d-\d\d|\d+(?:[.,:/]\d+)*)")


def _canonical(raw, lang):
    """One spelling for grouping and decimal marks. Digits stay as written: 1.50 is not cut to 1.5, because
    that would also make version 1.10 equal to 1.1."""
    group, point = (r"\.", ",") if lang == "tr" else (",", ".")
    if re.fullmatch(rf"[1-9]\d{{0,2}}(?:{group}\d{{3}})+(?:{re.escape(point)}\d+)?", raw):
        return raw.replace(group[-1], "").replace(point, ".")
    if lang == "tr" and re.fullmatch(r"\d+,\d+", raw):
        return raw.replace(",", ".")
    return raw  # integer, plain decimal, date, time, version


def _unit(before, after):
    after = after[1:] if after[:1] in (" ", "\u00a0", "-") else after
    scale = SCALE.match(after)
    prefix = ""
    if scale:
        prefix = ("million ", "billion ", "thousand ")[scale.lastindex - 1]
        after = after[scale.end():].lstrip(" ")
    for pattern, name in UNITS:
        m = pattern.match(after)
        if m:
            return prefix + (name or m.group())
    lead = re.search(r"(?:([₺$€£%])|\b[Yy]üzde) ?$", before)
    if lead:
        return prefix + {"₺": "TRY", "$": "USD", "€": "EUR", "£": "GBP"}.get(lead.group(1), "%")
    return prefix.strip()


def _drop_list_markers(text):
    last = 0

    def sub(m):
        nonlocal last
        n = int(m.group(2))
        if n not in (1, last + 1):
            return m.group()
        last = n
        return " " * len(m.group())
    return re.sub(r"(?m)^([ \t>]*)(\d{1,3})[.)](?=[ \t])", sub, text)


def numbers(text, lang):
    text = re.sub(r"\s", " ", re.sub(r"(?m)^[ \t]*>", " ", _drop_list_markers(text)))
    result = []
    for m in NUMBER.finditer(text):
        before = text[max(0, m.start() - 12):m.start()]
        sign = ""
        s = re.search(r"(?:^|[^\w)])([-−])$", before)
        if s:
            sign, before = "-", before[:-1]
        c = re.search(rf"([{COMPARATORS}]) ?$", before)
        result.append(Number((c.group(1) if c else "") + sign + _canonical(m.group(), lang),
                             _unit(before, text[m.end():m.end() + 24])))
    return result


def _facts(text, lang):
    text = unicodedata.normalize("NFC", text)
    urls = [m.group().rstrip(".,;:!?*_") for m in URL.finditer(text)]
    text = _blank(URL, text)
    quotes = [" ".join(next(g for g in m.groups() if g).replace("’", "'").split()) for m in QUOTE.finditer(text)]
    return {"url": urls, "quote": quotes, "number": [str(n) for n in numbers(text, lang)]}


def compare(before, after, lang):
    """Differences in URLs, quotes and numbers. Pairs shown as 'changed' are matched by order: a guess."""
    old, new = _facts(before, lang), _facts(after, lang)
    result = []
    for kind in old:
        a, b = Counter(old[kind]), Counter(new[kind])
        lost, added = [k for k in a if k not in b], [k for k in b if k not in a]
        paired = min(len(lost), len(added))
        result += [Difference("changed", kind, x, y) for x, y in zip(lost, added)]
        result += [Difference("lost", kind, x, "") for x in lost[paired:]]
        result += [Difference("added", kind, "", y) for y in added[paired:]]
        result += [Difference("fewer" if b[k] < a[k] else "more", kind, f"{k} x{a[k]}", f"{k} x{b[k]}")
                   for k in a if k in b and a[k] != b[k]]
    return result


# --- command line ------------------------------------------------------------------------------------

def _read(path):
    try:
        with open(path, encoding="utf-8-sig") as handle:
            return handle.read()
    except (OSError, UnicodeDecodeError) as error:
        print(f"cannot read {path}: {error}", file=sys.stderr)
        raise SystemExit(2)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    modes = parser.add_subparsers(dest="mode", required=True)
    for mode, files in (("check", ["file"]), ("compare", ["before", "after"])):
        sub = modes.add_parser(mode)
        for name in files:
            sub.add_argument(name)
        sub.add_argument("--lang", choices=["tr", "en"], required=True)
        sub.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")

    if args.mode == "check":
        text = _read(args.file)
        found = check(text, args.lang)
        if args.json:
            print(json.dumps([asdict(f) for f in found], ensure_ascii=False, indent=1))
            return 0
        for f in found:
            print(f"{f.line}: {f.rule}: {f.text}  [{f.note}]")
        quotes = len(QUOTE.findall(_blank(CODE, text)))
        words = len(re.findall(r"\w+", text))
        print(f"{len(found)} findings in {words} words; {quotes} quoted passages not checked for style.")
        print("Findings are places to look, not proof of who wrote this. No findings does not mean the text is good.")
        return 0

    result = compare(_read(args.before), _read(args.after), args.lang)
    if args.json:
        print(json.dumps([asdict(d) for d in result], ensure_ascii=False, indent=1))
        return 0
    for d in result:
        print(f"{d.status} {d.kind}: {' -> '.join(x for x in (d.before, d.after) if x)}")
    print(f"{len(result)} differences in numbers, URLs and quotes.")
    print("Not compared: names, numbers written as words, negation, conditions, legal and safety wording. Read those yourself.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
