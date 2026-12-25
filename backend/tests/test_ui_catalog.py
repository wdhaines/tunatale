"""Per-language UI catalogs (tunatale-xqqz.2): the data files, their citations, and the route.

Design: .beads-tasks/briefs/design-xqqz2-ui-catalogs-2026-12.md § 1-2 and § 5 (C5-C7).
Owner 2026-12-03: every target-language word cites its source; a word with no
source is not written. These checks make a missing or drifted citation red.
C1-C4 (keys, placeholders, plural categories, tool screens) run in vitest,
where en.ts and Intl.PluralRules live: frontend/src/lib/i18n/catalogs.test.ts.
"""

from __future__ import annotations

import copy
import gzip
import json
import re
import unicodedata
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from app.languages import _CONFIGS, get_language, get_ui_catalog_path, get_verb_chart_path
from app.main import app
from app.plugins.languages.ceb.wolff_cards import load_lexicon
from app.srs.database import SRSDatabase
from app.storage.store import ContentStore
from scripts.check_cabonce_citations import fold

PLUGINS = Path(__file__).resolve().parents[1] / "app" / "plugins" / "languages"

# § 1: the lexical sources each language may cite. Cebuano cites Wolff's
# dictionary only (grammar references for an inflected form go in form_note);
# Norwegian and Slovene cite Anki's own translations, MediaWiki or a dictionary,
# each with a `ref`. Cebuano also takes "draft" (owner 2026-12-07, tunatale-xqqz.8: "We need a way
# to get everything into Cebuano"): an Opus-drafted word no source backs, flagged as such, in an
# entry marked `drafted`.
# Cebuano also cites Cabonce's English-Cebuano Visayan Dictionary (1983) (owner 2026-12-07,
# tunatale-xqqz.10, "ref + local check"): the ref names the page, the English headword and the quoted
# rendering (`pdf_page` is the PDF's page; the printed page is 4 lower). Its OCR lives only on the owner's laptop, so CI checks the ref's shape here and
# backend/scripts/check_cabonce_citations.py checks each quote against the OCR locally.
ALLOWED_SOURCES = {
    "ceb": {"wolff", "draft", "cabonce", "kwf", "name", "loan"},
    "no": {"anki", "mediawiki", "dictionary", "name"},  # name: aam8.2, the owner's 12-07 rule for Cebuano
    "sl": {"anki", "mediawiki", "dictionary", "name"},  # name: aam8.3, as Norwegian's
    # aam8.4: Norwegian's sources, with Wiktionary as the dictionary, and Cebuano's loan (app, sync, wifi): Tagalog
    # writes those English words as they are, and a loan never blocks a label (the owner's 12-07 rule).
    "tl": {"anki", "mediawiki", "dictionary", "name", "loan"},
}


# Keys Cebuano carries that no and sl leave English: aria-only labels (a phone never shows them, xqqz.6's rule)
# and the verb chart's own labels (only Cebuano registers a verb chart). tunatale-aam8.2 / aam8.3.
ARIA_ONLY_AND_VERB_CHART = {
    "readTabs.aria", "soundsWrong.letterAria", "reviewSessions.sessionNavAria", "reviewSessions.rewriteHelpAria",
    "clozeModal.ariaDialog", "cards.actionsFor", "settings.themeAriaLabel", "readDrill.play", "readDrill.playModel",
    "readDrill.reveal", "wordSpan.hiddenWord",
    "reference.howToRead", "reference.jumpTo", "reference.showLiterary", "reference.verbType", "reference.aspect",
    "reference.sameAsAbove", "reference.noForm",
}  # fmt: skip


def _catalog_files() -> dict[str, Path]:
    return {p.parent.parent.name: p for p in sorted(PLUGINS.glob("*/data/ui_catalog.json"))}


def _load(code: str) -> dict:
    return json.loads(_catalog_files()[code].read_text(encoding="utf-8"))


def _texts(entry: dict) -> list[str]:
    text = entry["text"]
    return [text] if isinstance(text, str) else list(text.values())


CABONCE_PAGES = 1140


def _cabonce_errors(key: str, word: dict) -> list[str]:
    ref = word.get("ref")
    if not (
        isinstance(ref, dict)
        and isinstance(ref.get("pdf_page"), int)
        and 1 <= ref["pdf_page"] <= CABONCE_PAGES
        and ref.get("headword")
        and ref.get("quote")
    ):
        return [f"C5 {key}: a cabonce citation needs a ref with pdf_page (1-{CABONCE_PAGES}), headword and quote"]
    lemma = fold(word.get("lemma") or word["form"])
    # At a word start (review F6: a bare substring passed 'o' against any quote); a lemma of two
    # letters or fewer must be a whole word. 'daut' still carries in 'daotan', 'pahiangay' in '-pahiangay'.
    tail = r"(?![a-z])" if len(lemma) <= 2 else ""
    if not re.search(rf"(?<![a-z]){re.escape(lemma)}{tail}", fold(ref["quote"])):
        return [f"C5 {key}: cabonce quote {ref['quote']!r} does not carry {word.get('lemma') or word['form']!r}"]
    return []


def _kwf_errors(key: str, word: dict) -> list[str]:
    """KWF 2022 (the orthography guide): ref {page: printed page, section, quote}; the quote carries the lemma."""
    ref = word.get("ref")
    if not (isinstance(ref, dict) and isinstance(ref.get("page"), int) and ref.get("section") and ref.get("quote")):
        return [f"C5 {key}: a kwf citation needs a ref with page, section and quote"]
    lemma = fold(word["lemma"])
    tail = r"(?![a-z])" if len(lemma) <= 2 else ""  # as _cabonce_errors (review R6)
    if not re.search(rf"(?<![a-z]){re.escape(lemma)}{tail}", fold(ref["quote"])):
        return [f"C5 {key}: kwf quote {ref['quote']!r} does not carry {word['lemma']!r}"]
    return []


# A text token that is a unit symbol, not a word: Norwegian and Slovene write "om {count} d" (dag, dan).
UNIT_SYMBOLS = {"no": {"d"}, "sl": {"d"}}


def _uncited_tokens(code: str, entry: dict) -> list[str]:
    """Words of the text no cited form covers (review R2: the help text kept 'Hugpong' after pass 8
    dropped it from words[]). Placeholders and numbers are not words."""
    forms = {w["form"].casefold() for w in entry["words"]} | UNIT_SYMBOLS.get(code, set())
    tokens = (re.findall(r"\w[\w'’-]*", re.sub(r"\{[^}]*\}", " ", t)) for t in _texts(entry))
    return list(dict.fromkeys(t for ts in tokens for t in ts if not t.isdigit() and t.casefold() not in forms))


def source_errors(code: str, catalog: dict) -> list[str]:
    """C5: every word cites an allowed source, every `form` occurs in its text, and every word of the
    text is a cited form."""
    errors: list[str] = []
    allowed = ALLOWED_SOURCES.get(code, set())
    for key, entry in catalog["messages"].items():
        if not entry["words"]:
            errors.append(f"C5 {key}: no cited words")
        joined = " ".join(_texts(entry)).lower()
        for word in entry["words"]:
            if word.get("source") not in allowed:
                errors.append(f"C5 {key}: source {word.get('source')!r} not allowed for {code}")
            if word.get("source") in {"anki", "mediawiki", "dictionary"} and not word.get("ref"):
                errors.append(f"C5 {key}: a {word['source']} citation needs a ref")
            if word.get("source") == "cabonce":
                errors.extend(_cabonce_errors(key, word))
            if word.get("source") == "kwf":
                errors.extend(_kwf_errors(key, word))
            # Owner 12-07: a name (Anki, CEFR) or an app loan (sync, tab) has no card, so it never gates.
            if word.get("source") in {"name", "loan"} and word.get("gates") is not False:
                errors.append(f"C5 {key}: a {word['source']} word never gates")
            if not re.search(rf"(?<![\w-]){re.escape(word['form'].lower())}(?![\w-])", joined):
                errors.append(f"C5 {key}: form {word['form']!r} not in text")
            if word.get("source") == "draft":
                if not entry.get("drafted"):
                    errors.append(f"C5 {key}: a draft word in an entry not marked drafted")
                if not word.get("lemma") or word.get("lemma_from") not in {"table", "surface", "root"}:
                    errors.append(f"C5 {key}: draft word {word['form']!r} needs a lemma and lemma_from")
        errors.extend(f"C5 {key}: text word {t!r} is not cited" for t in _uncited_tokens(code, entry))
    return errors


# C6g's one open class: usab 1b is 'na —', so 1b1 'again' is na usab, yet 25 keys cite it on a bare
# Usab (the Again button) or on a verb form (nausab, pag-usab). Which sense each should cite is a
# grounding question of its own (tunatale-3yg4 comment, 12-11). Pinned below: fixing it turns red.
def wolff_errors(catalog: dict, lexicon) -> list[str]:
    """C6: a Cebuano citation resolves in the shipped lexicon.

    The entry id exists, a form with `label` exists in it, and SOME sense of that
    form has `n == sense` AND a gloss containing `gloss`. Sense numbers repeat
    within a form (usab has two sense "1"), so the pair is matched, never n alone.

    C6g: a sense under a parent whose label is only governing words (pa 1b 'dílì, walà —') needs
    one of those words in the text. Eight citations of pa 1b2 'before' sat on 'Uban pa' and
    '{count} pa' until the 12-11 review (tunatale-3yg4).
    """
    by_id: dict[str, list[dict]] = {}
    for rec in lexicon.entries:
        by_id.setdefault(rec["id"], []).append(rec)
    errors: list[str] = []
    for key, entry in catalog["messages"].items():
        for word in entry["words"]:
            if word.get("source") != "wolff":
                continue
            recs = by_id.get(word["entry"])
            if not recs:
                errors.append(f"C6 {key}: entry {word['entry']!r} not in the lexicon")
                continue
            forms = [f for rec in recs for f in rec["forms"] if f["label"] == word["label"]]
            if not forms:
                errors.append(f"C6 {key}: entry {word['entry']!r} has no form {word['label']!r}")
                continue
            if not any(
                s["n"] == word["sense"] and word["gloss"] in (s["gloss"] or "") for f in forms for s in f["senses"]
            ):
                errors.append(
                    f"C6 {key}: no sense n={word['sense']!r} glossing {word['gloss']!r} in {word['entry']}/{word['label']}"
                )
                continue
            text, sense = set(re.findall(r"\w+", fold(" ".join(_texts(entry))))), word["sense"] or ""
            for f in forms:
                for parent in f["senses"]:
                    n, gloss = parent["n"] or "", parent["gloss"] or ""
                    governing = re.fullmatch(r"([^—]+) —", gloss)
                    if not (n and sense != n and sense.startswith(n) and governing):
                        continue
                    if not text & {fold(w) for w in governing.group(1).split(", ")}:
                        errors.append(f"C6g {key}: {word['entry']} {sense} needs {governing.group(1)!r} in the text")
    return errors


@pytest.fixture(scope="module")
def lexicon():
    return load_lexicon()


class TestFacet:
    def test_cebuano_registers_its_catalog(self):
        path = get_ui_catalog_path("ceb")
        assert path is not None
        assert path.name == "ui_catalog.json"
        assert path.is_file()

    def test_norwegian_registers_its_catalog(self):
        path = get_ui_catalog_path("no")
        assert path is not None
        assert path.is_file()

    def test_slovene_registers_its_catalog(self):
        path = get_ui_catalog_path("sl")
        assert path is not None
        assert path.is_file()

    def test_tagalog_registers_its_catalog(self):
        path = get_ui_catalog_path("tl")
        assert path is not None
        assert path.is_file()

    def test_every_catalog_file_is_registered_by_its_plugin(self):
        """A file nobody registers would be checked here and never served."""
        files = _catalog_files()
        assert files, "no ui_catalog.json found: the glob is wrong"
        for code, path in files.items():
            assert get_ui_catalog_path(code) == path, code


class TestCitations:
    def test_every_shipped_catalog_cites_allowed_sources(self):
        for code in _catalog_files():
            assert source_errors(code, _load(code)) == [], code

    def test_every_cebuano_citation_resolves_in_wolff(self, lexicon):
        assert wolff_errors(_load("ceb"), lexicon) == []

    def test_the_cebuano_catalog_is_the_reviewed_draft(self):
        """Measured 2026-12-05: the xhigh third pass (submodule c94639f) carries 90 keys and 153 cited words.

        Less the 12 listenPreview.* keys and review.backToLesson, which retired with
        Mark as Listened (tunatale-5i1p.16): 77 keys, 127 words. The fourth pass (tunatale-xqqz.8,
        2026-12-07, add_pass4.py in the tools folder) adds 23 short daily-screen labels: 100 keys, 180 words.
        The fifth (owner 2026-12-07, "everything into Cebuano") drafts 359 of the other 364 (four read the same as English; one is a counter),
        flagged `drafted`: 459 keys, 1564 words; a drafted word Wolff backs is cited, the rest are source "draft".
        The seventh (tunatale-xqqz.10, add_pass7.py) rewords to the sources' words; Ang duha and Tan-aw daan
        are two words each where Pareho and Preview were one: 1566 words.
        lessonPlayer.role.names (tunatale-h0q3.92, 2026-12-07) adds Ngalan, cited to Wolff's ngálan "name":
        460 keys, 1567 words.
        The eight described speakers (tunatale-h0q3.101, owner 2026-12-10): 468 keys, 1584 words, four of
        them drafted (Wolff prints no speaker labels; his dialogues say Drayber, Doktor and Mister).
        gradePage.studiedToday (tunatale-zkgh, 2026-12-10), drafted: 469 keys, 1600 words.
        gradePage.held (tunatale-oj7x, 2026-12-11), drafted: 470 keys, 1614 words; one text for both
        plural forms, since CLDR Cebuano puts 3 in "one".
        sentenceLine.part (tunatale-tegj.28, 2026-12-17), drafted, both words cited to Wolff: 472 keys, 1617 words.
        readDrill.example (tunatale-h0q3.109, 2026-12-17), drafted, Pananglitan cited to Wolff's sanglit paN-
        (his course heads its examples with it): 473 keys, 1618 words.
        The loading words and "No transcript available." left with the Loading… lines (tunatale-xnv9.12, 2026-12-21): 467 keys, 1611 words.
        The drill rows and the budget note of the Grade page (tunatale-h0q3.116, 2026-12-21): 22 drafted keys for
        gradePage.overBudget, every word cited to Wolff but the loan app: 488 keys.
        How the waiting drill cards come (tunatale-h0q3.117, 2026-12-21): 4 drafted keys, all cited to Wolff: 492 keys.
        The CEFR level setting (tunatale-ny9k, 2026-12-22): 5 drafted keys, all cited to Wolff but the loan awtomatiko: 497 keys.
        level.fromDefault (tunatale-3qfx, 2026-12-24), drafted, the loan awtomatiko alone: 498 keys, 1771 words."""
        cat = _load("ceb")
        assert cat["locale"] == "ceb"
        assert len(cat["messages"]) == 498  # +lessonPager.day (12-16), +sentenceLine.part, +readDrill.example (12-17)
        assert sum(len(e["words"]) for e in cat["messages"].values()) == 1771
        assert sum(bool(e.get("drafted")) for e in cat["messages"].values()) == 393

    def test_the_described_speakers_say_what_wolffs_dialogues_say(self):
        """h0q3.101: the titles are Wolff's own (Drayber, Doktor, Mister); the person's name never gates,
        so a label switches on its title word alone. The four Wolff has no label for are drafted."""
        cat = _load("ceb")["messages"]
        speakers = {k: e for k, e in cat.items() if k.startswith("speaker.")}
        assert {k: e["text"] for k, e in speakers.items()} == {
            "speaker.driver": "Drayber",
            "speaker.drFernandez": "Doktor Fernandez",
            "speaker.mrAbaya": "Mister Abaya",
            "speaker.mrGamelo": "Mister Gamelo",
            "speaker.dodongsWife": "Asawa ni Dodong",
            "speaker.maid": "Sulugoon",
            "speaker.womanAtTheDoor": "Babaye sa pultahan",
            "speaker.womanOnThePhone": "Babaye sa telepono",
        }
        assert sorted(k for k, e in speakers.items() if e.get("drafted")) == [
            "speaker.dodongsWife",
            "speaker.maid",
            "speaker.womanAtTheDoor",
            "speaker.womanOnThePhone",
        ]
        names = {w["form"] for e in speakers.values() for w in e["words"] if w["source"] == "name"}
        assert names == {"Fernandez", "Abaya", "Gamelo", "Dodong"}

    def test_no_cebuano_word_is_left_unsourced(self):
        """Pass 8 (owner 12-07, the decision page): every word is cited, a name, or a loan."""
        cat = _load("ceb")
        assert [w["form"] for e in cat["messages"].values() for w in e["words"] if w["source"] == "draft"] == []

    def test_the_norwegian_catalog_is_the_reviewed_draft(self):
        """Measured 2026-12-05: the xhigh first pass (tunatale-xqqz.6) carries 145 keys and 232 cited words;
        review.backToLesson retired with Mark as Listened (tunatale-5i1p.16): 144 and 229.
        The second pass (tunatale-aam8.2, 2026-12-09, design-aam8.2-nb-ui-catalog-2026-12-tools) adds the 277
        keys Cebuano carries that Norwegian did not, less the ones left English (below), and cards.stateKnown,
        new in en.ts so the Cards rows name their state: 422 keys, 1380 words.
        The loading words and "No transcript available." left with the Loading… lines (tunatale-xnv9.12, 2026-12-21): 417 keys, 1373 words. gradePage.overBudget retired
        (tunatale-h0q3.116): 416 keys, 1371 words."""
        cat = _load("no")
        assert cat["locale"] == "nb"
        assert len(cat["messages"]) == 416  # +lessonPager.day (12-16)
        assert sum(len(e["words"]) for e in cat["messages"].values()) == 1371
        assert cat["messages"]["grade.again"]["text"] == "Igjen"
        assert cat["messages"]["cards.suspend"]["text"] == "Deaktiver"

    def test_norwegian_leaves_aria_only_and_verb_chart_labels_english(self):
        """aam8.2 keeps xqqz.6's rule (a phone never shows an aria-only label) for the keys that arrived since,
        and leaves the verb chart's own labels English: only Cebuano registers a verb chart, so Norwegian
        never renders them. Cebuano carries every one of these."""
        assert set(_load("ceb")["messages"]) >= ARIA_ONLY_AND_VERB_CHART
        assert ARIA_ONLY_AND_VERB_CHART.isdisjoint(_load("no")["messages"])
        assert get_verb_chart_path("no") is None

    @pytest.mark.parametrize(
        ("code", "function_words", "at_least"),
        [
            # aam8.2 found 'de' (Planlegg de neste dagene) and 'Over' (Over budsjett) still gating.
            ("no", {
                "av", "i", "for", "til", "på", "om", "med", "fra", "etter", "før", "over", "uten", "ved", "inn", "ut", "ned",
                "og", "eller", "men", "så", "at", "som", "når", "enn", "en", "den", "det", "de", "ikke", "å",
            }, 300),
            # aam8.3: prepositions (s keys on z, as classla files it), conjunctions, ne, and še (xqqz.9).
            ("sl", {
                "v", "na", "za", "od", "do", "pred", "nad", "pod", "po", "pri", "z", "iz", "k", "o", "med", "brez", "čez",
                "ob", "namesto", "prek", "zunaj", "in", "ali", "ter", "pa", "da", "ko", "če", "ker", "kot", "odkar", "ne", "še",
            }, 150),
            # aam8.4: the case markers, mga, the linker, conjunctions, the negations, ay and the enclitic particles.
            ("tl", {
                "ang", "ng", "sa", "mga", "si", "ni", "kay", "na", "nasa", "mula", "may", "at", "o", "kung", "kapag", "para",
                "upang", "dahil", "pero", "ngunit", "kaya", "saka", "habang", "kahit", "nang", "kaysa", "hindi", "huwag", "ay",
                "ba", "pa", "din", "rin", "lang", "lamang", "muna",
            }, 400),
        ],
    )  # fmt: skip
    def test_a_function_word_gates_only_as_a_labels_only_word(self, code, function_words, at_least):
        """xqqz.9 F3: a preposition, conjunction, article, negation or the infinitive mark gates nothing, since
        the learner's deck need not card it; alone in a label it gates (Av, På, Før; čez {count} d), or the
        label could never switch."""
        entries = _load(code)["messages"].values()
        # A lone name or loan never gates and switches at once (ui_switch.switches_at_once): Tagalog's Nilo-load….
        lone = [
            e["words"][0] for e in entries if len(e["words"]) == 1 and e["words"][0]["source"] not in {"name", "loan"}
        ]
        among = [w for e in entries if len(e["words"]) > 1 for w in e["words"] if w["lemma"] in function_words]
        assert len(among) > at_least, "too few function words found: the filter is wrong"
        assert [w["form"] for w in among if w.get("gates", True)] == []
        assert [w["form"] for w in lone if w.get("gates") is False] == []

    def test_the_slovene_catalog_is_the_reviewed_draft(self):
        """Measured 2026-12-05: the xhigh first pass (tunatale-xqqz.7) carries 144 keys and 247 cited words;
        review.backToLesson retired with Mark as Listened (tunatale-5i1p.16): 143 and 244.
        The second pass (tunatale-aam8.3, 2026-12-09, design-aam8.3-sl-ui-catalog-2026-12-tools) adds the 278
        keys Norwegian carries that Slovene did not: 421 keys, 1367 words.
        The loading words and "No transcript available." left with the Loading… lines (tunatale-xnv9.12, 2026-12-21): 416 keys, 1359 words. gradePage.overBudget retired
        (tunatale-h0q3.116): 415 keys, 1357 words."""
        cat = _load("sl")
        assert cat["locale"] == "sl"
        assert len(cat["messages"]) == 415  # +lessonPager.day (12-16)
        assert sum(len(e["words"]) for e in cat["messages"].values()) == 1357
        assert cat["messages"]["grade.again"]["text"] == "Znova"
        assert cat["messages"]["cards.suspend"]["text"] == "Odloži"  # Anki sl's Suspend

    def test_slovene_leaves_norwegians_english_labels_and_inflect_english(self):
        """aam8.3 takes Norwegian's scope, so the aria-only and verb-chart keys stay English, and keeps
        xqqz.7's one exclusion: Inflect, since Slovene has no everyday verb for it (pregibati is grammar-book
        jargon; sklanjaj / spregaj split it by part of speech)."""
        messages = _load("sl")["messages"]
        assert ARIA_ONLY_AND_VERB_CHART.isdisjoint(messages)
        assert "tooltip.createInflectionCard" not in messages
        assert set(messages) == set(_load("no")["messages"]) - {"tooltip.createInflectionCard"}
        assert get_verb_chart_path("sl") is None

    def test_the_tagalog_catalog_is_the_reviewed_draft(self):
        """tunatale-aam8.4, 2026-12-09 (design-aam8.4-tl-ui-catalog-2026-12-tools): Slovene's 421 keys, drafted in
        standard Tagalog and cited word by word to Anki tl, MediaWiki tl or Wiktionary: 1428 words.
        The loading words and "No transcript available." left with the Loading… lines (tunatale-xnv9.12, 2026-12-21): 416 keys, 1422 words. gradePage.overBudget retired
        (tunatale-h0q3.116): 415 keys, 1419 words."""
        cat = _load("tl")
        assert cat["locale"] == "tl"
        assert len(cat["messages"]) == 415  # +lessonPager.day (12-16)
        assert sum(len(e["words"]) for e in cat["messages"].values()) == 1419
        assert cat["messages"]["grade.again"]["text"] == "Ulit"
        assert cat["messages"]["cards.reset"]["text"] == "Limutin"  # Anki tl's Reset Card: Limutin ang Card

    def test_tagalog_takes_slovenes_scope(self):
        """Norwegian's scope less Inflect, as Slovene's: Wiktionary's Tagalog has no verb for it (banghay is 'draft;
        outline; plot', konhuga a noun), so the button stays English."""
        messages = _load("tl")["messages"]
        assert set(messages) == set(_load("sl")["messages"])
        assert get_verb_chart_path("tl") is None

    def test_a_tagalog_count_reads_the_same_for_every_number(self):
        """Tagalog does not mark a noun's number after a numeral (5 bagong kard), and CLDR's tl 'one' covers 1, 2, 3, 5,
        7, 8 and 10 (frontend catalogs.test.ts measures it). So both forms are one text, and each keeps the count."""
        plurals = {k: e["text"] for k, e in _load("tl")["messages"].items() if isinstance(e["text"], dict)}
        assert len(plurals) > 20, "too few plural entries: the filter is wrong"
        assert [k for k, t in plurals.items() if set(t) != {"one", "other"} or t["one"] != t["other"]] == []
        assert [k for k, t in plurals.items() if "{count}" not in t["one"]] == []

    def test_a_slovene_date_takes_the_month_in_the_genitive(self):
        """2. septembra, not 2. september: Slovene grammar, written here. sessionDate.ts reads the month keys
        only to compose a date, so they carry the genitive."""
        months = ["januarja", "februarja", "marca", "aprila", "maja", "junija", "julija", "avgusta", "septembra",
                  "oktobra", "novembra", "decembra"]  # fmt: skip
        keys = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
                "november", "december"]  # fmt: skip
        messages = _load("sl")["messages"]
        assert [messages[f"reviewSessions.{k}"]["text"] for k in keys] == months

    def test_a_slovene_count_takes_singular_dual_plural_and_genitive_plural(self):
        """1 nova kartica, 2 novi kartici, 3 nove kartice, 5 novih kartic: Slovene grammar, written here,
        not read from the file. The category names are CLDR's for sl (one covers 101, brief § 3)."""
        assert _load("sl")["messages"]["gradePage.newCards"]["text"] == {
            "one": "{count} nova kartica",
            "two": "{count} novi kartici",
            "few": "{count} nove kartice",
            "other": "{count} novih kartic",
        }


class TestCardLemmas:
    """tunatale-xqqz.3: ``words[].lemma`` is the key TT files the word's card under.

    UI cards (tunatale-xqqz.4) are minted and read by it, so it follows the deck's own
    keying, read from a scratch copy of the live Cebuano deck on 2026-12-05.
    """

    @staticmethod
    def _words() -> list[dict]:
        return [w for e in _load("ceb")["messages"].values() for w in e["words"]]

    def test_a_short_pronoun_keys_on_its_own_card(self):
        """The deck carries ko 'I' and ka 'you (one person)' as cards of their own, and the
        reader resolves the short forms to them, so the catalog keys ko and ka, not ako and ikaw."""
        short = [w for w in self._words() if w.get("entry") in ("aku", "ikaw") and w["form"].lower() in ("ko", "ka")]
        assert short, "no short pronoun found: the filter is wrong"
        assert [w["lemma"] for w in short if w["lemma"] != w["form"].lower()] == []

    def test_a_pan_form_keys_on_its_own_stem(self):
        """Review F2: Wolff's sanglit is 'since'; its paN- form panánglit is 'for example'. A paN- form
        keys on its own stem, as Pangitaa (pangita) and Pangutan-on (pangutana) do."""
        pan_forms = [w for w in self._words() if w.get("label") == "paN-"]
        assert pan_forms, "no paN- form found: the filter is wrong"
        assert [w["lemma"] for w in pan_forms if not w["lemma"].startswith("pa")] == []

    def test_a_pa_form_keys_on_its_own_card(self):
        """A pa- form is a card of its own in the deck (pakaon 'feed' beside kaon 'eat'), as
        Ipakita (pakita) and Ipadayon (padayon) were: Patingog is patingog, not tingog 'sound, voice'."""
        pa_forms = [w for w in self._words() if w.get("label") == "pa-"]
        assert len({w["form"] for w in pa_forms}) >= 3, "the pa- forms went missing: the filter is wrong"
        assert [w["lemma"] for w in pa_forms if not w["lemma"].startswith("pa")] == []


class TestSloveneCardLemmas:
    """tunatale-xqqz.3: a Slovene ``words[].lemma`` is the key TT's lemmatizer (classla) files the word under.

    Measured 2026-12-05 by running classla over every drafted label (the tools folder's lemma_check.py).
    A participle keys on its adjective, as classla lemmatizes it; a one-word imperative keys on its
    infinitive, where classla, given the word alone, misreads it (Prikaži as an interjection, Oceni as
    ocena 'grade', Stavki as stavka 'strike').
    """

    @staticmethod
    def _lemmas() -> dict[str, set[str]]:
        out: dict[str, set[str]] = {}
        for e in _load("sl")["messages"].values():
            for w in e["words"]:
                out.setdefault(w["form"], set()).add(w["lemma"])
        return out

    def test_a_participle_keys_on_its_adjective(self):
        lemmas = self._lemmas()
        assert lemmas["Shranjeno"] == {"shranjen"}
        assert lemmas["Izklopljeno"] == {"izklopljen"}
        assert lemmas["izgovorjeno"] == {"izgovorjen"}

    def test_a_one_word_imperative_keys_on_its_infinitive(self):
        lemmas = self._lemmas()
        assert lemmas["Prikaži"] == {"prikazati"}
        assert lemmas["Oceni"] == {"oceniti"}
        assert lemmas["Stavki"] == {"stavek"}

    def test_a_word_keys_as_classla_reads_it_in_its_label(self):
        """aam8.3, measured with classla over every label: s is filed under z; ponovno before a noun is the
        adjective ponoven (ponovno učenje), and adverbial ponovno is itself (ponovno uporabljeno); 'ni bilo
        mogoče' reads mogoče as the adjective mogoč."""
        lemmas = self._lemmas()
        assert lemmas["s"] == {"z"}
        assert lemmas["Ponovno"] == {"ponoven"}
        assert lemmas["ponovno"] == {"ponoven", "ponovno"}
        assert lemmas["mogoče"] == {"mogoč"}


# A form the Tagalog lemma table reads as another word, so the catalog keys it by hand (aam8.4, measured with TT's
# lemmatizer over every label): the linker forms bagong and unang read as bagon 'wagon' and unan 'pillow', and the
# narrator chip K stands for Kuwentista.
TAGALOG_MISREADINGS = {("bagong", "bago"), ("unang", "una"), ("k", "kuwentista")}


def _tagalog_table() -> dict[str, set[str]]:
    """surface -> its lemmas (casefolded), from the committed tagalog_lemmas.tsv.gz."""
    out: dict[str, set[str]] = {}
    with gzip.open(PLUGINS / "tl" / "data" / "tagalog_lemmas.tsv.gz", "rt", encoding="utf-8") as fh:
        for line in fh:
            if not line.startswith("#"):
                surface, _upos, lemma, _default = line.rstrip("\n").split("\t")
                out.setdefault(surface, set()).add(lemma.casefold())
    return out


def tagalog_errors(catalog: dict, table: dict[str, set[str]]) -> list[str]:
    """C9: a Wiktionary citation names a headword of the Kaikki extract the lemma table was built from (the table
    carries it as a surface or a lemma), and each gating word keys on what TT's Tagalog lemma table reads: one of
    its form's readings (either case), or, for a form the table lacks (patugtugin, isalin), a lemma the table knows
    or the form itself, as the lemmatizer then keys it. TAGALOG_MISREADINGS are the exceptions."""
    known = {s.casefold() for s in table} | {lemma for lemmas in table.values() for lemma in lemmas}
    errors = []
    for key, entry in catalog["messages"].items():
        for word in entry["words"]:
            if word.get("source") == "dictionary":
                head = word.get("ref", "").removeprefix("wiktionary: ")
                if not word.get("ref", "").startswith("wiktionary: ") or head.casefold() not in known:
                    errors.append(f"C9 {key}: {word.get('ref')!r} is no Wiktionary headword the lemma table carries")
            if word.get("gates") is False:
                continue
            form, lemma = word["form"], word["lemma"].casefold()
            readings = table.get(form, set()) | table.get(form.lower(), set())
            fits = lemma in readings if readings else lemma in known or lemma == form.lower()
            if not fits and (form.lower(), lemma) not in TAGALOG_MISREADINGS:
                errors.append(f"C9 {key}: {form!r} keys on {lemma!r}; the lemma table reads {sorted(readings)}")
    return errors


class TestTagalogCardLemmas:
    """tunatale-xqqz.3 for Tagalog: ``words[].lemma`` is the key TT's Tagalog lemma table files the word under. The
    table keys a verb form on the Wiktionary verb it is a form of (burahin -> bura, makalimutan -> kalimutan)."""

    @pytest.fixture(scope="class")
    @classmethod
    def table(cls):
        return _tagalog_table()

    def test_every_tagalog_citation_and_lemma_fits_the_lemma_table(self, table):
        assert tagalog_errors(_load("tl"), table) == []

    def test_a_misread_linker_form_keys_on_its_base(self, table):
        """The table reads bagong as bagon 'wagon' and unang as unan 'pillow'; the catalog keys bago 'new', una 'first'."""
        assert table["bagong"] == {"bagon"} and table["unang"] == {"unan"}
        words = [w for e in _load("tl")["messages"].values() for w in e["words"]]
        assert {w["lemma"] for w in words if w["form"].lower() == "bagong"} == {"bago"}
        assert {w["lemma"] for w in words if w["form"].lower() == "unang"} == {"una"}

    def test_c9_refuses_a_lemma_off_the_table(self, table):
        cat = copy.deepcopy(_load("tl"))
        word = next(w for w in cat["messages"]["cards.delete"]["words"] if w["form"] == "Burahin")
        word["lemma"] = "burahin"
        assert tagalog_errors(cat, table) == [
            "C9 cards.delete: 'Burahin' keys on 'burahin'; the lemma table reads ['bura']"
        ]

    def test_c9_refuses_a_headword_the_extract_lacks(self, table):
        cat = copy.deepcopy(_load("tl"))
        word = next(w for w in cat["messages"]["grade.again"]["words"] if w["form"] == "Ulit")
        assert word["ref"] == "wiktionary: ulit"
        word["ref"] = "wiktionary: ulitzz"
        assert tagalog_errors(cat, table) == [
            "C9 grade.again: 'wiktionary: ulitzz' is no Wiktionary headword the lemma table carries"
        ]
        word["ref"] = "ulit"
        assert tagalog_errors(cat, table) == [
            "C9 grade.again: 'ulit' is no Wiktionary headword the lemma table carries"
        ]


def _ui_card_rows() -> set[tuple[str, str]]:
    """ui_cards.tsv's (text, disambig_key) rows, comments and the header row skipped (re-check note 2)."""
    lines = (PLUGINS / "ceb" / "data" / "ui_cards.tsv").read_text(encoding="utf-8").splitlines()
    rows = [line.split("\t") for line in lines if line and not line.startswith("#")]
    assert rows[0][:2] == ["text", "disambig_key"], "ui_cards.tsv's header moved: the parse is wrong"
    return {(r[0], r[1]) for r in rows[1:]}


def _known_keys() -> set[str]:
    """Every key a Cebuano card can be filed under: a lemma-table lemma, a lexicon hb (marks
    stripped), or a ui_cards.tsv row (review F3, findings-review-2026-12-07-pr524)."""
    data = PLUGINS / "ceb" / "data"
    with gzip.open(data / "cebuano_lemmas.tsv.gz", "rt", encoding="utf-8") as fh:
        keys = {line.split("\t")[2] for line in fh if not line.startswith("#")}
    keys |= {_strip(f["hb"]) for rec in load_lexicon().entries for f in rec["forms"] if f["hb"]}
    return keys | {text for text, _ in _UI_ROWS}


def _strip(s: str) -> str:
    s = unicodedata.normalize("NFD", s.lower())
    return "".join(c for c in s if not unicodedata.combining(c))


def key_errors(catalog: dict) -> list[str]:
    """C8: a cited word that gates names a card TT knows, so its label can switch at all.

    A plain gate names a known key. A sense gate names a ui_cards.tsv row with its disambig_key,
    since no table can mint a sense card (re-check note 1: usab|change had none)."""
    errors = []
    for key, entry in catalog["messages"].items():
        for word in entry["words"]:
            if word.get("source") == "draft" or word.get("gates") is False:
                continue
            gate = (word["lemma"].lower(), word.get("disambig_key", ""))
            if gate[1] and gate not in _UI_ROWS:
                errors.append(f"C8 {key}: sense card {gate[0]}|{gate[1]} has no ui_cards row")
            elif not gate[1] and gate[0] not in _KNOWN:
                errors.append(f"C8 {key}: lemma {word['lemma']!r} is no key TT knows")
    return errors


_UI_ROWS = _ui_card_rows()
_KNOWN = _known_keys()


class TestKnownKeys:
    def test_every_gating_lemma_is_a_known_key(self):
        assert key_errors(_load("ceb")) == []

    def test_the_header_row_is_no_key(self):
        assert ("text", "disambig_key") not in _UI_ROWS

    def test_a_sense_gate_needs_its_own_row(self):
        cat = copy.deepcopy(_load("ceb"))
        word = next(w for e in cat["messages"].values() for w in e["words"] if w.get("disambig_key") == "role")
        word["disambig_key"] = "rol"
        assert key_errors(cat) == [
            f"C8 {k}: sense card papel|rol has no ui_cards row"
            for k, e in cat["messages"].items()
            if any(w.get("disambig_key") == "rol" for w in e["words"])
        ]


class TestCitationChecksDiscriminate:
    """Sabotage drills: each plants one fault in a copy and asserts the fault is what fails."""

    def _ceb(self) -> dict:
        return copy.deepcopy(_load("ceb"))

    def test_c5_refuses_a_source_outside_the_list(self):
        cat = self._ceb()
        cat["messages"]["grade.again"]["words"][0]["source"] = "llm"
        assert source_errors("ceb", cat) == ["C5 grade.again: source 'llm' not allowed for ceb"]

    def _plant_draft(self, cat: dict) -> dict:
        """No draft word is left (pass 8), so a drill makes its own: readCloze.save's word, uncited."""
        word = cat["messages"]["readCloze.save"]["words"][0]
        word.update(source="draft", lemma_from="surface")
        return word

    def test_c5_refuses_a_draft_word_in_an_entry_not_marked_drafted(self):
        cat = self._ceb()
        self._plant_draft(cat)
        del cat["messages"]["readCloze.save"]["drafted"]
        assert source_errors("ceb", cat) == ["C5 readCloze.save: a draft word in an entry not marked drafted"]

    def test_c5_wants_a_draft_word_keyed(self):
        cat = self._ceb()
        word = self._plant_draft(cat)
        del word["lemma_from"]
        assert source_errors("ceb", cat) == [
            f"C5 readCloze.save: draft word {word['form']!r} needs a lemma and lemma_from"
        ]

    def test_c5_refuses_a_name_or_loan_that_gates(self):
        """A name or a loan has no card to wait on, so one that gates would hold its label in English forever."""
        for source in ("name", "loan"):
            cat = self._ceb()
            word = next(w for w in cat["messages"]["cards.synced"]["words"] if w["source"] == source)
            del word["gates"]
            assert source_errors("ceb", cat) == [f"C5 cards.synced: a {source} word never gates"], source

    def test_c5_wants_a_kwf_ref_with_page_section_and_quote(self):
        cat = self._ceb()
        word = next(w for w in cat["messages"]["tooltip.phrase"]["words"] if w["source"] == "kwf")
        del word["ref"]["section"]
        assert source_errors("ceb", cat) == [
            "C5 tooltip.phrase: a kwf citation needs a ref with page, section and quote"
        ]

    def test_c5_wants_the_kwf_quote_to_carry_the_lemma(self):
        cat = self._ceb()
        word = next(w for w in cat["messages"]["tooltip.phrase"]["words"] if w["source"] == "kwf")
        word["ref"]["quote"] = "mga pulong"
        assert source_errors("ceb", cat) == ["C5 tooltip.phrase: kwf quote 'mga pulong' does not carry 'pulungan'"]

    def test_c5_lets_a_norwegian_name_stand_when_it_never_gates(self):
        """aam8.2: the owner's 12-07 rule for Cebuano (a name has no card, so it never gates) holds for
        Norwegian, whose sources carry no Forvo, CEFR or TunaTale."""
        word = {"form": "Forvo", "lemma": "forvo", "source": "name", "gates": False}
        cat = {"messages": {"k": {"text": "Forvo", "words": [word]}}}
        assert source_errors("no", cat) == []
        del word["gates"]
        assert source_errors("no", cat) == ["C5 k: a name word never gates"]

    def test_c5_refuses_a_draft_word_outside_cebuano(self):
        cat = copy.deepcopy(_load("no"))
        cat["messages"]["grade.again"]["words"][0]["source"] = "draft"
        assert "C5 grade.again: source 'draft' not allowed for no" in source_errors("no", cat)

    def test_c5_refuses_a_form_missing_from_the_text(self):
        cat = self._ceb()
        cat["messages"]["grade.again"]["text"] = "Balik"
        assert source_errors("ceb", cat) == [
            "C5 grade.again: form 'Usab' not in text",
            "C5 grade.again: text word 'Balik' is not cited",
        ]

    def test_c5_refuses_an_entry_with_no_cited_word(self):
        cat = self._ceb()
        cat["messages"]["grade.again"]["words"] = []
        assert source_errors("ceb", cat) == [
            "C5 grade.again: no cited words",
            "C5 grade.again: text word 'Usab' is not cited",
        ]

    def test_c5_refuses_a_text_word_no_cited_form_covers(self):
        """Review R2 (findings-review-2026-12-07-pr525-526): pass 8 renamed the phrase button Pulungan…
        and dropped hugpong from words[], but the help text still said 'gamita ang Hugpong…'."""
        cat = self._ceb()
        entry = cat["messages"]["transcript.helpInstructions"]
        entry["text"] = entry["text"].replace("gamita ang Pulungan…", "gamita ang Hugpong…")
        assert source_errors("ceb", cat) == ["C5 transcript.helpInstructions: text word 'Hugpong' is not cited"]

    def test_c5_reads_no_placeholder_or_number_as_a_word(self):
        cat = self._ceb()
        assert cat["messages"]["gradePage.rangeDays"]["text"] == "{count} ka adlaw"
        cat["messages"]["gradePage.rangeDays"]["text"] = "{count} ka adlaw 10"
        assert source_errors("ceb", cat) == []

    def test_c5_lets_only_the_listed_unit_symbol_stand_uncited(self):
        """Norwegian and Slovene write 'om {count} d' (dag, dan): a unit symbol, not a word to card."""
        cat = copy.deepcopy(_load("no"))
        assert cat["messages"]["grade.dueIn"]["text"]["other"] == "om {count} d"
        cat["messages"]["grade.dueIn"]["text"]["other"] = "om {count} t"
        assert source_errors("no", cat) == ["C5 grade.dueIn: text word 't' is not cited"]

    def test_c5_wants_a_short_kwf_lemma_as_a_whole_word(self):
        """The Cabonce check's short-lemma tail (review F6), now on KWF too (review R6): 'o' is in 'pulong'."""
        cat = self._ceb()
        word = next(w for w in cat["messages"]["tooltip.phrase"]["words"] if w["source"] == "kwf")
        word["lemma"] = "pu"
        assert source_errors("ceb", cat) == ["C5 tooltip.phrase: kwf quote 'mga pulong o pulungan' does not carry 'pu'"]

    def test_c5_wants_a_ref_on_an_anki_citation(self):
        cat = {"messages": {"grade.again": {"text": "Igjen", "words": [{"form": "Igjen", "source": "anki"}]}}}
        assert source_errors("no", cat) == ["C5 grade.again: a anki citation needs a ref"]
        cat["messages"]["grade.again"]["words"][0]["ref"] = "studying-again"
        assert source_errors("no", cat) == []

    @staticmethod
    def _cabonce(ref) -> dict:
        word = {"form": "hugpong", "lemma": "hugpong", "source": "cabonce", "ref": ref}
        return {"messages": {"k": {"text": "hugpong", "words": [word]}}}

    def test_c5_accepts_a_cabonce_citation_with_a_full_ref(self):
        ref = {"pdf_page": 728, "headword": "phrase", "quote": "hugpong sa mga pulong"}
        assert source_errors("ceb", self._cabonce(ref)) == []

    @pytest.mark.parametrize(
        "ref",
        [
            None,
            "p. 728",
            {"headword": "phrase", "quote": "hugpong sa mga pulong"},
            {"pdf_page": 0, "headword": "phrase", "quote": "hugpong sa mga pulong"},
            {"pdf_page": 1141, "headword": "phrase", "quote": "hugpong sa mga pulong"},
            {"pdf_page": 728, "headword": "", "quote": "hugpong sa mga pulong"},
            {"pdf_page": 728, "headword": "phrase"},
        ],
    )
    def test_c5_wants_page_headword_and_quote_on_a_cabonce_citation(self, ref):
        assert source_errors("ceb", self._cabonce(ref)) == [
            "C5 k: a cabonce citation needs a ref with pdf_page (1-1140), headword and quote"
        ]

    def test_c5_wants_the_cabonce_quote_to_carry_the_lemma(self):
        """Spelling is folded (o/u, e/i, accents), so Cabonce's 'daotan' carries TT's 'daot'."""
        ref = {"pdf_page": 728, "headword": "phrase", "quote": "pamulong"}
        assert source_errors("ceb", self._cabonce(ref)) == ["C5 k: cabonce quote 'pamulong' does not carry 'hugpong'"]
        cat = self._cabonce({"pdf_page": 87, "headword": "bad", "quote": "daotan"})
        cat["messages"]["k"] = {
            "text": "Dautang",
            "words": [{**cat["messages"]["k"]["words"][0], "form": "Dautang", "lemma": "daut"}],
        }
        assert source_errors("ceb", cat) == []

    def test_c5_wants_the_lemma_at_a_word_start_in_the_quote(self):
        """Review F6: a bare substring test passed lemma 'o' against any quote (fold makes o u)."""
        cat = self._cabonce({"pdf_page": 728, "headword": "phrase", "quote": "hugpong sa mga pulong"})
        cat["messages"]["k"]["words"][0]["lemma"] = "o"
        assert source_errors("ceb", cat) == ["C5 k: cabonce quote 'hugpong sa mga pulong' does not carry 'o'"]
        cat["messages"]["k"]["words"][0]["lemma"] = "pong"
        assert source_errors("ceb", cat) == ["C5 k: cabonce quote 'hugpong sa mga pulong' does not carry 'pong'"]
        cat["messages"]["k"]["words"][0]["lemma"] = "pulong"
        assert source_errors("ceb", cat) == []

    def test_c8_refuses_a_lemma_no_card_is_filed_under(self):
        cat = self._ceb()
        word = next(w for w in cat["messages"]["grade.again"]["words"] if w["form"] == "Usab")
        word["lemma"] = "tipigi"
        assert key_errors(cat) == ["C8 grade.again: lemma 'tipigi' is no key TT knows"]

    def test_c8_skips_draft_and_non_gating_words(self):
        cat = self._ceb()
        word = next(w for w in cat["messages"]["grade.again"]["words"] if w["form"] == "Usab")
        word["gates"] = False
        word["lemma"] = "tipigi"
        assert key_errors(cat) == []

    def test_c5_refuses_a_cabonce_citation_outside_cebuano(self):
        cat = self._cabonce({"pdf_page": 728, "headword": "phrase", "quote": "hugpong sa mga pulong"})
        assert "C5 k: source 'cabonce' not allowed for no" in source_errors("no", cat)

    def test_c6_leaves_a_cabonce_word_to_the_local_check(self, lexicon):
        cat = self._cabonce({"pdf_page": 728, "headword": "phrase", "quote": "hugpong sa mga pulong"})
        assert wolff_errors(cat, lexicon) == []

    def test_c5_reads_every_plural_form(self):
        cat = {"messages": {"k": {"text": {"one": "{count} kard", "other": "{count} mga kard"}, "words": []}}}
        cat["messages"]["k"]["words"] = [{"form": "kard", "source": "wolff"}, {"form": "mga", "source": "wolff"}]
        assert source_errors("ceb", cat) == []

    def test_c6_refuses_a_wrong_sense_number(self, lexicon):
        cat = self._ceb()
        cat["messages"]["grade.again"]["words"][0]["sense"] = "9"
        assert wolff_errors(cat, lexicon) == ["C6 grade.again: no sense n='9' glossing 'do s.t. again' in usab/usab"]

    def test_c6_refuses_a_gloss_not_in_the_sense(self, lexicon):
        cat = self._ceb()
        cat["messages"]["grade.again"]["words"][0]["gloss"] = "play a game"
        assert wolff_errors(cat, lexicon) == ["C6 grade.again: no sense n='1' glossing 'play a game' in usab/usab"]

    def test_c6g_refuses_a_sense_whose_governing_word_is_not_in_the_text(self, lexicon):
        cat = self._ceb()
        word = next(w for w in cat["messages"]["soundsWrong.label.other"]["words"] if w["form"] == "pa")
        word.update(sense="1b2", gloss="before")
        assert wolff_errors(cat, lexicon) == ["C6g soundsWrong.label.other: pa_1 1b2 needs 'dílì, walà' in the text"]

    def test_c6g_passes_a_governed_sense_with_its_word_in_the_text(self, lexicon):
        cat = self._ceb()
        word = next(w for w in cat["messages"]["drillForms.progressHeading"]["words"] if w["form"] == "pa")
        assert (word["sense"], fold("Sa dili pa")) == ("1b2", "sa dili pa")
        assert [e for e in wolff_errors(cat, lexicon) if "progressHeading" in e] == []

    def test_c6g_refuses_usab_again_without_na(self, lexicon):
        # Wolff's usab 1b1 'again' is 'na —'; bare usab is 1 'also', pag-usab the verb v 1 (tunatale-3yg4).
        cat = self._ceb()
        word = cat["messages"]["drillCard.also"]["words"][0]
        word["sense"], word["gloss"] = "1b1", "again"
        assert wolff_errors(cat, lexicon) == ["C6g drillCard.also: usab 1b1 needs 'na' in the text"]

    def test_c6_refuses_an_unknown_entry_and_form(self, lexicon):
        cat = self._ceb()
        cat["messages"]["grade.again"]["words"][0]["entry"] = "zzzz"
        cat["messages"]["grade.hard"]["words"][0]["label"] = "zz-"
        assert wolff_errors(cat, lexicon) == [
            "C6 grade.again: entry 'zzzz' not in the lexicon",
            "C6 grade.hard: entry 'lisud' has no form 'zz-'",
        ]


@pytest.fixture
def catalog_app():
    """Cebuano, Norwegian, Slovene and Tagalog, each with its catalog, served side by side."""
    dbs = {code: SRSDatabase(":memory:") for code in ("ceb", "no", "sl", "tl")}
    app.state.srs_dbs = dbs
    app.state.content_stores = {code: ContentStore(":memory:") for code in dbs}
    app.state.languages = {code: get_language(code) for code in dbs}
    app.state.srs_db = dbs["no"]
    app.state.content_store = app.state.content_stores["no"]
    app.state.language = get_language("no")
    try:
        yield
    finally:
        for db in dbs.values():
            db.close()
        for attr in ("srs_dbs", "content_stores", "languages", "srs_db", "content_store", "language"):
            if hasattr(app.state, attr):
                delattr(app.state, attr)


async def _get(language: str):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.get("/api/ui-catalog", headers={"X-TT-Language": language})


class TestRoute:
    """C7: the messages without their citations, and {} for a language with no file."""

    async def test_cebuano_serves_text_only(self, catalog_app):
        resp = await _get("ceb")
        assert resp.status_code == 200
        body = resp.json()
        cat = _load("ceb")
        assert body == {"locale": "ceb", "messages": {k: e["text"] for k, e in cat["messages"].items()}}
        assert body["messages"]["grade.again"] == "Usab"

    async def test_a_plural_entry_is_served_as_its_categories(self, catalog_app):
        cat = _load("ceb")
        plural = next(k for k, e in cat["messages"].items() if isinstance(e["text"], dict))
        body = (await _get("ceb")).json()
        assert body["messages"][plural] == cat["messages"][plural]["text"]
        assert set(body["messages"][plural]) == {"one", "other"}

    async def test_norwegian_serves_its_own_catalog(self, catalog_app):
        body = (await _get("no")).json()
        assert body["locale"] == "nb"
        assert body["messages"]["grade.again"] == "Igjen"
        assert body["messages"] == {k: e["text"] for k, e in _load("no")["messages"].items()}

    async def test_slovene_serves_its_own_catalog(self, catalog_app):
        body = (await _get("sl")).json()
        assert body["locale"] == "sl"
        assert body["messages"]["grade.again"] == "Znova"
        assert body["messages"] == {k: e["text"] for k, e in _load("sl")["messages"].items()}
        assert set(body["messages"]["gradePage.newCards"]) == {"one", "two", "few", "other"}

    async def test_tagalog_serves_its_own_catalog(self, catalog_app):
        body = (await _get("tl")).json()
        assert body["locale"] == "tl"
        assert body["messages"]["grade.again"] == "Ulit"
        assert body["messages"] == {k: e["text"] for k, e in _load("tl")["messages"].items()}

    async def test_a_language_with_no_catalog_serves_none(self, catalog_app, monkeypatch):
        """Every registered language has a catalog since aam8.4, so Tagalog stands in with its facet turned off."""
        monkeypatch.setattr(_CONFIGS["tl"], "ui_catalog_path", None)
        resp = await _get("tl")
        assert resp.status_code == 200
        assert resp.json() == {"locale": "en", "messages": {}}
