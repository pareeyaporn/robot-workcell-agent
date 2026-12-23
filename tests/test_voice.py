"""From a recording to an instruction. The speech model itself is not needed here."""

import base64
import time

import numpy as np
import pytest

from workcell.offline_planner import explain_plan
from workcell.voice import (
    RATE,
    Heard,
    Words,
    as_answer,
    correct,
    decode,
    keep,
    recordings,
    understand,
    word_errors,
)

SPEECH = 0.1 * np.sin(np.arange(RATE) / 10).astype(np.float32)  # loud enough, and one second


class Says:
    """A listener that always hears the same."""

    def __init__(self, text, sure=-0.2):
        self._words = Words(text, sure)
        self.calls = 0

    def words(self, sound, hint=""):
        self.calls += 1
        self.hint = hint
        return self._words


@pytest.mark.parametrize("written, meant", [
    ("put the red parts in bin be", "put the red parts in bin B"),
    ("Put the red parts in been a", "Put the red parts in bin A"),
    ("put the red parts in bin 8", "put the red parts in bin A"),
    ("good parts to eh, damaged parts to reject", "good parts to A, damaged parts to reject"),
    ("green parts go to be and blue parts go to hey", "green parts go to B and blue parts go to A"),
    ("put the read parts in bin A", "put the red parts in bin A"),
    ("move to red parts to A", "move two red parts to A"),
    ("put too damaged cubes in reject", "put two damaged cubes in reject"),
    ("move for blue cubs to be", "move four blue cubes to B"),
])
def test_common_mishearings_are_corrected_and_shown(written, meant):
    text, fixes = correct(written)
    assert text == meant
    assert fixes
    assert explain_plan(text)


@pytest.mark.parametrize("text", [
    "good parts to A, damaged parts to reject", "put the red parts in bin a",
    "move all the cubes to bin B", "sort everything on the belt", "actually, put those in B",
    "move two red parts to A", "move the red parts to A", "I want the good parts to be in A",
])
def test_clear_instructions_stay_as_they_are(text):
    corrected, fixes = correct(text)
    assert corrected.lower() == text.lower()
    assert not fixes


@pytest.mark.parametrize("said, option", [
    ("B.", "B"), ("be", "B"), ("Bin A, please", "A"), ("eh", "A"), ("the reject bin", "Reject"),
    ("bin A, bin A", "A"), ("bin A, bin B", None), ("Capital B", "B"), ("Ben B", "B"),
    ("put them in B", "B"), ("Reject", "Reject"), ("C", None), ("", None), ("the red ones", None),
])
def test_a_short_answer_picks_an_option(said, option):
    assert as_answer(said, ["A", "B", "Reject"]) == option


def test_without_a_question_a_letter_is_no_answer():
    assert as_answer("B", []) is None


def test_silence_and_short_recordings_never_reach_the_model():
    listener = Says("put everything in A")
    for sound in (np.zeros(RATE, np.float32), SPEECH[:RATE // 10], np.zeros(0, np.float32)):
        heard = understand(sound, listener)
        assert heard.problem and not heard.text
    assert listener.calls == 0


@pytest.mark.parametrize("listener", [
    Says(""), Says(" . "), Says("Thank you."), Says("put it in the fridge", sure=-1.6)])
def test_invented_or_unclear_words_do_nothing(listener):
    heard = understand(SPEECH, listener)
    assert heard.problem and not heard.text


def test_says_what_it_heard_and_what_it_changed():
    heard = understand(SPEECH, Says(" Move to red parts to A."))
    assert heard == Heard("Move two red parts to A", "Move to red parts to A", [["to", "two"]])
    assert understand(SPEECH, Says("Bee."), ["A", "B"]) == Heard("B", "Bee", [["Bee", "B"]])


def test_junk_after_a_short_answer_is_dropped_and_options_are_hinted():
    listener = Says("Capital B. // // // //")
    assert understand(SPEECH, listener, ["A", "B", "Reject"]).text == "B"
    assert "bin A, bin B, Reject" in listener.hint
    understand(SPEECH, listener)
    assert "belt" in listener.hint


def test_sound_from_the_page_is_checked():
    samples = np.array([0, 16384, -32768], "<i2")
    assert decode(base64.b64encode(samples.tobytes()).decode()).tolist() == [0, 0.5, -1]
    for wrong in ("not sound!", base64.b64encode(b"odd").decode(), "A" * 2_000_000):
        with pytest.raises(ValueError):
            decode(wrong)


@pytest.mark.parametrize("written, meant", [
    ("Good parts to A, damage parts to reject", "Good parts to A, damaged parts to reject"),
    ("damage anything to reject", "damaged anything to reject"),
    ("Good, red parts go to bin A", "good red parts go to bin A"),
    ("reject the defaults", "reject the defects"),
    ("damage the parts", "damage the parts"),
    ("damage parts", "damage parts"),
    ("move the good, then inspect", "move the good, then inspect"),
    ("Good blue circles to be damaged, anything to reject, leave green parts",
     "Good blue circles to B, damaged anything to reject, leave green parts"),
    ("green parts to be good red parts to A", "green parts to B, good red parts to A"),
    ("I want the parts to be damaged", "I want the parts to be damaged"),
    ("I want all parts to be damaged then put in bin A",
     "I want all parts to be damaged then put in bin A"),
])
def test_mistakes_heard_with_a_real_voice(written, meant):
    assert correct(written)[0] == meant


def test_the_last_recording_of_each_sentence_counts(tmp_path):
    assert recordings(tmp_path) == {}
    for number, sound in ((3, SPEECH), (1, SPEECH), (3, SPEECH / 2)):
        keep(tmp_path, sound, Heard("B", "be", [["be", "B"]]), number)
        time.sleep(0.01)
    kept = recordings(tmp_path)
    assert list(kept) == [1, 3]
    assert np.allclose(kept[3], SPEECH / 2, atol=1e-3)


@pytest.mark.parametrize("written, errors", [
    ("Put the red parts in bin A.", 0), ("put the read parts in bin A", 1),
    ("put red parts in bin A", 1), ("put the red parts in in bin A", 1), ("", 7)])
def test_counts_wrong_words(written, errors):
    assert word_errors("put the red parts in bin A", written) == errors
