#!/usr/bin/env python3
"""Two reports on a text file, for the natural-writing skill. Standard library only, no network.

  check_text.py check FILE --lang tr|en [--json]           wording patterns worth a second look
  check_text.py compare BEFORE AFTER --lang tr|en [--json] facts that differ: numbers with their units,
                                                           dates, URLs, quotes, names, negation

It reports; it does not judge. A finding is not proof of who or what wrote a text, and a text with no
findings is not thereby good. Exit code 0 means the report ran, 2 means bad usage, an unreadable file
or a file above 500,000 bytes.
"""
import argparse
import json
import re
import sys
import unicodedata
from bisect import bisect_left
from collections import Counter
from dataclasses import asdict, dataclass

MAX_BYTES = 500_000
NOT_SEEN = """\
compare does not see these, so no finding does not mean no change. Read both texts for:
- numbers written as words (five, beş), and relative dates (tomorrow, yarın)
- a single name that starts a sentence, unless it also stands inside a sentence somewhere; names in lower case
- which thing a number, name or negation belongs to: it reports a changed order, and nothing else
- a Turkish negative command (yapma), and negation by another word (closed, impossible, -sız)
- a unit further away than the next word; inch and foot marks (5", 5')
- degree and conditions (at least, may, only, if; en az, belki, yalnızca, -sa), legal and safety wording
- ordinary words: "the red valve" and "the blue valve" look the same"""
WINDOW = 150  # words; density rules count hits inside a stretch this long


@dataclass
class Finding:
    line: int
    rule: str
    text: str
    note: str


@dataclass
class Difference:
    status: str  # changed, lost, added, fewer, more, order
    kind: str    # url, quote, number, date, name, negation
    before: str
    after: str
    certain: bool = True  # False: a place to look, a harmless rewording can cause it
    note: str = ""


@dataclass(frozen=True)
class Number:
    value: str
    unit: str = ""
    word: str = ""  # an unknown word after the number; compared more softly than a unit

    def __str__(self):
        return f"{self.value} {self.unit}".strip()


# --- text preparation: every step keeps the length, so offsets map back to the original -------------

def lower(text, lang):
    """Lowercase without changing length. Turkish pairs are I/ı and İ/i."""
    special = {"I": "ı", "İ": "i"} if lang == "tr" else {"İ": "i"}
    return "".join(special.get(c) or (c.lower() if len(c.lower()) == 1 else c) for c in text)


URL = re.compile(
    r"https?://(?:[^\s<>()\[\]\"'“”‘’]|\([^\s()]*\))+|(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+"
    r"|(?<![\w@.-])(?:[a-zA-Z0-9-]+\.)+(?:com|org|net|io|dev|gov|edu|info|app|ai|eu|co(?=\.[a-z]{2}\b))"
    r"(?:\.[a-z]{2})?\b(?:/[^\s<>()\[\]\"'“”‘’]*)?")
CODE = re.compile(r"^(```|~~~).*?^\1[^\n]*$|<!--.*?-->|`[^`\n]+`", re.S | re.M)
# A straight mark right after a digit is an inch mark, so it cannot open a quote.
QUOTE = re.compile(r'(?<!\d)"((?:[^"\n]|\n(?!\s*\n)){1,600})"|“((?:[^“”\n]|\n(?!\s*\n)){1,600})”'
                   r'|„((?:[^„“”\n]|\n(?!\s*\n)){1,600})[“”]|«((?:[^«»\n]|\n(?!\s*\n)){1,600})»')
SINGLE_QUOTE = re.compile(r"(?<!\w)'((?:[^'\n]|'(?=\w)){2,300})'(?!\w)|‘((?:[^‘’\n]|’(?=\w)){2,300})’(?!\w)")
BLOCK_START = re.compile(r"\s*(?:#{1,6} |[-*+•] |\d+[.)] |>|\||\x00)")


def _blank(pattern, text):
    if pattern is CODE:  # an opener with no closer after it would make the pattern scan to the end each time
        end = text.rfind("-->") + 3 if "-->" in text else 0
        text = text[:end] + text[end:].replace("<!--", "<\x00--")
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
            r"\b(?:it|this|that|they)(?:(?:'s| is|'re| are) not| isn't| aren't) [^.!?\n]{1,60}?[,;.—–]+ ?(?:it|this|that|they)(?:'s| is|'re| are)\b(?! (?:just|only|still)\b)",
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
            r"\b(?:önemli|kritik|hayati|kilit|büyük) (?:bir )?(?:rolü? (?:oyna|oynuyor|üstlen)\w*|öneme sahip\w*|önem (?:taşı|arz)\w*)",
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
            r"\bpotansiyel\w* (?:ortaya|açığa) çıkar", r"\bpotansiyel\w* serbest bırak", r"\bkapı(?:lar|sı)\w* aral(?:a|ıyor)",
            r"\boyunun kurallarını (?:değiştir|yeniden yaz)", r"\bbaşarı yolculuğu"),
            "İngilizceden çevrilmiş deyim; ne değişeceğini yaz"),
        "tr-kaynaksiz": (_p(
            r"\buzmanlara göre\b", r"\b(?:uzmanlar|araştırmacılar),?(?! (?:odas|derne|birli|kurul|vakf|merkez)) [^.!?\n]{0,60}?(?:belirt|söylü|vurgul|düşünü)\w*",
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
    "three-lists": ("en tr", re.compile(rf"(?<![\w'-]){_ITEM}, {_ITEM},?[ ](?:and|or|ve|veya|ya da) \w+"), 3,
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
GENITIVE = re.compile(r"\w{2,}(?:'?n[ıiuü]n|l[ae]r[ıi]n|'[ıiuü]n)")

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
    at = [bisect_left(positions, h.start()) for h in hits]
    while i < len(hits):
        run = hits[i:bisect_left(at, at[i] + window)]
        if len({key(h) for h in run}) >= need:
            yield run
            i += len(run)
        else:
            i += 1


def check(text, lang):
    text = unicodedata.normalize("NFC", text)
    no_code = lower(_blank(CODE, text), lang)
    prose = _blank(QUOTE, _blank(URL, _blank(CODE, text))).replace("’", "'")
    prose = re.sub(r"\*+|(?<!\w)_+|(?<!_)_+(?!\w)", lambda m: "\x01" * len(m.group()),
                   re.sub(r"(?m)^([ \t]*)\*(?= )", r"\1-", prose))
    prose = _join_wrapped(prose)
    low = lower(prose, lang)
    words = [m.start() for m in re.finditer(r"\w+", low)]
    breaks = [m.start() for m in re.finditer("\n", text)]
    found = []

    def line_of(position):
        return bisect_left(breaks, position) + 1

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
                if rule != "three-lists" or not low[max(0, m.start() - 20):m.start()].rstrip().endswith(",")]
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

    breaks = [-1, *(m.start() for m in re.finditer("\n", low)), len(low)]
    stops = [m.start() for m in re.finditer(r"[.!?](?=\s|$)", low)]

    def enough(group):  # two in a short paragraph are a habit; a long formal one may well hold two
        i = bisect_left(breaks, group[0].start())
        sentences = bisect_left(stops, breaks[i]) - bisect_left(stops, breaks[i - 1])
        return len(group) >= (2 if sentences <= 3 else 3)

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

def _table(rows):
    return {alias: row.split()[0] for row in rows.split("\n") if row.strip() for alias in row.split()}


# First word of a row is the name shown; the others are spellings of it. Turkish words may carry endings.
SYMBOLS = set("s ms mgµg μg kg g t km cm mm m ml mL cl dl l L m² m³ m2 m3 km² km2 cm² cm2 cm³ cm3 ha kWh MWh GWh Wh kW MW GW "
              "mW W mV kV V mA A Hz kHz MHz GHz Pa kPa MPa bar ppm GB MB KB TB kB kcal cal kJ J N Nm dB".split())
CURRENCY = _table("""
TRY tl try ₺ lira liras
USD usd $ dolar dollar dollars us$
EUR eur € euro euros avro
GBP gbp £ sterlin pound pounds
JPY jpy ¥ yen
kuruş
cent cents""")
UNITS = {**CURRENCY, **_table("""
second sn saniye seconds
minute dk dakika minutes min
hour saat hours sa h
day gün days
week hafta weeks
month ay months
year yıl years
m metre meter metres meters
km kilometre kilometer kilometres kilometers
cm santimetre santim centimetre centimeter centimetres centimeters
mm milimetre millimetre millimeter millimetres millimeters
g gram grams gr
kg kilogram kilo kilograms kilos
mg miligram milligram milligrams
t ton tonne tonnes tons
L litre liter litres liters lt
ml mililitre millilitre milliliter millilitres milliliters
m² metrekare
m³ metreküp
mile mil miles
foot feet ft
inch inches inç
yard yards
lb lbs
°C c°
° derece degree degrees""")}
SCALES = _table("""
thousand
million milyon mn mln
billion milyar bn
trillion trilyon tn""")
THOUSAND_TR = re.compile(r"bin(?:i|e|in|lik|de|den|ler\w*)?")  # not "bina", a building
MONTHS = {"tr": _table("""
ocak ocağ
şubat
mart
nisan
mayıs
haziran
temmuz
ağustos
eylül
ekim
kasım
aralık aralığ"""), "en": _table("""
January jan january
February feb february
March mar march
April apr april
May may
June jun june
July jul july
August aug august
September sep sept september
October oct october
November nov november
December dec december""")}
DAYS = {"tr": _table("""
pazartesi
salı
çarşamba
perşembe
cumartesi
cuma
pazar"""), "en": _table("""
Monday mon monday mondays
Tuesday tue tues tuesday tuesdays
Wednesday wed wednesday wednesdays
Thursday thu thur thurs thursday thursdays
Friday fri friday fridays
Saturday sat saturday saturdays
Sunday sun sunday sundays""")}
DATES = {lang: {**MONTHS[lang], **DAYS[lang]} for lang in ("tr", "en")}
ENDINGS = re.compile(r"(?:l[ae]r|l[ıiuü][kğ]|n?[ıiuü]n|s?[ıiuü]|y?[ae]|[dt][ae]n?|[dt][ıiuü]r|n[dc][ae]n?|y?l[ae])+")
CASE_ENDING = re.compile(r"['’](?:n?[dt][ae]n?|[yn]?[ae]|[yns]?[ıiuü]|n?[ıiuü]n)\b")
# After a number these are not what is being counted.
NOT_A_UNIT = {
    "tr": set("ve veya ya ile ila de da ki bu şu o bir için gibi olarak ise ama oranında olan".split()),
    "en": set("a an the and or of to in on at by for from with is are was were be will has have had it its this that "
              "which who we you they he she our your my their his her as but if when while then than per because since until off".split())}

LETTERS = r"[^\W\d_]"
WORD = re.compile(rf"{LETTERS}+(?:[²³]|[23]\b)?|°\s?[CF]\b|°|[%₺€£¥$](?!\d)")
PER = re.compile(rf"\s?/\s?({LETTERS}+)| ?per ({LETTERS}+)")
COMPARATORS = "<>≤≥~±"
NUMBER = re.compile(r"\d{4}-\d\d-\d\d|(?:(?<![\w.,])[.,])?\d+(?:[.,:/]\d+)*|[¼½¾⅓⅔]")
PREFIX = re.compile(r"(?:(?<![A-Za-z])([A-Z]{1,3}))?([$€£₺¥%])$|(?<![\d$€£₺¥%])(?:(?<![A-Za-z])([A-Z]{1,3}))?([$€£₺¥%]) $"
                    r"|(?<!\d)(?<!\d )\b(TL|TRY|USD|EUR|GBP|CHF|CAD|AUD|JPY) ?$|\b([Yy]üzde) $")
SIGN = re.compile(r"(?:^|[^\w)])([-−–])(?:[A-Z]{0,3}[$€£₺¥%])?$|\b(?:[Ee]ksi|[Mm]inus) $")


def _look_up(table, word, lang):
    """The table's name for a word, allowing Turkish endings: yılın is yıl, cumartesi is not cuma."""
    if word in table:
        return table[word]
    if lang == "tr":
        stems = [s for s in table if word.startswith(s) and (len(s) > 2 or s == "ay") and s not in ("min", "yen")]
        for stem in sorted(stems, key=len, reverse=True):  # "mini" and "yeni" are ordinary words
            if len(word) - len(stem) <= 10 and ENDINGS.fullmatch(word[len(stem):]):
                return table[stem]
    return ""


def _known_unit(word, lang):
    if word in SYMBOLS or word in ("°C", "°F"):
        return word
    if word[0] == "°":
        return word.replace(" ", "")
    low = lower(word, lang)
    return low if low in ("kg", "cm", "km", "mg") else "%" if low in ("%", "percent") else _look_up(UNITS, low, lang)


def _scale(word, lang, glued):
    if glued and word in ("k", "K", "M", "B"):
        return {"k": "thousand", "K": "thousand", "M": "million", "B": "billion"}[word]
    low = lower(word, lang)
    if lang == "tr" and THOUSAND_TR.fullmatch(low):
        return "thousand"
    return _look_up(SCALES, low, lang)


def _stem(word, lang):
    word = lower(word, lang)
    if lang == "en":
        return word[:-1] if len(word) > 3 and word.endswith("s") else word
    for _ in range(3):  # a lone vowel stays: "kol" and "koli" are different things
        short = re.sub(r"(?:l[ae]r|l[ıiuü][kğ]|n?[ıiuü]n|[dt][ae]n?|y[aeıiuü]|yl[ae])$", "", word[-4:])
        if len(short) == len(word[-4:]) or len(word) - 4 + len(short) < 3:
            break
        word = word[:-4] + short
    return word


def _canonical(raw, lang):
    """One spelling for grouping and decimal marks. Digits stay as written: 1.50 is not cut to 1.5, because
    that would also make version 1.10 equal to 1.1."""
    group, point = (r"\.", ",") if lang == "tr" else (",", ".")
    if re.fullmatch(rf"[1-9]\d{{0,2}}(?:{group}\d{{3}})+(?:{re.escape(point)}\d+)?", raw):
        return raw.replace(group[-1], "").replace(point, ".")
    if lang == "tr" and re.fullmatch(r"\d+,\d+", raw):
        return raw.replace(",", ".")
    return raw  # integer, plain decimal, date, time, version


def _unit(before, number, after, lang):
    """What a number counts: (ordinal mark, known unit, any other word that follows)."""
    lead = PREFIX.search(before)
    prefix = ""
    if lead:
        country, symbol = lead.group(1) or lead.group(3) or "", lead.group(2) or lead.group(4) or lead.group(5) or "%"
        prefix = CURRENCY.get((country + symbol).lower()) or (
            country + symbol if country and len(country) < 3 else CURRENCY.get(symbol.lower(), symbol))
    ordinal = ""
    m = re.match(r"['’]?[ıiuü]nc[ıiuü]\w*|\.(?= [a-zçğıöşü])" if lang == "tr" else r"(?:st|nd|rd|th)\b", after)
    if m:
        after = after[m.end():]
        following = re.match(rf"\s?(?:of )?({LETTERS}+)", after)
        previous = re.search(rf"({LETTERS}+) $", before)
        month = any(x and _look_up(MONTHS[lang], lower(x.group(1), lang), lang) for x in (following, previous))
        ordinal = "" if month else "."
    m = re.match(r"\s?([ap])\.?m\b", after, re.I)
    if m:
        return ordinal, m.group(1).lower() + "m", ""
    if CASE_ENDING.match(after):
        return ordinal, prefix, ""
    if lang == "tr" and re.search(r"\b(?:1[89]|20)\d\d$", before + number) and re.match(r" yılı", after):
        return ordinal, prefix, ""  # "2019 yılında" is the year 2019, like "2019'da"
    after = re.sub(r"^['’]\w+", "", after)
    names =[prefix] if prefix else []
    word = ""
    glued = bool(WORD.match(after))
    m = WORD.match(after, 0 if glued else after[:1] in (" ", "\u00a0", "-"))
    if m and prefix and glued and m.group() in ("m", "bn"):
        scale = {"m": "million", "bn": "billion"}[m.group()]
    else:
        scale = _scale(m.group(), lang, glued) if m else ""
    if scale:
        names.insert(0, scale)
        after = re.sub(r"^['’]\w+", "", after[m.end():])
        m = WORD.match(after, after[:1] == " ")
    if m:
        unit = _known_unit(m.group(), lang)
        if unit and unit != prefix:
            names.append(unit)
        elif not unit and not prefix:
            low = lower(m.group(), lang)
            if low not in NOT_A_UNIT[lang] and not _look_up(DATES[lang], low, lang):
                word = _stem(low, lang)
        end = m.end() if unit or word else 0
    else:
        end = 0
    while m := PER.match(after, end):  # mg/kg/gün, km per hour
        below = m.group(1) or m.group(2)
        below = "/" + (_known_unit(below, lang) or _stem(below, lang))
        if word:
            word += below
        else:
            names.append(below)
        end = m.end()
    return ordinal, " ".join(names).replace(" /", "/"), word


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
    text = _join_wrapped(re.sub(r"(?m)^[ \t]*>", " ", _drop_list_markers(text)))
    text = re.sub(r"\*+|[^\S\n]", lambda m: "" if "*" in m.group() else " ", text).replace("per cent", "percent")
    result = []
    for m in NUMBER.finditer(text):
        before = text[max(0, m.start() - 16):m.start()]
        s = SIGN.search(before)
        if s:
            before = before[:s.start(1)] + before[s.end(1):] if s.group(1) else before[:s.start()]
        c = re.search(rf"([{COMPARATORS}]) ?(?:[A-Z]{{0,3}}[$€£₺¥%] ?)?$", before)
        ordinal, unit, word = _unit(before, m.group(), text[m.end():m.end() + 60], lang)
        raw = ("0" if m.group()[0] in ".," else "") + m.group()
        result.append(Number((c.group(1) if c else "") + ("-" if s else "") + _canonical(raw, lang) + ordinal, unit, word))
    return result


# --- names, dates, negation

TOKEN = re.compile(rf"{LETTERS}+(?:['’]{LETTERS}+)*")
ABBREVIATION = set("dr mr mrs ms prof st sn av doç no vs inc yrd op uzm".split())
NOT_A_NAME = {
    "tr": NOT_A_UNIT["tr"] | set("ben sen biz siz onlar her ne en çok ancak fakat eğer".split()),
    "en": NOT_A_UNIT["en"] | set("i my your our their no not yes i'm i'll i've i'd these those there here do does".split())}
OPENERS = {  # ordinary words that often stand before a name at the start of a sentence
    "tr": set("sayın sevgili bugün dün yarın şimdi sonra önce ayrıca burada yeni".split()),
    "en": set("contact ask call email meet visit see dear today yesterday tomorrow now then also both new please".split())}
NEGATION = {
    "tr": re.compile(r"\b(?:(değil)\w*|(yok)(?:tur|tu|muş|ken|sa)?|(hayır|asla)|(ne) [^.!?\n]{1,40}? ne|"
                     r"\w{2,}(?:m[ıiuü]yor|m[ae]z|m[ae]d[ıi]|m[ae]y[ae]c[ae][kğ]|m[ae]m[ıi]ş|m[ae]m[ae](?:k|l[ıi]|s[ıi])"
                     r"|m[ae]y[ae]n|m[ae]d[ae]n|m[ae]y[ıi]n(?:[ıi]z)?\b)\w*)"),
    "en": re.compile(r"\b(?:(no)(?!\.? ?\d)|(not|never|without|none|neither|nor|nothing|nobody)|can(not)|\w+n['’](t))\b")}
NOT_NEGATION = re.compile(r"komedi|namaz|yılmaz|temmuz")


def _words(text, lang):
    """(word, capital, kind) for each word; kind is 'mid', 'run' (first of a run of capitals) or 'start'."""
    flat = _join_wrapped(text)
    tokens = list(TOKEN.finditer(flat))
    result = []
    for i, m in enumerate(tokens):
        gap = flat[tokens[i - 1].end():m.start()] if i else "\n"
        word = m.group()
        if gap in (".", ". ") and i and (len(tokens[i - 1].group()) == 1 or lower(tokens[i - 1].group(), lang) in ABBREVIATION):
            start = False
        else:
            start = "\n" in gap or bool(re.search(r"[.!?…][^\w\s]{0,5}\s|[\"“„«‘]$|(?<!\w)'$", gap))
        capital = any(c.isupper() for c in word)
        kind = "mid"
        if start and not (lang == "tr" and re.search(r"['’]", word)):  # Ankara'da: only names take the mark
            follower = tokens[i + 1] if i + 1 < len(tokens) else None
            run = follower and flat[m.end():follower.start()] == " " and follower.group()[0].isupper()
            kind = "run" if run or re.search(r"\d\. $", gap) else "start"
        result.append((m, capital, kind, flat))
    return result


def _name_key(word, lang):
    head, *rest = re.split(r"['’]", word)
    return lower(head if len(head) > 1 or not rest else word, lang)


def _names_and_dates(text, lang):
    names, dates, plain = [], [], Counter()  # names: (key, kind); dates: (name shown, sure)
    for m, capital, kind, flat in _words(text, lang):
        word, near = m.group(), flat[max(0, m.start() - 6):m.start()]
        key = _name_key(word, lang)
        after_number = re.search(r"\d(?:st|nd|rd|th|\.)? ?$", near)
        date = _look_up(DATES[lang], key, lang)
        if date and (capital or after_number or lang == "tr"):
            dates.append((date, bool(capital or after_number)))
            continue
        if not capital:
            plain[key] += 1
            continue
        if kind == "mid" and len(word) == 1 and (word != "I" or lang == "tr") and flat[m.end():m.end() + 1] not in tuple("$€£₺¥"):
            if not after_number:
                names.append((key, kind))  # block A
                continue
        if kind == "run" and key in OPENERS[lang]:
            continue
        if (lower(word, lang) in NOT_A_NAME[lang] or key in NOT_A_NAME[lang] or flat[m.end():m.end() + 1] in tuple("$€£₺¥")
                or key in CURRENCY or re.search(r"\d$", near)
                or (after_number and (_known_unit(word, lang) or _scale(word, lang, False)))):
            continue
        names.append((key, kind))
    return names, dates, plain


def _facts(text, lang):
    text = unicodedata.normalize("NFC", text).replace("\x00", " ")
    urls = [m.group().rstrip(".,;:!?*_") for m in URL.finditer(text)]
    text = _blank(URL, text)
    quotes = []
    for pattern in (QUOTE, SINGLE_QUOTE):
        quotes += [" ".join(next(g for g in m.groups() if g).replace("’", "'").split()) for m in pattern.finditer(text)]
    names, dates, plain = _names_and_dates(text, lang)
    negations = []
    for m in NEGATION[lang].finditer(lower(_join_wrapped(text), lang)):
        if not NOT_NEGATION.match(m.group()):
            word = next((g for g in m.groups() if g), "-ma/-me")
            negations.append("not" if word == "t" else word)
    return {"url": urls, "quote": quotes, "number": numbers(text, lang), "date": dates, "name": names,
            "negation": negations, "plain": plain}


ORDER = "order changed: check which one belongs to whom"


def _count_differences(kind, old, new, certain=lambda key: True, note=""):
    a, b = Counter(old), Counter(new)
    lost, added = [k for k in a if k not in b], [k for k in b if k not in a]
    paired = min(len(lost), len(added))
    rows = [("changed", x, y) for x, y in zip(lost, added)]
    rows += [("lost", x, "") for x in lost[paired:]] + [("added", "", y) for y in added[paired:]]
    result = [Difference(s, kind, x, y, all(certain(k) for k in (x, y) if k)) for s, x, y in rows]
    result += [Difference("fewer" if b[k] < a[k] else "more", kind, f"{k} x{a[k]}", f"{k} x{b[k]}",
                          kind != "name" and certain(k)) for k in a if k in b and a[k] != b[k]]
    for d in result:
        d.note = "" if d.certain else note
    return result


def _order_difference(kind, old, new):
    a, b = Counter(old), Counter(new)
    x, y = [k for k in old if a[k] == b[k]], [k for k in new if a[k] == b[k]]
    moved = [i for i, pair in enumerate(zip(x, y)) if pair[0] != pair[1]]
    if not moved:
        return []
    part = slice(moved[0], min(moved[-1] + 1, moved[0] + 6))
    return [Difference("order", kind, ", ".join(x[part]), ", ".join(y[part]), False, ORDER)]


def _unit_words(old, new):
    """The same number followed by another word: '12 adet' and '12 koli'."""
    a, b = {}, {}
    for side, found in ((a, old), (b, new)):
        for n in found:
            side.setdefault(str(n), Counter())[n.word] += 1
    result = []
    for key in a:
        if key in b and sum(a[key].values()) == sum(b[key].values()):
            for x, y in zip((a[key] - b[key]).elements(), (b[key] - a[key]).elements()):
                result.append(Difference("changed", "number", f"{key} {x}".strip(), f"{key} {y}".strip(), False,
                                         "another word follows the number: check what it counts"))
    return result


def _name_lists(old, new):
    """Names of both texts. A word that only starts a sentence counts if it is a sure name somewhere, or
    starts a run of capitals and did not simply move from inside a sentence."""
    sure = {key for side in (old, new) for key, kind in side["name"] if kind == "mid"}
    lists = []
    for side, other in ((old, new), (new, old)):
        lists.append([key for key, kind in side["name"] if key in sure
                      or (kind == "run" and other["plain"][key] <= side["plain"][key])])
    in_lower_case = {key for key in sure if old["plain"][key] != new["plain"][key]}
    return *lists, sure - in_lower_case


def compare(before, after, lang):
    """Facts that differ. Pairs shown as 'changed' are matched by order: a guess. A difference that is not
    `certain` is a place to look: a rewording that keeps every fact can cause it."""
    old, new = _facts(before, lang), _facts(after, lang)
    result = []
    for kind in ("url", "quote", "number"):
        a, b = [str(x) for x in old[kind]], [str(x) for x in new[kind]]
        result += _count_differences(kind, a, b)
        if kind == "number":
            result += _unit_words(old[kind], new[kind])
        result += _order_difference(kind, a, b)

    a, b = [name for name, _ in old["date"]], [name for name, _ in new["date"]]
    unsure = {name for side in (old, new) for name, sure in side["date"] if not sure}
    result += _count_differences("date", a, b, lambda k: k not in unsure, "may be an ordinary word here")
    result += _order_difference("date", a, b)

    a, b, sure = _name_lists(old, new)
    result += _count_differences("name", a, b, lambda k: k in sure, "may not be a name, or is only repeated less or more")
    result += _order_difference("name", a, b)

    a, b = old["negation"], new["negation"]
    result += _count_differences("negation", a, b, lambda k: len(a) != len(b), "another negative word: check the meaning")
    return result


# --- command line ------------------------------------------------------------------------------------

def _read(path):
    try:
        with open(path, "rb") as handle:
            data = handle.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            print(f"{path} is too large: the limit is {MAX_BYTES:,} bytes. Split it.", file=sys.stderr)
            raise SystemExit(2)
        return data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    except (OSError, UnicodeDecodeError) as error:
        print(f"cannot read {path}: {error}", file=sys.stderr)
        raise SystemExit(2)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, epilog=NOT_SEEN, formatter_class=argparse.RawDescriptionHelpFormatter)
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
        note = f"  [{d.note}]" if d.note else ""
        print(f"{'' if d.certain else 'look: '}{d.status} {d.kind}: {' -> '.join(x for x in (d.before, d.after) if x)}{note}")
    print(f"{len(result)} differences, {sum(not d.certain for d in result)} of them only places to look.")
    print(NOT_SEEN)
    return 0


if __name__ == "__main__":
    sys.exit(main())
