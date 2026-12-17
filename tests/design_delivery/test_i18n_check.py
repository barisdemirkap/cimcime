import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "design_delivery"))

import i18n_check as ic  # noqa: E402


def _screen(d, name, body="<p>x</p>"):
    (d / name).write_text(f"<html lang=\"en\"><body>{body}</body></html>", encoding="utf-8")


def _png(d, name):
    (d / name).write_bytes(b"\x89PNG")


def test_matrix_complete_passes(tmp_path):
    for n in ("index.tr.html", "index.en.html", "index-dark.tr.html", "index-dark.en.html"):
        _screen(tmp_path, n)
    for n in ("index.tr", "index.en", "index-dark.tr", "index-dark.en"):
        for w in (360, 768, 1280):
            _png(tmp_path, f"{n}.{w}.png")
    problems, stats = ic.check_matrix(tmp_path, ("tr", "en"), ("light", "dark"), (360, 768, 1280))
    assert problems == [] and stats == {"screens": 4, "bases": 1}


def test_matrix_missing_locale_and_png(tmp_path):
    _screen(tmp_path, "index.tr.html")
    _screen(tmp_path, "index.en.html")
    _screen(tmp_path, "index-dark.tr.html")
    _png(tmp_path, "index.tr.360.png")
    problems, _ = ic.check_matrix(tmp_path, ("tr", "en"), ("light", "dark"), (360,))
    assert any("index [dark] en: HTML screen missing" in p for p in problems)
    assert any("index.en.360.png: PNG missing" in p for p in problems)


def test_matrix_bad_name(tmp_path):
    _screen(tmp_path, "index.html")
    problems, _ = ic.check_matrix(tmp_path, ("tr", "en"), ("light",), (360,))
    assert any("name is not" in p for p in problems)


def test_text_clean_screens_pass(tmp_path):
    _screen(tmp_path, "home.tr.html", "<p>Kaydet ayarlar</p>")
    _screen(tmp_path, "home.en.html", "<p>Save settings</p>")
    problems, _ = ic.check_text(tmp_path, ("tr", "en"))
    assert problems == []


def test_text_turkish_word_on_english_screen(tmp_path):
    vocab = {"tr": {"kaydet", "ayarlar"}, "en": {"save", "settings"}}
    _screen(tmp_path, "home.tr.html", "<p>Kaydet</p>")
    _screen(tmp_path, "home.en.html", "<p>Save kaydet</p>")
    problems, stats = ic.check_text(tmp_path, ("tr", "en"), vocab)
    assert any("'kaydet'" in p and "other locale only" in p for p in problems)
    assert stats["word_check"] is True and stats["words_only_tr"] == 2


def test_text_word_check_needs_catalogue_vocab(tmp_path):
    _screen(tmp_path, "home.en.html", "<p>Save kaydet</p>")
    problems, stats = ic.check_text(tmp_path, ("tr", "en"))
    assert not any("other locale" in p for p in problems) and stats["word_check"] is False


def test_catalogue_words(tmp_path):
    f = tmp_path / "tr.json"
    f.write_text(json.dumps({"nav": {"save": "Kaydet"}, "x": 3}), encoding="utf-8")
    assert ic.catalogue_words(f) == {"kaydet"}


def test_text_turkish_letters_on_english_screen(tmp_path):
    _screen(tmp_path, "home.tr.html", "<p>Şifre</p>")
    _screen(tmp_path, "home.en.html", "<p>Password şifre</p>")
    problems, _ = ic.check_text(tmp_path, ("tr", "en"))
    assert any("Turkish letters" in p for p in problems)


def test_catalogues(tmp_path):
    tr, en = tmp_path / "tr.json", tmp_path / "en.json"
    tr.write_text(json.dumps({"a": "Kaydet", "b": "Çıkış", "c": "Ayarlar"}), encoding="utf-8")
    en.write_text(json.dumps({"a": "Kaydet", "b": "Çıkış"}), encoding="utf-8")
    problems = ic.check_catalogues(tr, en)
    assert any("key 'a': English value identical" in p for p in problems)
    assert any("key 'c' missing" in p for p in problems)
    assert any("Turkish letters in English value" in p for p in problems)
    en.write_text(json.dumps({"a": "Save", "b": "Sign out", "c": "Settings"}), encoding="utf-8")
    assert ic.check_catalogues(tr, en) == []
