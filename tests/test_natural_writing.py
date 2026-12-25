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
    assert [d.status for d in check_text.compare(before, after, "tr")] == ["order"]  # the sentences moved
    assert facts(before, "Yüzde 20 indirimle".join(["1500,50 ₺, ", ". “Aynen böyle” dedi: https://a.test/x."])) == []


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


@pytest.mark.parametrize("lang", ["tr", "en"])
@pytest.mark.parametrize("before,after", [("20 °C", "20 °F"), ("20 ° C", "20 ° F"), ("20°C", "20°F")])
def test_a_changed_temperature_scale_is_reported_once(lang, before, after):
    assert [d.kind for d in check_text.compare(f"x {before}.", f"x {after}.", lang)] == ["number"]


def test_list_numbers_are_not_facts():
    assert facts("1. Aç\n2. Kapat\n", "Aç, sonra kapat.\n") == []


def test_number_inside_url_is_not_counted_twice():
    assert facts("https://a.test/2024/5", "") == [("lost", "url", "https://a.test/2024/5", "")]


# Every pair differs in one fact, so compare must say something. (language or both, before, after)
CHANGED = [
    ("tr", "3 Mart 2026", "3 Nisan 2026"), ("en", "Open on 3 March.", "Open on 3 May."),
    ("tr", "Kurs pazartesi başlar.", "Kurs salı başlar."), ("en", "Closed on Monday.", "Closed on Tuesday."),
    ("tr", "3 Mart'ta açılır.", "3 Mayıs'ta açılır."), ("both", "5 pm", "5 am"), ("en", "at 5 p.m. today", "at 5 a.m. today"),
    ("both", "5 metre", "5 kilometre"), ("both", "5 gram", "5 kilogram"), ("both", "12 adet", "12 koli"),
    ("en", "12 boxes", "12 pallets"), ("both", "5 mg/kg", "5 mg"), ("both", "50 km/saat", "50 km"),
    ("en", "50 km per hour", "50 km"), ("tr", "3 yılın sonunda", "3 ayın sonunda"), ("en", "5 miles", "5 feet"),
    ("both", "100 TL/ay", "100 TL/yıl"), ("tr", "3. ay", "3. yıl"), ("tr", "5. gün", "5 gün"),
    ("both", "5 Milyon TL", "5 Milyar TL"), ("tr", "5 milyonluk yatırım", "5 milyarlık yatırım"),
    ("en", "5 Million people", "5 Billion people"), ("both", "5K", "5M"), ("both", "C$5", "$5"), ("both", "$5m", "$5bn"),
    ("both", "–18 °C", "18 °C"), ("both", "it is –18 °C", "it is 18 °C"), ("both", "-$5", "$5"),
    ("both", "No.5", "No.7"), ("both", "x .5 mg", "x 5 mg"), ("both", "½ litre", "¼ litre"),
    ("tr", "Ali 5 TL, Veli 7 TL", "Ali 7 TL, Veli 5 TL"), ("tr", "Ali 5 TL, Veli 7 TL", "Veli 5 TL, Ali 7 TL"),
    ("en", "Ann paid $5, Bob paid $7.", "Ann paid $7, Bob paid $5."), ("both", "12 34", "34 12"),
    ("tr", "Kapı açık değil.", "Kapı açık."), ("tr", "Ücret yok.", "Ücret var."), ("tr", "Hayır, gerekir.", "Evet, gerekir."),
    ("tr", "Cihaz çalışmıyor.", "Cihaz çalışıyor."), ("tr", "Suya dokunmayın.", "Suya dokunun."),
    ("tr", "Bu cihaz ısınmaz.", "Bu cihaz ısınır."), ("en", "It is not safe.", "It is safe."),
    ("en", "It isn’t safe.", "It is safe."), ("en", "There is no fee.", "There is a fee."),
    ("en", "We never share data.", "We share data."), ("en", "Works without power.", "Works with power."),
    ("both", "Ayşe Kaya", "Ayşe Kara"), ("both", "Ayşe Kaya", "Fatma Kaya"),
    ("tr", "Siparişi Ayşe aldı.", "Siparişi Fatma aldı."), ("en", "The office is in Paris.", "The office is in London."),
    ("tr", "Ankara'da açıldı.", "İzmir'de açıldı."), ("en", "Ask Dr. Smith.", "Ask Dr. Jones."),
    ("tr", "Ali geldi. Sonra Ali gitti.", "Veli geldi. Sonra Ali gitti."),
    ("en", "block A", "block B"), ("tr", "Yer: A blok", "Yer: B blok"), ("both", "≥$5", "≤$5"), ("tr", "5 bina", "5 bin"),
    ("tr", "3 saat", "3 dakika"), ("tr", "3 saatte biter", "3 dakikada biter"),
    ("both", "x mill.co.uk","x mall.co.uk"), ("both", "x 'very good' x", "x 'very bad' x"),
]


@pytest.mark.parametrize("lang,before,after", [
    (one, b, a) for lang, b, a in CHANGED for one in (("tr", "en") if lang == "both" else (lang,))])
def test_a_changed_fact_is_always_found(lang, before, after):
    assert facts(before, after, lang), "nothing found"
    assert facts(after, before, lang), "nothing found the other way round"


def test_swap_is_a_soft_finding():
    found = check_text.compare("Ali 5 TL, Veli 7 TL", "Ali 7 TL, Veli 5 TL", "tr")
    assert [(d.status, d.kind, d.certain) for d in found] == [("order", "number", False)]
    assert "which" in found[0].note


@pytest.mark.parametrize("lang,before,after", [
    ("tr", "1.500 kişi", "1500 kişi"), ("en", "1,500 people", "1500 people"),
    ("en", "5% off", "off by % 5"), ("tr", "%5 indirim", "yüzde 5 indirim"), ("tr", "5 metre", "5 m"),
    ("tr", "%5 ve %10", "yüzde 5 ve yüzde 10"), ("en", "$5 million", "$5m"), ("en", "3 March", "March 3rd"),
    ("en", "It isn't open.", "It is not open."), ("tr", "12 kişiye", "12 kişinin"),
    ("tr", "5 yıllık", "5 yılda"), ("en", "Tue 10:30", "Tuesday 10:30"),
    ("tr", "09.00-18.00 saatleri arasında", "09.00-18.00 arasında"), ("tr", "9-18 saatleri arasında", "9-18 arasında"),
    ("tr", "14.30 saatinde başlar", "14.30'da başlar"),
])
def test_same_fact_written_differently_is_not_a_finding(lang, before, after):
    assert facts(before, after, lang) == []


# Real rewordings that keep every fact. The finding is allowed to be noisy, but not often and never "certain".
SAME = [
    ("tr", "Fırınımız 2019 yılında Ayşe Kaya tarafından Bursa'da kurulmuştur. Günde 1.500 ekmek üretilmektedir.",
           "Ayşe Kaya fırını 2019'da Bursa'da kurdu. Günde 1500 ekmek pişiriyoruz."),
    ("tr", "Toplantı 3 Mart 2026 Salı günü saat 14:30'da gerçekleştirilecektir. Katılım ücreti 250 TL'dir.",
           "3 Mart 2026 Salı günü 14:30'da toplanıyoruz. Katılım 250 lira."),
    ("tr", "Kampanya kapsamında tüm ürünlerde %20 oranında indirim uygulanmaktadır. İndirim 15 gün boyunca geçerlidir.",
           "Bütün ürünler yüzde 20 indirimli. Kampanya 15 gün sürüyor."),
    ("tr", "Cihazın 40 °C üzerindeki sıcaklıklarda kullanılması uygun değildir. Ağırlığı 5 kg olarak ölçülmüştür.",
           "Cihazı 40 °C üzerinde kullanmak uygun değil. 5 kilogram geliyor."),
    ("tr", "Projede Mehmet Demir ve Zeynep Ak görev almaktadır. Bugüne kadar 12 okula ulaşılmıştır.",
           "Projeyi Mehmet Demir ile Zeynep Ak yürütüyor. Şimdiye kadar 12 okula gittik."),
    ("en", "The bakery, which was founded in 1998 by Maria Lopez, currently produces approximately 1,500 loaves on a daily basis.",
           "Maria Lopez founded the bakery in 1998. It now bakes about 1500 loaves a day."),
    ("en", "It should be noted that the office will not be open on Monday, 5 May. Normal service resumes at 9 am on Tuesday.",
           "The office isn't open on Monday, May 5. We are back at 9 am on Tuesday."),
    ("en", "Customers are able to benefit from a 20% discount on all orders over $50 until the end of June.",
           "Orders over $50 get 20 percent off until the end of June."),
    ("en", "The trail, which extends for a distance of 12 km, connects Bergen and Voss and can be completed in 4 hours.",
           "The 12 km trail links Bergen and Voss. Allow 4 hours."),
    ("en", "Delivery is provided without charge for orders weighing up to 30 kg. Contact Tom Reed for further information.",
           "We deliver orders of up to 30 kg without charge. Questions? Ask Tom Reed."),
]


def test_rewording_that_keeps_every_fact_is_nearly_silent():
    results = [check_text.compare(before, after, lang) for lang, before, after in SAME]
    assert [d for r in results for d in r if d.certain] == []
    assert sum(1 for r in results if r) <= 2, results


# --- Turkish verb negation: negative form / positive form -------------------------------------------------

HARD_NEGATION = """
paylaşmayız paylaşırız|etmeyiz ederiz|edemeyiz ederiz|alamayız alırız|almazsın alırsın|gelmezsiniz gelirsiniz
almazlar alırlar|vermez verir|ısınmaz ısınır|görünmez görünür|solmaz solar|almazdı alırdı|gelmezmiş gelirmiş
çalışmıyor çalışıyor|gelmiyorum geliyorum|görmüyoruz görüyoruz|olmuyorsa oluyorsa|alamıyorsunuz alıyorsunuz
almadı aldı|gelmedim geldim|görmediniz gördünüz|bulmadılar buldular|yapmadık yaptık|gelmediyse geldiyse
almamış almış|gelmemiştir gelmiştir|görmemişler görmüşler|tamamlanmadı tamamlandı|tamamlamayız tamamlarız
almayacak alacak|gelmeyeceğiz geleceğiz|olmayacağını olacağını|alamayacaksınız alacaksınız
gelmeyebilir gelebilir|almayabiliriz alabiliriz|olamayabilir olabilir
kullanılmamalı kullanılmalı|girmemelisiniz girmelisiniz|kullanılmamalıdır kullanılmalıdır
olmasın olsun|gelmesinler gelsinler|dokunmayın dokunun|girmeyiniz giriniz|gitmeyelim gidelim|almayayım alayım
olmazsa olursa|gelmezseniz gelirseniz|olmasa olsa|gelmeseydi gelseydi|almasanız alsanız
olmayan olan|bilmeyenler bilenler|almadığı aldığı|gelmediğimiz geldiğimiz|olmadıkça oldukça|görmeyince görünce
almayıp alıp|olmayarak olarak|ödemeksizin ödeyerek|yapmaksızın yaparak
yapmamak yapmak|ödenmemesi ödenmesi|açılmamasını açılmasını|gelmemeniz gelmeniz
değil evet|değildir evet|değilse evet|yoktur vardır|yoktu vardı|yokmuş varmış"""
SOFT_NEGATION = """
almam alırım|yapmam yaparım|gelemem gelebilirim|göstermem gösteririm
ödemeden ödeyip|almadan alarak|ücretsiz ücretli|kablosuz kablolu|şekersizdir şekerlidir|arızasız arızalı
ödememe ödeme|yoksa varsa|anlaşmazlık anlaşma"""
ASCII = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")


def pairs(table):
    return [tuple(x.split()) for line in table.strip().splitlines() for x in line.split("|")]


def negation(before, after, lang="tr"):
    return [d for d in check_text.compare(before, after, lang) if d.kind == "negation"]


@pytest.mark.parametrize("sure,no,yes", [(True, *p) for p in pairs(HARD_NEGATION)]
                         + [(False, *p) for p in pairs(SOFT_NEGATION)])
def test_turkish_negation_is_seen_in_every_form(sure, no, yes):
    for a, b in ((no, yes), (no.translate(ASCII), yes.translate(ASCII)),
                 (check_text.lower(no, "tr").replace("i", "İ").replace("ı", "I").upper(), yes)):
        for before, after in ((a, b), (b, a)):
            found = negation(f"Bu ürün için {before} demek doğru olur.", f"Bu ürün için {after} demek doğru olur.")
            assert [d.certain for d in found] == [sure], (before, after)


@pytest.mark.parametrize("before,after", [
    ("Verilerinizi üçüncü kişilerle paylaşmayız.", "Verilerinizi üçüncü kişilerle paylaşırız."),
    ("Kargo ücreti almayız.", "Kargo ücreti alırız."), ("Ek ücret talep etmeyiz.", "Ek ücret talep ederiz."),
    ("Bu üründe iade kabul edemeyiz.", "Bu üründe iade kabul ederiz."),
    ("Kurulum için ücret almam.", "Kurulum için ücret alırım."),
    ("Kartınızdan çekim yapmam.", "Kartınızdan çekim yaparım."),
    ("Ürün yarın gelmeyebilir.", "Ürün yarın gelebilir."), ("Kapak açık olmasın.", "Kapak açık olsun."),
    ("Kapağa dokunma!", "Kapağa dokun!"),  # a bare command is told from the noun only at the end of a sentence
])
def test_reviewed_turkish_negations_are_found(before, after):
    assert negation(before, after) and negation(after, before)


@pytest.mark.parametrize("word", """almayı almaya alması almasını almasından almadır almamız firmayız firmadan klimayı mahkemeden
    kelimeyi tamam tamamı imam hamam sinemadan elmasın karmaşa karmaşık umuyoruz gömüyor zamanında namaz ramazan yılmaz temmuz komedi
    fransız hırsız yalnız sensiniz geliyorsunuz almakta sistemden akşamdan mayıs mayın""".split())
def test_words_that_only_look_negative(word):
    assert negation(f"Burada {word} var, dedi.", "Burada bir şey var, dedi.") == []


@pytest.mark.parametrize("before,after", [
    ("Kimliğimi göstermem gerekiyor.", "Kimliğimi göstereceğim."),         # "my showing it"
    ("Cihazı kullanmadan önce kılavuzu okuyun.", "Cihazı kullanmaya başlarken önce kılavuzu okuyun."),
    ("Bu görüşmeden sonra karar verdik.", "Görüşüp karar verdik."),
])
def test_ambiguous_form_settled_by_the_next_word(before, after):
    assert negation(before, after) == []


def test_possible_nouns_are_only_places_to_look():
    for before, after in (("Selin Korkmaz aradı.", "Selin aradı."), ("Ahmet'in olmasın dedi.", "Ahmet'in olsun dedi."),
                          ("Verileri yok ederiz.", "Verileri sileriz.")):
        found = negation(before, after)
        assert found and not any(d.certain for d in found) and found[0].note


@pytest.mark.parametrize("lang,before,after", [
    ("en", "The warranty does not cover water damage. It covers fire.", "The warranty covers water damage. It does not cover fire."),
    ("tr", "Su hasarını karşılamayız. Yangını karşılarız.", "Su hasarını karşılarız. Yangını karşılamayız."),
    ("tr", "İade kabul etmeyiz, değişim yaparız.", "İade kabul ederiz, değişim yapmayız."),
])
def test_negation_that_moved_to_another_clause_is_a_place_to_look(lang, before, after):
    assert [(d.status, d.certain) for d in negation(before, after, lang)] == [("order", False)]


def test_reordered_clauses_keep_their_negation():
    assert negation("We do not cover water damage. We cover fire.", "We cover fire, but we do not cover water damage.", "en") == []


# --- false alarms and gaps found in review --------------------------------------------------------------

@pytest.mark.parametrize("rule,text", [
    ("tr-onem", "Su burada önemli bir rol oynuyor."), ("tr-ceviri", "Bu adım yeni kapılar aralıyor."),
    ("tr-kaynaksiz", "Uzmanlar, fiyatın artacağını belirtiyor."),
    ("tr-isim-zinciri", "Ankara'nın ilçelerinin okullarının listesi hazır."),
    ("en-copula", "A 5\" pipe serves as a drain for a 7\" tank."),
])
def test_variant_is_reported(rule, text):
    assert rule in rules(text, rule[:2])


@pytest.mark.parametrize("lang,text", [
    ("en", "It is not raining. It is just cold."),
    ("tr", "Uzmanlar Odası Başkanı Ayşe Kaya, fiyatın arttığını belirtti."),
])
def test_named_source_and_plain_denial_are_left_alone(lang, text):
    assert rules(text, lang) == set()


# --- command line ------------------------------------------------------------------------------------

def run(*args, timeout=None):
    return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], capture_output=True, encoding="utf-8",
                          timeout=timeout)


@pytest.mark.parametrize("piece,times", [
    ("a-", 20_000), ("<!--", 20_000), ("a_", 20_000), ("_", 40_000), ("in", 20_000), ("„", 20_000),
    ("bread, milk and eggs. ", 20_000), ("bread, milk and eggs.\n", 20_000), ("toplamaktadır. ", 20_000),
    ("5 elma, Ali 7 TL, ", 20_000), ("almayız, ", 20_000), ("mama", 40_000), ("ne ", 40_000), ("ücretsiz", 20_000),
], ids=lambda x: str(x)[:8].strip())
def test_long_input_finishes(tmp_path, piece, times):
    path = tmp_path / "long.txt"
    path.write_text("x" + piece * times + "x", encoding="utf-8")
    other = tmp_path / "other.txt"
    other.write_text("x", encoding="utf-8")
    for lang in ("tr", "en"):  # the limit is generous because the machine is often busy
        assert run("check", path, "--lang", lang, timeout=60).returncode == 0
        assert run("compare", path, other, "--lang", lang, timeout=60).returncode == 0


def test_too_large_file_is_refused(tmp_path):
    big, small = tmp_path / "big.txt", tmp_path / "small.txt"
    big.write_text("bread, milk and eggs. " * 55_000, encoding="utf-8")
    small.write_text("x", encoding="utf-8")
    for args in (("check", big), ("compare", small, big)):
        out = run(*args, "--lang", "en", timeout=60)
        assert out.returncode == 2 and "too large" in out.stderr and "500,000 bytes" in out.stderr


def test_limits_are_stated_in_help_output_and_skill(tmp_path):
    path = tmp_path / "a.txt"
    path.write_text("x", encoding="utf-8")
    skill = " ".join((SKILL / "SKILL.md").read_text(encoding="utf-8").split())
    for text in (run("--help").stdout, run("compare", path, path, "--lang", "en").stdout, skill):
        for limit in check_text.LIMITS:  # word for word, so the three cannot drift apart
            assert limit in " ".join(text.split()), limit
    for limit in ("numbers written as words", "single name that starts a sentence", "at least", "conditions", "yapma"):
        assert limit in " ".join(check_text.LIMITS), limit


def test_json_carries_the_limits(tmp_path):
    path = tmp_path / "a.txt"
    path.write_text("x", encoding="utf-8")
    assert json.loads(run("compare", path, path, "--lang", "tr", "--json").stdout) == {
        "differences": [], "limits": check_text.LIMITS}
    out = json.loads(run("check", path, "--lang", "tr", "--json").stdout)
    assert out["findings"] == [] and "not proof" in " ".join(out["limits"])
    assert '"differences"' in run("--help").stdout and '"limits"' in run("--help").stdout


def test_skill_asks_for_cut_sentences_and_never_for_invention():
    returned = (SKILL / "SKILL.md").read_text(encoding="utf-8").split("## Return")[1]
    assert "sentences you cut" in " ".join(returned.split())
    for name, rule, words in (("english.md", "en-promo", "never make it up"), ("turkish.md", "tr-tanitim", "uydurmayın")):
        doc = (SKILL / "references" / name).read_text(encoding="utf-8")
        assert words in next(x for x in doc.splitlines() if f"`{rule}`" in x)


def test_cli_reports_and_does_not_judge(tmp_path):
    out = run("check", FIXTURES / "machine_tr.md", "--lang", "tr")
    assert out.returncode == 0
    assert "tr-sadece-degil" in out.stdout and "not proof" in out.stdout
    a, b = tmp_path / "a.txt", tmp_path / "b.txt"
    a.write_text("Ücret 1.500,50 TL.", encoding="utf-8")
    b.write_text("Ücret 1.500 TL.", encoding="utf-8")
    out = run("compare", a, b, "--lang", "tr", "--json")
    assert out.returncode == 0
    assert json.loads(out.stdout)["differences"][0]["status"] == "changed"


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
