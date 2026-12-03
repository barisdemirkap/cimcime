from cimcime import pronounce


def test_acronyms_spelled_as_english_letters():
    assert pronounce.apply("DNS ve HTTP") == "dienes ve eyçtitipi"


def test_words_and_name_untouched():
    assert pronounce.apply("Cimcime JSON okur") == "Cimcime JSON okur"


# ---- mixed-language spans ----
def test_explicit_markers_split_and_strip():
    assert pronounce.split_spans("Yeni açık {en}remote code execution{/en} türünde.") == [
        ("tr", "Yeni açık "), ("en", "remote code execution"), ("tr", " türünde.")]
    assert pronounce.strip_markers("A {en}Apache Tomcat{/en} B") == "A Apache Tomcat B"
    assert pronounce.strip_markers("a {EN}x{/EN} b") == "a x b"


def test_unclosed_marker_is_dropped_not_spoken():
    assert pronounce.strip_markers("a {en}b") == "a b"
    assert all("{" not in t for _l, t in pronounce.split_spans("a {en}b"))


def test_no_english_means_single_turkish_span():
    assert pronounce.split_spans("Bugün hava çok güzel ve yeni bir haber var.") == [
        ("tr", "Bugün hava çok güzel ve yeni bir haber var.")]


def test_auto_detects_obvious_english_run():
    spans = pronounce.split_spans("Kritik bir remote code execution açığı bulundu.")
    assert ("en", "remote code execution") in spans
    assert "".join(t for _l, t in spans) == "Kritik bir remote code execution açığı bulundu."


def test_auto_detects_product_names():
    spans = pronounce.split_spans("Apache Tomcat için yama çıktı.")
    assert spans[0] == ("en", "Apache Tomcat")


def test_auto_is_conservative():
    for s in ("Ankara Belediyesi yeni bir karar aldı.", "Bin ay önce el ele verdik.",
              "Apache", "CVE-2025-1234 açığı 1.2.3 sürümünde.", "DNS ve HTTP"):
        assert [l for l, _t in pronounce.split_spans(s)] == ["tr"], s


def test_auto_never_includes_acronyms_or_turkish_letters():
    spans = pronounce.split_spans("Windows remote code execution RCE ve güvenlik açığı")
    en = [t for l, t in spans if l == "en"]
    assert en == ["Windows remote code execution"]
    assert any(l == "tr" and "RCE" in t for l, t in spans)


def test_turkish_suffix_after_apostrophe_stays_turkish():
    spans = pronounce.split_spans("Apache Tomcat'te açık var.")
    assert spans[0] == ("en", "Apache Tomcat") and spans[1][0] == "tr" and spans[1][1].startswith("'te")


def test_acronym_inside_english_span_is_spaced_letters():
    assert pronounce.apply_english("the RCE bug") == "the R C E bug"
    assert pronounce.apply_english("JSON parser") == "JSON parser"
