from cimcime import pronounce


def test_acronyms_spelled_as_english_letters():
    assert pronounce.apply("DNS ve HTTP") == "dienes ve eyçtitipi"


def test_words_and_name_untouched():
    assert pronounce.apply("Cimcime JSON okur") == "Cimcime JSON okur"
