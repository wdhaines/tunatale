"""A card whose word the app only shows changed says the form in use (tunatale-iiwm.18, DO 2)."""

from __future__ import annotations

import csv
import json
import re

import pytest

from app.cards.vocab_notetype import ALSO_FIELD
from app.plugins.languages.ceb import _DATA, _wolff_note_fields
from app.plugins.languages.ceb.app_labels import app_label_line

LIVE = "lungtad", "last (a period of time)"


def _table(name: str) -> list[dict[str, str]]:
    lines = [x for x in (_DATA / name).read_text(encoding="utf-8").splitlines() if x and not x.startswith("#")]
    return list(csv.DictReader(lines, delimiter="\t"))


def test_the_owners_card_shows_its_word_in_use():
    fields = _wolff_note_fields(*LIVE)
    assert fields[ALSO_FIELD] == "in the app: molungtad ~3 ka adlaw (will last about 3 days)"
    assert fields["Meaning"].startswith("last for a period of time")


@pytest.mark.parametrize(("word", "english"), [("lungtad", "stay long with a job"), ("balay", "house")])
def test_another_sense_and_another_word_say_nothing(word, english):
    assert app_label_line(word, english) is None


def test_every_app_verb_the_labels_only_show_changed_has_its_line():
    """The rule the table states, recounted from the label catalog: a new label or card cannot leave the gap."""
    messages = json.loads((_DATA / "ui_catalog.json").read_text(encoding="utf-8"))["messages"].values()
    verbs = {r["text"] for r in _table("ui_cards.tsv") if r["category"] == "verb"}
    bare, short = set(), set()
    for message in messages:
        text = message["text"] if isinstance(message["text"], str) else message["text"]["other"]
        for word in message.get("words", []):
            if word["lemma"] not in verbs:
                continue
            if word["form"].casefold() == word["lemma"]:
                bare.add(word["lemma"])
            elif len(re.findall(r"[^\W\d_][\w-]*", re.sub(r"\{\w+\}", "", text))) <= 4:
                short.add(word["lemma"])
    assert {r["word"] for r in _table("app_labels.tsv")} == short - bare


def test_every_line_is_a_label_the_app_shows():
    messages = json.loads((_DATA / "ui_catalog.json").read_text(encoding="utf-8"))["messages"].values()
    shown = set()
    for message in messages:
        texts = [message["text"]] if isinstance(message["text"], str) else message["text"].values()
        shown |= {re.sub(r"\{count\}", "3", t).rstrip(" ↩…") for t in texts}
    rows = _table("app_labels.tsv")
    assert [r["label"] for r in rows if r["label"] not in shown] == []
    assert not [r for r in rows if "; " in r["label"] + r["english"]]  # the line's own separator
