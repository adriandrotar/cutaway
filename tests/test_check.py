import pytest

from cutaway.check import hotwords, missing_words, names, number_word, words


def test_numbers_match_however_they_are_written() -> None:
    script = "Three hundred creatures, 64 of them, on an 8x8 grid"
    heard = "300 creatures, sixty-four of them, on an eight by eight grid"
    assert missing_words(script, heard) == ()
    assert words("8x8 and 1,000") == ["eight", "by", "eight", "and", "1000"]
    assert number_word(21) == "twentyone" and number_word(500) == "fivehundred"


def test_a_dropped_word_is_found() -> None:
    assert missing_words("tick it off, and your streak grows", "tick it off and your street grows") == ("streak",)


def test_repeats_count() -> None:
    assert missing_words("very very good", "very good") == ("very",)


def test_long_names_may_be_spelled_a_little_differently() -> None:
    assert missing_words("Tessera wakes", "Tesera wakes") == ()
    assert missing_words("a cat", "a cap") == ("cat",)  # short words must match exactly


def test_two_words_heard_as_one() -> None:
    assert missing_words("open Rift Coach now", "open RiftCoach now") == ()


def test_punctuation_and_case_are_ignored() -> None:
    assert missing_words("It's here — finally!", "its here finally") == ()


@pytest.mark.parametrize(("text", "found"), [
    ("Meet Streak, the tracker built on Playwright.", "Playwright"),
    ("This is Cutaway: one tool.", "Cutaway"),
])
def test_names_are_found_for_the_transcriber(text: str, found: str) -> None:
    assert found in names(text)


def test_the_title_is_expected_even_where_it_starts_a_line() -> None:
    # "Larder helps you…": a name at the start of a line looks like any other first word, so the title says it's one
    expected = hotwords({"intro": "Larder helps you plan.", "end": "Ask Ollie at Bloom HQ."}, "Larder")
    assert expected.split() == ["Larder", "Ollie", "Bloom", "HQ"]
    assert hotwords({"a": "Plain words only."}, "") == ""
