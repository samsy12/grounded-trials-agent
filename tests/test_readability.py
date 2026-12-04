import math

import pytest

from app.readability import readability, scores_from_counts, syllables, text_counts


@pytest.mark.parametrize(
    "word, expected",
    [("cat", 1), ("table", 2), ("make", 1), ("the", 1), ("participants", 4), ("2026", 4), ("tree", 1)],
)
def test_syllables(word, expected):
    assert syllables(word) == expected


def test_formulas_match_published_definitions():
    # 100 words, 5 sentences, 150 syllables: 20 words per sentence, 1.5 syllables per word.
    scores = scores_from_counts(words=100, sentences=5, syllables=150, polysyllables=10, letters=450)
    assert scores["fres"] == pytest.approx(206.835 - 1.015 * 20 - 84.6 * 1.5, abs=0.01)
    assert scores["fkgl"] == pytest.approx(0.39 * 20 + 11.8 * 1.5 - 15.59, abs=0.01)
    assert scores["gunning_fog"] == pytest.approx(0.4 * (20 + 10), abs=0.01)
    assert scores["smog"] == pytest.approx(1.0430 * math.sqrt(10 * 30 / 5) + 3.1291, abs=0.01)
    assert scores["coleman_liau"] == pytest.approx(0.0588 * 450 - 0.296 * 5 - 15.8, abs=0.01)
    assert scores["ari"] == pytest.approx(4.71 * 4.5 + 0.5 * 20 - 21.43, abs=0.01)


def test_counts():
    counts = text_counts("The study is open. Men can join! Is it safe?")
    assert counts["words"] == 10
    assert counts["sentences"] == 3


def test_plain_text_scores_easier_than_technical_text():
    plain = "This study tests a new pill. It is for men with prostate cancer. Visits take about one hour."
    technical = (
        "This randomized, double-blind, placebo-controlled investigation evaluates the efficacy and tolerability "
        "of an investigational androgen receptor inhibitor administered concomitantly with androgen deprivation "
        "therapy in participants with metastatic hormone-sensitive prostatic adenocarcinoma."
    )
    easy, hard = readability(plain), readability(technical)
    assert easy["fkgl"] < 8 < hard["fkgl"]
    assert easy["fres"] > hard["fres"]


def test_empty_text_gives_nan_scores():
    scores = readability("")
    assert scores["words"] == 0
    assert math.isnan(scores["fkgl"])
