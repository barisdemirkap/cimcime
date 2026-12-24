"""The natural-writing skill and its checker: what it reports, and what it must leave alone."""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / ".claude" / "skills" / "natural-writing"
SCRIPT = SKILL / "scripts" / "check_text.py"
FIXTURES = ROOT / "tests" / "fixtures" / "natural_writing"

_spec = importlib.util.spec_from_file_location("check_text", SCRIPT)
check_text = importlib.util.module_from_spec(_spec)
sys.modules["check_text"] = check_text
_spec.loader.exec_module(check_text)


def rules(text, lang):
    return {f.rule for f in check_text.check(text, lang)}


def facts(before, after, lang="tr"):
    return [(d.status, d.kind, d.before, d.after) for d in check_text.compare(before, after, lang)]


# --- clean texts: the false-alarm side ---------------------------------------------------------------

@pytest.mark.parametrize("path", sorted(FIXTURES.glob("clean_*")), ids=lambda p: p.name)
def test_clean_text_gives_no_findings(path):
    lang = path.name.split("_")[1]
    assert check_text.check(path.read_text(encoding="utf-8"), lang) == []


@pytest.mark.parametrize("lang,text", [
    ("en", "The word is crucial here."),                                 # one listed word is not a cluster
    ("en", "She was very tired, and perhaps a little cross."),           # qualifiers are fine
    ("en", "The valve is not open. Close the tap."),
    ("en", "We sell bread, milk and eggs."),                             # one list of three
    ("en", "The bridge was built in 1902 by the city."),                 # passive is fine
    ("en", "He left early — nobody asked why."),                         # one dash
    ("en", "The draft said \"it is not just a tool, but also a testament\" and we cut it."),  # quoted
    ("en", "Run `serves as a testament to` in the shell."),              # code
    ("tr", "Bu kapı sadece personel için."),
    ("tr", "Sorun pompada değil, vanada."),                              # a plain correction
    ("tr", "Su 20 derecede tutulmaktadır."),                             # one formal verb
    ("tr", "Ayrıca bir form doldurmanız gerekmez."),
    ("tr", "Kadın yakın bir köyden, altın için uzun yol geldi."),        # -ın endings that are not genitives
    ("tr", "Ekmek, süt ve yumurta aldık."),
])
def test_ordinary_sentence_is_left_alone(lang, text):
    assert rules(text, lang) == set()


# --- hits ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("rule,text", [
    ("en-significance", "The office opened in 1989, marking a pivotal moment for the town."),
    ("en-vocabulary", "A robust and vibrant platform that showcases intricate work."),
    ("en-ing-tail", "The station has eight tracks, highlighting its importance."),
    ("en-not-just", "It is not only a shop but also a meeting place."),
    ("en-not-just", "This isn’t just a shop, it’s a meeting place."),
    ("en-not-x-but-y", "It's not a product, it's a movement."),
    ("en-copula", "The hall serves as a gallery."),
    ("en-vague-source", "Experts argue that sales will grow."),
    ("en-challenges", "Despite these challenges, the firm continues to thrive."),
    ("en-filler", "It is important to note that\nprices vary."),
    ("en-summary", "The shop is open.\n\nIn conclusion, come and visit."),
    ("en-disclaimer", "The figure should be treated as an estimate rather than as a result."),
    ("en-promo", "A hotel nestled in the heart of the old town."),
    ("en-chatbot", "I hope this helps! Let me know if you want more."),
    ("tr-sadece-degil", "Bu ürün yalnızca bir araç değil, aynı zamanda bir yol arkadaşıdır."),
    ("tr-sadece-degil", "SADECE HIZLI DEĞİL, AYNI ZAMANDA GÜVENLİ."),
    ("tr-resmi-ek", "Sistem veriyi toplamaktadır. Sonra merkeze iletmektedir."),
    ("tr-onem", "İzleme, tarımda kritik bir öneme sahiptir."),
    ("tr-olarak", "Bina bugün müze olarak hizmet vermektedir."),
    ("tr-kapanis", "Dükkân açık.\n\nSonuç olarak, herkesi bekliyoruz."),
    ("tr-dolgu", "Unutulmamalıdır ki fiyatlar değişebilir."),
    ("tr-ceviri", "İşinizi bir üst seviyeye taşıyın."),
    ("tr-kaynaksiz", "Uzmanlara göre satışlar artacak."),
    ("tr-tanitim", "IŞILTILI VE EŞSİZ BİR DENEYİM"),
    ("tr-isim-zinciri", "Verilerin analizinin sonuçlarının paylaşılması gecikti."),
    ("tr-sohbet", "Umarım bu bilgiler yardımcı olur."),
])
def test_pattern_is_reported(rule, text):
    assert rule in rules(text, rule[:2])


@pytest.mark.parametrize("text", [
    "Dear [Your Name], welcome.", "Sayın [Müşteri Adı], hoş geldiniz.", "See https://example.com/source1 today.",
    "Checked on 2026-XX-XX.",
])
@pytest.mark.parametrize("lang", ["en", "tr"])
def test_placeholder(text, lang):
    assert "placeholder" in rules(text, lang)


def test_markdown_link_and_checkbox_are_not_placeholders():
    assert rules("- [ ] Open [your account page](https://farm.test/a) first.", "en") == set()


def test_tool_marks():
    assert "tool-mark" in rules("See https://a.test/x?utm_source=chatgpt.com for more.", "en")
    assert "tool-mark" in rules("Fiyat 5 TL contentReference[oaicite:1].", "tr")


def test_machine_fixtures_trip_many_rules():
    for lang, least in (("en", 14), ("tr", 11)):
        text = (FIXTURES / f"machine_{lang}.md").read_text(encoding="utf-8")
        assert len(rules(text, lang)) >= least, sorted(rules(text, lang))


@pytest.mark.parametrize("text", [
    "No fees, no contracts, just bread.",       # a character class holding a space
    "It's not a product—it's a movement.",      # no space around the dash
])
def test_not_x_but_y_spacing(text):
    assert "en-not-x-but-y" in rules(text, "en")


def test_formal_endings_give_one_finding_with_the_other_lines():
    short = "Sistem veriyi toplamaktadır. Sonra merkeze iletmektedir.\n"
    found = [f for f in check_text.check(short + "\nKapı açık.\n\n" + short, "tr") if f.rule == "tr-resmi-ek"]
    assert [f.line for f in found] == [1] and "satır 5" in found[0].note


def test_two_formal_endings_in_a_long_paragraph_are_left_alone():
    text = "Ev eski. Çatısı yeni. Bahçe ekilmektedir. Su kuyudan gelmektedir. Yol dar. Köy yakın."
    assert "tr-resmi-ek" not in rules(text, "tr")


def test_lists_of_three_count_only_when_close_together():
    item = "We sell bread, milk and eggs. "
    assert "three-lists" in rules(item * 3, "en")
    assert "three-lists" not in rules((item + "The shop is old. " * 10) * 3, "en")


def test_line_number_and_matched_text():
    found = check_text.check("Bir.\n\nİki.\n\nİşinizi bir üst\nseviyeye taşıyın.\n", "tr")
    assert [(f.line, f.rule, f.text) for f in found] == [(5, "tr-ceviri", "bir üst seviyeye taşı")]


def test_turkish_case_mapping():
    assert check_text.lower("IĞDIR İZMİR", "tr") == "ığdır izmir"
    assert check_text.lower("I am İzmir", "en")[0] == "i"
    assert len(check_text.lower("İİI", "en")) == 3    # offsets must stay valid


# --- compare -----------------------------------------------------------------------------------------

def test_same_facts_give_nothing():
    before = "Fiyat 1.500,50 TL, %20 indirimli. Bilgi: https://a.test/x. \"Aynen böyle\" dedi."
    after = "“Aynen böyle” dedi. Yüzde 20 indirimle 1500,50 ₺ (https://a.test/x)."
    assert facts(before, after) == []


@pytest.mark.parametrize("lang,text,value", [
    ("tr", "1.500,50", "1500.50"),("tr", "1.500", "1500"), ("tr", "3,5", "3.5"), ("tr", "3.5", "3.5"),
    ("en", "1,500.50", "1500.50"), ("en", "1.500", "1.500"), ("en", "1,500", "1500"),
    ("tr", "12.12.2026", "12.12.2026"), ("en", "10:30", "10:30"), ("tr", "-18,5", "-18.5"),
])
def test_number_format(lang, text, value):
    assert [n.value for n in check_text.numbers(f"x {text}.", lang)] == [value]


@pytest.mark.parametrize("before,after,expected", [
    ("Fiyat 1.500 TL.", "Fiyat 1,500 TL.", ("changed", "number", "1500 TRY", "1.500 TRY")),
    ("Fiyat 20 TL.", "Fiyat 20 dolar.", ("changed", "number", "20 TRY", "20 USD")),
    ("Doz 5 mg.", "Doz 5 g.", ("changed", "number", "5 mg", "5 g")),
    ("Sıcaklık -18 °C.", "Sıcaklık 18 °C.", ("changed", "number", "-18 °C", "18 °C")),
    ("2019'da açıldı.", "Eskiden açıldı.", ("lost", "number", "2019", "")),
    ("Çok müşteri var.", "40 müşteri var.", ("added", "number", "", "40")),
    ("Bak https://a.test/x", "Bak https://a.test/y", ("changed", "url", "https://a.test/x", "https://a.test/y")),
    ("\"Çok iyi oldu\" dedi.", "\"Çok güzel oldu\" dedi.", ("changed", "quote", "Çok iyi oldu", "Çok güzel oldu")),
    ("5 TL ve 5 TL.", "5 TL.", ("fewer", "number", "5 TRY x2", "5 TRY x1")),
])
def test_fact_difference(before, after, expected):
    assert facts(before, after) == [expected]


def test_list_numbers_are_not_facts():
    assert facts("1. Aç\n2. Kapat\n", "Aç, sonra kapat.\n") == []


def test_number_inside_url_is_not_counted_twice():
    assert facts("https://a.test/2024/5", "") == [("lost", "url", "https://a.test/2024/5", "")]


# --- command line ------------------------------------------------------------------------------------

def run(*args):
    return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], capture_output=True, encoding="utf-8")


def test_cli_reports_and_does_not_judge(tmp_path):
    out = run("check", FIXTURES / "machine_tr.md", "--lang", "tr")
    assert out.returncode == 0
    assert "tr-sadece-degil" in out.stdout and "not proof" in out.stdout
    a, b = tmp_path / "a.txt", tmp_path / "b.txt"
    a.write_text("Ücret 1.500,50 TL.", encoding="utf-8")
    b.write_text("Ücret 1.500 TL.", encoding="utf-8")
    out = run("compare", a, b, "--lang", "tr", "--json")
    assert out.returncode == 0
    assert json.loads(out.stdout)[0]["status"] == "changed"


def test_cli_missing_file_is_an_error(tmp_path):
    out = run("check", tmp_path / "none.txt", "--lang", "en")
    assert out.returncode == 2 and "Traceback" not in out.stderr


# --- the skill itself --------------------------------------------------------------------------------

def test_skill_is_short_attributed_and_alone():
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    description = next(x for x in text.splitlines() if x.startswith("description: "))
    assert len(description) <= 340 and len(text.split()) <= 650
    sources = (SKILL / "SOURCES.md").read_text(encoding="utf-8")
    assert "https://en.wikipedia.org/wiki/Wikipedia:Signs_of_AI_writing" in sources and "CC BY-SA" in sources
    assert "Hardik Pandya" in (SKILL / "LICENSE-stop-slop").read_text(encoding="utf-8")
    assert not (ROOT / ".claude" / "skills" / "stop-slop").exists(), "two skills would share one trigger"


def test_every_rule_is_explained_in_the_reference():
    for lang, name in (("en", "english.md"), ("tr", "turkish.md")):
        doc = (SKILL / "references" / name).read_text(encoding="utf-8")
        for rule in check_text.rule_ids(lang):
            assert f"`{rule}`" in doc, rule
