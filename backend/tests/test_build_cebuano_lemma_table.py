"""The Cebuano kaikki lemma-table builder (tunatale-u8nz.5).

Pins the builder's RULES against a tiny hand-written JSONL fixture — never the
real extract. The committed table itself is the oracle exercised by
``tests/test_cebuano_lemma_table.py``; these tests pin the shape of the rules
that produce it, probing near-misses BETWEEN the golden cases the way the
delegation audit demands.
"""

from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest

from app.srs.lemma_table import read_table_rows
from scripts.build_cebuano_lemma_table import (
    CORPUS_WORDS,
    _assimilate_mang,
    _is_vowel_initial,
    apply_contractions,
    apply_wolff_roots,
    assign_defaults,
    base_list_headwords,
    build_from_path,
    contracted_shapes,
    contraction_markers,
    corpus_capitalised,
    extract,
    extract_attested,
    extract_form_of,
    generate_forms,
    linker_rows,
    load_closed_class_markers,
)

# ── fixture helpers ───────────────────────────────────────────────────────────


def entry(word: str, pos: str, forms: tuple = ()) -> dict:
    e: dict = {"word": word, "pos": pos}
    if forms:
        e["forms"] = [{"form": f} for f in forms]
    return e


def inflected_entry(word: str, forms: list[dict]) -> dict:
    """Entry with a conjugation table (inflection-template tag)."""
    return {"word": word, "pos": "verb", "forms": forms}


def write_fixture(tmp_path, entries: list[dict]) -> Path:
    path = tmp_path / "fixture.jsonl"
    path.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")
    return path


# ── extract: POS map, headwords ───────────────────────────────────────────────


def test_every_mapped_pos_produces_a_self_headword_row():
    entries = [
        entry(w, p)
        for w, p in [
            ("balay", "noun"),
            ("lakaw", "verb"),
            ("maayo", "adj"),
            ("bihira", "adv"),
            ("ako", "pron"),
            ("ang", "det"),
            ("usah", "num"),
            ("sa", "prep"),
            ("ug", "conj"),
            ("aba", "intj"),
            ("ba", "particle"),
            ("Juan", "name"),
        ]
    ]
    verb_surfaces, nonverb, counts = extract(entries)
    assert verb_surfaces == {"lakaw": {"lakaw"}}
    assert set(nonverb) == {"balay", "maayo", "bihira", "ako", "ang", "usah", "sa", "ug", "aba", "ba", "juan"}
    assert nonverb["ug"] == {"CCONJ"}
    assert nonverb["juan"] == {"PROPN"}
    assert counts["verb"] == 1


def test_an_unmapped_pos_is_dropped_entirely():
    verb_surfaces, nonverb, counts = extract([entry("xyz", "symbol"), entry("abc", "affixy")])
    assert verb_surfaces == {} and nonverb == {}
    assert counts["symbol"] == 1 and counts["affixy"] == 1


def test_text_is_lowercased_and_accent_stripped():
    verb_surfaces, nonverb, _ = extract([entry("Iyót", "verb"), entry("MAAYO", "adj")])
    assert "iyot" in verb_surfaces
    assert "maayo" in nonverb


def test_a_word_failing_the_word_regex_is_dropped():
    verb_surfaces, nonverb, _ = extract([entry("123", "verb"), entry("a b", "noun")])
    assert verb_surfaces == {}
    assert nonverb == {}


# ── extract_attested: conjugation tables ───────────────────────────────────────


def test_inflection_template_opens_a_block_and_first_word_is_root():
    forms = [
        {"form": "ceb-infl-mo", "tags": ["inflection-template"]},
        {"form": "kaon"},
        {"form": "mokaon"},
        {"form": "mikaon"},
    ]
    verb_surfaces, root_form_count = extract_attested([inflected_entry("kaon", forms)])
    assert verb_surfaces == {"mokaon": {"kaon"}, "mikaon": {"kaon"}}
    # Counts attested FORMS (rule 5's tie-break), not blocks.
    assert root_form_count == {"kaon": 2}


def test_multiple_inflection_blocks_in_one_entry():
    forms = [
        {"form": "ceb-infl-mo", "tags": ["inflection-template"]},
        {"form": "kaon"},
        {"form": "mokaon"},
        {"form": "ceb-infl-mag", "tags": ["inflection-template"]},
        {"form": "kaon"},
        {"form": "magkaon"},
    ]
    verb_surfaces, root_form_count = extract_attested([inflected_entry("kaon", forms)])
    assert verb_surfaces == {"mokaon": {"kaon"}, "magkaon": {"kaon"}}
    assert root_form_count == {"kaon": 2}


def test_table_tags_and_canonical_forms_are_skipped():
    forms = [
        {"form": "ceb-infl-mo", "tags": ["inflection-template"]},
        {"form": "kaon"},
        {"form": "actor", "tags": ["table-tags"]},
        {"form": "canonical", "tags": ["canonical"]},
        {"form": "mokaon"},
    ]
    verb_surfaces, _ = extract_attested([inflected_entry("kaon", forms)])
    assert verb_surfaces == {"mokaon": {"kaon"}}


def test_affix_markers_are_skipped():
    forms = [
        {"form": "ceb-infl-mo", "tags": ["inflection-template"]},
        {"form": "kaon"},
        {"form": "-on"},
        {"form": "mag-"},
        {"form": "mokaon"},
    ]
    verb_surfaces, _ = extract_attested([inflected_entry("kaon", forms)])
    assert verb_surfaces == {"mokaon": {"kaon"}}


def test_forms_with_spaces_or_braces_are_skipped():
    forms = [
        {"form": "ceb-infl-mo", "tags": ["inflection-template"]},
        {"form": "kaon"},
        {"form": "ma kaon"},
        {"form": "{mokaon}"},
        {"form": "mokaon"},
    ]
    verb_surfaces, _ = extract_attested([inflected_entry("kaon", forms)])
    assert verb_surfaces == {"mokaon": {"kaon"}}


def test_table_labels_are_skipped():
    forms = [
        {"form": "ceb-infl-mo", "tags": ["inflection-template"]},
        {"form": "kaon"},
        {"form": "actor"},
        {"form": "obj"},
        {"form": "mokaon"},
    ]
    verb_surfaces, _ = extract_attested([inflected_entry("kaon", forms)])
    assert verb_surfaces == {"mokaon": {"kaon"}}


def test_alternative_and_obsolete_forms_are_skipped():
    forms = [
        {"form": "ceb-infl-mo", "tags": ["inflection-template"]},
        {"form": "kaon"},
        {"form": "mokaon", "tags": ["alternative"]},
        {"form": "mikaon", "tags": ["obsolete"]},
        {"form": "nikaon"},
    ]
    verb_surfaces, _ = extract_attested([inflected_entry("kaon", forms)])
    assert verb_surfaces == {"nikaon": {"kaon"}}


# ── generate_forms: affix rules ───────────────────────────────────────────────


def test_simple_prefixes():
    roots = {"kaon", "lakaw"}
    headword_upos = {r: {"VERB"} for r in roots}
    generated = generate_forms(roots, headword_upos)
    assert "mokaon" in generated
    assert "mikaon" in generated
    assert "nikaon" in generated
    assert "makakaon" in generated
    assert "nakakaon" in generated
    assert "makaon" in generated
    assert "nakaon" in generated
    assert "gikaon" in generated
    assert "ikaon" in generated
    assert "kakaon" in generated


def test_mag_nag_pag_takes_hyphen_before_vowel():
    roots = {"ampo", "lakaw"}
    headword_upos = {"ampo": {"VERB"}, "lakaw": {"VERB"}}
    generated = generate_forms(roots, headword_upos)
    assert "mag-ampo" in generated
    assert "nag-ampo" in generated
    assert "pag-ampo" in generated
    assert "maglakaw" in generated  # consonant-initial, no hyphen
    assert "naglakaw" in generated


def test_mang_assimilation():
    roots = {"batayan", "dag-om", "kaon", "itlog"}
    headword_upos = {r: {"VERB"} for r in roots}
    generated = generate_forms(roots, headword_upos)
    # p/b → drop and use m
    assert "mamatayan" in generated
    assert "namatayan" in generated
    assert "pamatayan" in generated
    # t/d/s → n
    assert "manag-om" in generated
    assert "nanag-om" in generated
    assert "panag-om" in generated
    # k → drop k
    assert "mangaon" in generated
    assert "nangaon" in generated
    assert "pangaon" in generated
    # other → plain mang
    assert "mangitlog" in generated
    assert "nangitlog" in generated
    assert "pangitlog" in generated


def test_assimilate_mang_helper():
    assert _assimilate_mang("mang", "batayan") == "mamatayan"  # p/b: drop p/b, add m
    assert _assimilate_mang("mang", "dag-om") == "manag-om"  # t/d/s: use n
    assert _assimilate_mang("mang", "kaon") == "mangaon"  # k: drop k
    assert _assimilate_mang("mang", "itlog") == "mangitlog"  # other: plain mang


def test_suffixes():
    roots = {"kaon", "lakaw"}
    headword_upos = {r: {"VERB"} for r in roots}
    generated = generate_forms(roots, headword_upos)
    assert "kaonon" in generated
    assert "kaonan" in generated
    assert "kaona" in generated
    assert "kaoni" in generated
    assert "gikaonan" in generated


def test_one_letter_roots_are_skipped():
    roots = {"a", "ka"}
    headword_upos = {r: {"VERB"} for r in roots}
    generated = generate_forms(roots, headword_upos)
    assert "moka" in generated  # "ka" is 2 letters
    assert "moa" not in generated  # "a" is 1 letter


def test_generated_forms_only_for_verb_and_adj_roots():
    # balay is noun-only, should get no generated forms
    roots = {"balay", "kaon"}
    headword_upos = {"balay": {"NOUN"}, "kaon": {"VERB"}}
    generated = generate_forms(roots, headword_upos)
    assert "mobalay" not in generated
    assert "nagbalay" not in generated
    assert "mokaon" in generated


def test_is_vowel_initial():
    assert _is_vowel_initial("ampo") is True
    assert _is_vowel_initial("kaon") is False
    assert _is_vowel_initial("") is False


# ── linker_rows ───────────────────────────────────────────────────────────────


def test_linker_rows_are_emitted_for_n_and_vowel_ending_headwords():
    nonverb = {"ako": {"PRON"}, "karon": {"NOUN"}, "sila": {"PRON"}}
    assert linker_rows(nonverb, set()) == {
        ("akong", "PRON", "ako"),
        ("karong", "NOUN", "karon"),
        ("silang", "PRON", "sila"),
    }


def test_a_candidate_already_a_surface_gets_no_linker_row():
    nonverb = {"ako": {"PRON"}}
    base = {"akong"}
    assert linker_rows(nonverb, base) == set()


def test_the_n_plus_g_source_wins_over_the_vowel_plus_ng_one():
    nonverb = {"karon": {"NOUN"}, "karo": {"NOUN"}}
    assert linker_rows(nonverb, set()) == {("karong", "NOUN", "karon")}


def test_a_consonant_final_headword_makes_no_linker():
    nonverb = {"tulog": {"ADJ"}}
    assert linker_rows(nonverb, set()) == set()


# ── assign_defaults ───────────────────────────────────────────────────────────


def test_a_non_verb_headword_keeps_its_default_reading():
    verb_surfaces = {}
    nonverb = {"kita": {"PRON", "VERB"}}
    attested = {}
    root_form_count = {}
    headword_upos = {"kita": {"PRON", "VERB"}}
    linkers = set()
    rows = assign_defaults(verb_surfaces, nonverb, attested, root_form_count, headword_upos, linkers)
    by = {(s, u, lem): d for s, u, lem, d in rows}
    assert by[("kita", "PRON", "kita")] == 1
    assert by[("kita", "VERB", "kita")] == 0


def test_an_intj_reading_never_wins_over_other_readings():
    verb_surfaces = {}
    nonverb = {"aray": {"INTJ", "NOUN"}}
    attested = {}
    root_form_count = {}
    headword_upos = {"aray": {"INTJ", "NOUN"}}
    linkers = set()
    rows = assign_defaults(verb_surfaces, nonverb, attested, root_form_count, headword_upos, linkers)
    by = {(s, u, lem): d for s, u, lem, d in rows}
    assert by[("aray", "NOUN", "aray")] == 1
    assert by[("aray", "INTJ", "aray")] == 0


def test_attested_verb_reading_beats_generated():
    verb_surfaces = {"mokaon": {"kaon", "kaon2"}}
    nonverb = {}
    attested = {"mokaon": {"kaon"}}
    root_form_count = {"kaon": 5, "kaon2": 1}
    headword_upos = {}
    linkers = set()
    rows = assign_defaults(verb_surfaces, nonverb, attested, root_form_count, headword_upos, linkers)
    by = {(s, u, lem): d for s, u, lem, d in rows}
    assert by[("mokaon", "VERB", "kaon")] == 1
    # kaon2 is not in attested, so it should not appear in the rows at all
    # because attested beats generated and only attested roots are kept
    assert ("mokaon", "VERB", "kaon2") not in by


def test_verb_headword_is_its_own_lemma():
    verb_surfaces = {"lakaw": {"lakaw"}}
    nonverb = {}
    attested = {}
    root_form_count = {}
    headword_upos = {"lakaw": {"VERB"}}
    linkers = set()
    rows = assign_defaults(verb_surfaces, nonverb, attested, root_form_count, headword_upos, linkers)
    by = {(s, u, lem): d for s, u, lem, d in rows}
    assert by[("lakaw", "VERB", "lakaw")] == 1


def test_a_verb_headword_beats_a_generated_reading_of_another_root():
    # `tipi` is a verb headword AND `tip` + -i. The headword keeps itself; the
    # generated reading stays as a non-default row. (The single-reading test
    # above cannot tell these apart: with one reading, any rule picks it.)
    verb_surfaces = {"tipi": {"tipi", "tip"}, "tip": {"tip"}}
    headword_upos = {"tipi": {"VERB"}, "tip": {"VERB"}}
    rows = assign_defaults(verb_surfaces, {}, {}, {}, headword_upos, set())
    by = {(s, u, lem): d for s, u, lem, d in rows}
    assert by[("tipi", "VERB", "tipi")] == 1
    assert by[("tipi", "VERB", "tip")] == 0


def test_attested_forms_are_not_roots_of_their_own(tmp_path):
    # Roots are HEADWORDS. An attested form (`mokaon`) must not grow forms of
    # its own (`momokaon`, `mokaonon`).
    forms = [
        {"form": "ceb-infl-mo", "tags": ["inflection-template"]},
        {"form": "kaon"},
        {"form": "mokaon"},
    ]
    # Wiktionary ALSO lists `mokaon` as a verb headword ("to eat"), which is the
    # shape that leaked in the real extract.
    source = write_fixture(tmp_path, [inflected_entry("kaon", forms), entry("mokaon", "verb")])
    output = tmp_path / "out.tsv.gz"
    build_from_path(source, output)
    with gzip.open(output, "rt") as fh:
        surfaces = {line.split("\t")[0] for line in fh if not line.startswith("#")}
    assert "mokaon" in surfaces
    assert "momokaon" not in surfaces
    assert "mokaonon" not in surfaces


def test_generated_prefers_verb_root_over_adj_only():
    verb_surfaces = {"matulog": {"tulog"}}
    nonverb = {}
    attested = {}
    root_form_count = {}
    headword_upos = {"tulog": {"ADJ"}}
    linkers = set()
    rows = assign_defaults(verb_surfaces, nonverb, attested, root_form_count, headword_upos, linkers)
    by = {(s, u, lem): d for s, u, lem, d in rows}
    assert by[("matulog", "VERB", "tulog")] == 1


def test_generated_prefers_shorter_root():
    verb_surfaces = {"form": {"longroot", "short"}}
    nonverb = {}
    attested = {}
    root_form_count = {}
    headword_upos = {"longroot": {"VERB"}, "short": {"VERB"}}
    linkers = set()
    rows = assign_defaults(verb_surfaces, nonverb, attested, root_form_count, headword_upos, linkers)
    by = {(s, u, lem): d for s, u, lem, d in rows}
    # short is shorter than longroot
    assert by[("form", "VERB", "short")] == 1


def test_every_surface_gets_exactly_one_default_row():
    verb_surfaces = {"mokaon": {"kaon"}}
    nonverb = {"ako": {"PRON"}}
    attested = {}
    root_form_count = {}
    headword_upos = {"kaon": {"VERB"}}
    linkers = {("akong", "PRON", "ako")}
    rows = assign_defaults(verb_surfaces, nonverb, attested, root_form_count, headword_upos, linkers)
    from collections import Counter

    assert all(v == 1 for v in Counter(s for s, _u, _l, d in rows if d).values())
    assert len({s for s, _u, _l, d in rows if d}) == len({s for s, _u, _l, _d in rows})


# ── end-to-end: the file the builder writes ───────────────────────────────────


# ── rule 1b: the plugin's own 625 list ────────────────────────────────────────

_BASE_HEADER = "category\tenglish\tcebuano\tstatus\n"


def write_base_list(tmp_path, rows: str) -> Path:
    path = tmp_path / "base.tsv"
    path.write_text("# comment\n" + _BASE_HEADER + rows, encoding="utf-8")
    return path


def test_a_base_list_word_wiktionary_lacks_stays_itself(tmp_path):
    # `orasan` "clock" is not in the fixture's dictionary, and oras is a verb
    # root, so without rule 1b it would default to oras + -an.
    source = write_fixture(tmp_path, [entry("oras", "verb")])
    base = write_base_list(tmp_path, "electronics\tclock\torasan\taccepted\n")
    output = tmp_path / "out.tsv.gz"
    stats = build_from_path(source, output, base)
    with gzip.open(output, "rt") as fh:
        rows = [line.rstrip("\n").split("\t") for line in fh if not line.startswith("#")]
    assert ["orasan", "NOUN", "orasan", "1"] in rows
    assert ["orasan", "VERB", "oras", "0"] in rows
    assert stats["base_list_added"] == 1


def test_base_list_categories_and_statuses(tmp_path):
    base = write_base_list(
        tmp_path,
        "verb\tsearch\tpangita\taccepted\n"
        "adjective\thot\tkainit\taccepted\n"
        "animal\tdog\tiro\tdictionary\n"
        "food\tpink\tzzq\tunconfirmed\n"  # not mintable: skipped
        "place\ttrain station\testasyon sa tren\taccepted\n",  # not one word: skipped
    )
    verbs, nonverb = base_list_headwords(base)
    assert verbs == {"pangita"}
    assert nonverb == {"kainit": {"ADJ"}, "iro": {"NOUN"}}


def test_a_word_wiktionary_has_keeps_wiktionarys_part_of_speech(tmp_path):
    source = write_fixture(tmp_path, [entry("init", "adj")])
    base = write_base_list(tmp_path, "animal\tthing\tinit\tdictionary\n")
    output = tmp_path / "out.tsv.gz"
    stats = build_from_path(source, output, base)
    with gzip.open(output, "rt") as fh:
        rows = [line.rstrip("\n").split("\t") for line in fh if not line.startswith("#")]
    assert ["init", "ADJ", "init", "1"] in rows
    assert not any(r[0] == "init" and r[1] == "NOUN" for r in rows)
    assert stats["base_list_added"] == 0


def test_no_base_list_adds_nothing(tmp_path):
    assert base_list_headwords(None) == (set(), {})
    assert base_list_headwords(tmp_path / "missing.tsv") == (set(), {})


# ── rule 2b: headwords Wiktionary defines only as a form of another word ──────


def form_of_entry(word: str, *targets: str, pos: str = "verb") -> dict:
    """An entry with one sense per target, each "<some form> of <target>"."""
    return {"word": word, "pos": pos, "senses": [{"form_of": [{"word": t}]} for t in targets]}


def derived_entry(word: str, template: str, *args: str) -> dict:
    """A verb entry whose etymology is one template: ``{{template|ceb|*args}}``."""
    positional = {str(i): value for i, value in enumerate(("ceb", *args), start=1)}
    return {
        "word": word,
        "pos": "verb",
        "senses": [{"glosses": ["x"]}],
        "etymology_templates": [{"name": template, "args": positional}],
    }


def built_rows(tmp_path, entries: list[dict]) -> set[tuple[str, str, str, int]]:
    out = tmp_path / "out.tsv.gz"
    build_from_path(write_fixture(tmp_path, entries), out)
    return {(s, u, lem, int(d)) for s, u, lem, d, _marker in read_table_rows(out)}


def test_a_headword_defined_only_as_a_form_names_the_word_it_is_a_form_of():
    assert extract_form_of([form_of_entry("andama", "andam")]) == {"andama": {"andam"}}


def test_a_headword_with_a_sense_of_its_own_is_not_a_form():
    # One "form of" sense beside a real one: the word means something itself.
    mixed = {"word": "tipi", "pos": "verb", "senses": [{"form_of": [{"word": "tip"}]}, {"glosses": ["to kill"]}]}
    assert extract_form_of([mixed]) == {}
    # The same split across two entries of the word (Wiktionary's etymology 1 / 2).
    assert extract_form_of([form_of_entry("tipi", "tip"), entry("tipi", "verb")]) == {}
    # An entry with no senses at all says nothing about being a form.
    assert extract_form_of([entry("lakaw", "verb")]) == {}


def test_a_form_of_target_is_normalized_and_must_be_another_single_word():
    assert extract_form_of([form_of_entry("andama", "Andám")]) == {"andama": {"andam"}}
    assert extract_form_of([form_of_entry("andama", "andama")]) == {}  # a form of itself names nothing
    assert extract_form_of([form_of_entry("andama", "andam na")]) == {}  # not one word
    # Every sense must name a usable target, or the headword keeps itself.
    assert extract_form_of([form_of_entry("andama", "andam", "andam na")]) == {}
    assert extract_form_of([form_of_entry("gikan", "kan", "gikan")]) == {}


def test_two_senses_can_name_two_words():
    assert extract_form_of([form_of_entry("panawa", "tawa", "sawa")]) == {"panawa": {"tawa", "sawa"}}


def test_only_verb_entries_are_read_for_form_of():
    # A noun "plural of" entry stays a noun headword (rule 1); rule 2b is about verbs.
    assert extract_form_of([form_of_entry("mga-bata", "bata", pos="noun")]) == {}
    assert extract_form_of([form_of_entry("-a", "andam")]) == {}  # not a word


def test_a_form_of_headword_takes_the_root_and_is_no_root_itself(tmp_path):
    rows = built_rows(tmp_path, [entry("andam", "verb"), form_of_entry("andama", "andam")])
    assert ("andama", "VERB", "andam", 1) in rows
    # No reading of its own: one would be a second VERB reading no tag could tell apart.
    assert not any(row[:3] == ("andama", "VERB", "andama") for row in rows)
    # Nothing in the table is filed under it either.
    assert not any(row[2] == "andama" for row in rows)


def test_forms_built_on_a_form_of_stem_take_the_stems_root(tmp_path):
    # bas-a is "imperative of basa", syncopated, so ma- + basa never produces
    # mabas-a: only the stem does. The form belongs to basa.
    rows = built_rows(tmp_path, [entry("basa", "verb"), form_of_entry("bas-a", "basa")])
    assert ("mabas-a", "VERB", "basa", 1) in rows
    assert ("nagbas-a", "VERB", "basa", 1) in rows
    assert ("mabasa", "VERB", "basa", 1) in rows  # the plain root's own form, untouched
    assert not any(row[2] == "bas-a" for row in rows)


def test_a_form_a_conjugation_table_already_lists_is_not_a_stem(tmp_path):
    # balia is in bali's own table AND has a form-of entry. The table carries
    # the paradigm, so nothing more is built on it (no `mobalia`, no `baliaa`).
    forms = [{"form": "ceb-infl-mo", "tags": ["inflection-template"]}, {"form": "bali"}, {"form": "balia"}]
    rows = built_rows(tmp_path, [inflected_entry("bali", forms), form_of_entry("balia", "bali")])
    assert ("balia", "VERB", "bali", 1) in rows
    surfaces = {row[0] for row in rows}
    assert "mobalia" not in surfaces
    assert "baliaa" not in surfaces


def test_a_stem_of_two_words_gives_its_forms_both_roots(tmp_path):
    rows = built_rows(tmp_path, [entry("tawa", "verb"), entry("sawa", "verb"), form_of_entry("panawa", "tawa", "sawa")])
    assert {row[2] for row in rows if row[0] == "mopanawa"} == {"tawa", "sawa"}


def test_a_form_of_headword_keeps_a_non_verb_reading_as_its_default(tmp_path):
    # A noun headword that is also "imperative of kaon": rule 5a still wins. The
    # form is syncopated (kan-a, where the generator makes kaona), so the VERB
    # reading can only have come from the form-of sense.
    rows = built_rows(tmp_path, [entry("kaon", "verb"), entry("kan-a", "noun"), form_of_entry("kan-a", "kaon")])
    assert ("kan-a", "NOUN", "kan-a", 1) in rows
    assert ("kan-a", "VERB", "kaon", 0) in rows


def test_a_headword_the_generator_reads_differently_stays_itself(tmp_path):
    # tipi "to kill" is also tip + -i. Nothing in Wiktionary calls it a form of
    # tip, so it keeps itself and the generated reading stays a non-default.
    rows = built_rows(tmp_path, [entry("tip", "verb"), entry("tipi", "verb")])
    assert ("tipi", "VERB", "tipi", 1) in rows
    assert ("tipi", "VERB", "tip", 0) in rows


def test_a_derived_headword_keeps_itself_whatever_its_etymology_says(tmp_path):
    # mogawas "to go out" has its own senses and an etymology of mo- + gawas.
    # That is a word DERIVED from gawas, not a form of it, and the rule that
    # would file it under its root was measured and rejected (2026-10-09): the
    # same shape is natawo "born" from tawo "person" and managat "to fish" from
    # dagat "sea". The ones that are plain inflection go in closed_class.tsv.
    rows = built_rows(tmp_path, [entry("gawas", "verb"), derived_entry("mogawas", "prefix", "mo", "gawas")])
    assert ("mogawas", "VERB", "mogawas", 1) in rows
    assert ("mogawas", "VERB", "gawas", 0) in rows


def test_the_report_counts_form_of_headwords(tmp_path):
    entries = [entry("andam", "verb"), form_of_entry("andama", "andam"), entry("gawas", "verb")]
    stats = build_from_path(write_fixture(tmp_path, entries), tmp_path / "out.tsv.gz")
    assert stats["form_of_count"] == 1


def test_build_from_path_writes_a_valid_table(tmp_path):
    entries = [
        entry("kaon", "verb"),
        entry("ako", "pron"),
        entry("maayo", "adj"),
    ]
    src = write_fixture(tmp_path, entries)
    out = tmp_path / "out.tsv.gz"
    stats = build_from_path(src, out)
    with gzip.open(out, "rt", encoding="utf-8") as fh:
        lines = fh.read().splitlines()
    assert lines[0] == f"#source_version=kaikki-{stats['sha256'][:12]}"
    rows = set(lines[1:])
    assert ("kaon\tVERB\tkaon\t1") in rows
    assert ("ako\tPRON\tako\t1") in rows
    assert ("maayo\tADJ\tmaayo\t1") in rows
    assert ("akong\tPRON\tako\t1\tnga") in rows


def test_writing_the_same_table_twice_is_reproducible(tmp_path):
    entries = [entry("kaon", "verb"), entry("ako", "pron")]
    src = write_fixture(tmp_path, entries)
    out1, out2 = tmp_path / "a.tsv.gz", tmp_path / "b.tsv.gz"
    build_from_path(src, out1)
    build_from_path(src, out2)
    assert out1.read_bytes() == out2.read_bytes()


def test_the_table_contains_all_four_sources(tmp_path):
    # Headword, attested, generated, linker
    forms = [
        {"form": "ceb-infl-mo", "tags": ["inflection-template"]},
        {"form": "kaon"},
        {"form": "mokaon"},
    ]
    entries = [
        inflected_entry("kaon", forms),
        entry("ako", "pron"),
        entry("lakaw", "verb"),  # Add a verb headword for generation
    ]
    src = write_fixture(tmp_path, entries)
    out = tmp_path / "out.tsv.gz"
    stats = build_from_path(src, out)
    with gzip.open(out, "rt", encoding="utf-8") as fh:
        lines = fh.read().splitlines()
    rows = set(lines[1:])
    # Headword
    assert ("kaon\tVERB\tkaon\t1") in rows
    # Attested
    assert ("mokaon\tVERB\tkaon\t1") in rows
    # Generated (from lakaw)
    assert ("molakaw\tVERB\tlakaw\t1") in rows
    # Linker
    assert ("akong\tPRON\tako\t1\tnga") in rows
    # Check that generated count is > 0
    assert stats["generated_count"] > 0


# ── rule 5b: Wolff roots (tunatale-tofg.3) ─────────────────────────────────────


def wolff_entry(head: str, *senses: tuple[str, str | None, str], subs: tuple = ()) -> dict:
    """A Wolff lexicon entry (``wolff_lexicon.json``'s shape): (pos, class formula, gloss) root
    senses, and sub-entries as (label, the same sense triples)."""

    def form(label, rows):
        senses = [{"pos": p, "n": None, "cls": c, "gloss": g, "phrase": None, "ex": None} for p, c, g in rows]
        return {"label": label, "wolff": label, "hb": label, "short": [], "xref": None, "senses": senses}

    return {"id": head, "heads": [head], "forms": [form(head, senses), *(form(lab, rows) for lab, rows in subs)]}


def wolff(*entries: dict):
    from app.plugins.languages.ceb.affixes import lexicon

    return lexicon(entries)


BILAR = wolff_entry("bilar", ("n", None, "vigil"), ("v", "A; b", "keep a wake"))
SABUT = wolff_entry("sabut", ("v", "A2", "understand"))


def test_an_unknown_inflected_word_gets_its_wolff_root():
    """mobilar has no row (Wiktionary heads bilar as a noun only); Wolff's bilar is a
    verb at its root that takes mu-, and bilar is a word of the table."""
    rows = {("bilar", "NOUN", "bilar", 1)}
    assert apply_wolff_roots(rows, ["mobilar"], wolff(BILAR)) == rows | {("mobilar", "VERB", "bilar", 1)}


def test_a_word_read_as_its_own_adjective_moves_to_its_root():
    """kasabot was its own adjective, so a lesson's kasabot never reached the sabot card
    (the owner moved the live card by hand, 2026-10-22). Its own reading stays, as a non-default."""
    rows = {("kasabot", "ADJ", "kasabot", 1), ("sabot", "VERB", "sabot", 1)}
    assert apply_wolff_roots(rows, ["kasabot"], wolff(SABUT)) == {
        ("kasabot", "ADJ", "sabot", 1),
        ("kasabot", "ADJ", "kasabot", 0),
        ("sabot", "VERB", "sabot", 1),
    }


def test_a_root_that_is_a_noun_at_wolffs_root_takes_no_forms():
    """A root whose own block in Wolff is all noun, its verbs only in sub-entries, is not
    a verb root; the table's non-default VERB reading of the word does not count."""
    root = wolff_entry("dagat", ("n", None, "sea"), subs=(("paN-", [("v", "A; a", "fish")]),))
    rows = {("dagat", "NOUN", "dagat", 1), ("dagat", "VERB", "dagat", 0)}
    assert apply_wolff_roots(rows, ["nadagat"], wolff(root)) == rows


def test_a_noun_reading_is_never_moved():
    """pagkaon 'food' is a word in its own right; the corpus diff showed nouns are where
    the decoder goes wrong (barangay as bárang + -ay)."""
    rows = {("pagkaon", "NOUN", "pagkaon", 1), ("kaon", "VERB", "kaon", 1)}
    assert apply_wolff_roots(rows, ["pagkaon"], wolff(wolff_entry("káun", ("v", "A; a", "eat")))) == rows


def test_an_affix_the_root_does_not_take_moves_nothing():
    rows = {("bilar", "NOUN", "bilar", 1)}
    unclassed = wolff_entry("bilar", ("v", None, "keep a wake"))
    assert apply_wolff_roots(rows, ["mobilar"], wolff(unclassed)) == rows


@pytest.mark.parametrize(
    ("word", "root", "table_root"),
    [
        # ka-an also makes nouns that have drifted from the root
        ("kalibotan", "líbut", "libot"),  # 'world', from 'go around'
        # §6.2's paN- and pag- are derivations, and where Cebuano lexicalizes most
        ("pangulo", "úlu", "ulo"),  # 'president', from 'head'
        ("pagtuo", "túu", "tuo"),  # 'belief', from 'believe'
    ],
)
def test_a_derivational_affix_moves_nothing(word, root, table_root):
    """Only the chart's inflections, and ma-un, move a word: the owner keeps the lexical
    derivations their own words (pagkaon, kamatayon, paagi; 2026-10-22)."""
    rows = {(table_root, "VERB", table_root, 1)}
    lex = wolff(wolff_entry(root, ("v", "AN; a", "a verb that takes paN-, mag- and -an")))
    assert apply_wolff_roots(rows, [word], lex) == rows


def test_a_word_under_five_letters_moves_nothing():
    """naka, maka: too short to tell from a function word (the corpus diff's ka + na-)."""
    rows = {("ulo", "VERB", "ulo", 1)}
    lex = wolff(wolff_entry("ulu", ("v", "A; a", "head")))
    assert apply_wolff_roots(rows, ["uloa"], lex) == rows
    assert ("uloha", "VERB", "ulo", 1) in apply_wolff_roots(rows, ["uloha"], lex)


def test_the_e_chooses_between_two_table_words_wolff_spells_alike():
    """Wolff's bílin is the table's bilin or its belen; ibilin has no e, so bilin."""
    rows = {("bilin", "VERB", "bilin", 1), ("belen", "NOUN", "belen", 1)}
    lex = wolff(wolff_entry("bílin", ("v", "A; c", "leave behind")))
    assert ("ibilin", "VERB", "bilin", 1) in apply_wolff_roots(rows, ["ibilin"], lex)


def test_a_root_two_table_words_spell_moves_nothing():
    """o and u are one vowel to Wolff: with kuyog and kuyug both words of the table, no row."""
    rows = {("kuyog", "VERB", "kuyog", 1), ("kuyug", "NOUN", "kuyug", 1)}
    assert apply_wolff_roots(rows, ["mikuyog"], wolff(wolff_entry("kúyug", ("v", "A; a", "go along")))) == rows


def test_a_hand_listed_word_is_left_to_its_hand_row():
    """natawo 'born' is listed in closed_class.tsv to keep itself; Wolff's táwu root block
    has 'be born' among its senses, so only the list keeps it from tawo 'person'."""
    tawu = wolff_entry("táwu", ("n", None, "person"), ("v", "B", "be born"))
    rows = {("tawo", "NOUN", "tawo", 1), ("natawo", "VERB", "natawo", 1)}
    assert ("natawo", "VERB", "tawo", 1) in apply_wolff_roots(rows, ["natawo"], wolff(tawu))
    assert apply_wolff_roots(rows, ["natawo"], wolff(tawu), keep={"natawo"}) == rows


def test_a_word_another_rule_already_rooted_is_untouched():
    rows = {("mipalit", "VERB", "palit", 1), ("palit", "VERB", "palit", 1)}
    assert apply_wolff_roots(rows, ["mipalit"], wolff(wolff_entry("palit", ("v", "A; a", "buy")))) == rows


def test_build_from_path_applies_wolff_roots_to_the_corpus_words(tmp_path):
    frequency = tmp_path / "freq.tsv.gz"
    with gzip.open(frequency, "wt", encoding="utf-8") as fh:
        fh.write("#total_tokens=9\nmobilar\t5\nbilar\t4\n")
    out = tmp_path / "out.tsv.gz"
    stats = build_from_path(
        write_fixture(tmp_path, [entry("bilar", "noun")]), out, frequency=frequency, wolff=wolff(BILAR)
    )
    assert stats["wolff_roots"] == 1
    with gzip.open(out, "rt", encoding="utf-8") as fh:
        assert "mobilar\tVERB\tbilar\t1" in fh.read().splitlines()


@pytest.mark.parametrize(("capitalised", "rooted"), [(5, False), (0, True)])
def test_build_from_path_reads_names_off_the_corpus_capitalised_column(tmp_path, capitalised, rooted):
    frequency = tmp_path / "freq.tsv.gz"
    with gzip.open(frequency, "wt", encoding="utf-8") as fh:
        fh.write(f"#total_tokens=6\nmoapil\t6\t{capitalised}\n")
    out = tmp_path / "out.tsv.gz"
    build_from_path(write_fixture(tmp_path, [entry("tawo", "noun")]), out, frequency=frequency, wolff=wolff(APIL))
    with gzip.open(out, "rt", encoding="utf-8") as fh:
        assert ("moapil\tVERB\tapil\t1" in fh.read().splitlines()) is rooted


def test_wolffs_i_meets_the_tables_e_only_in_a_word_spelled_with_e():
    """Wolff writes Spanish e as i, so his bílin spells the table's belen (nativity scene)
    as well as bilin: gibilin went to belen. A root with e needs a word with e."""
    rows = {("depensa", "NOUN", "depensa", 1)}
    lex = wolff(wolff_entry("dipinsa", ("v", "A; b", "defend")))
    assert ("gidepensahan", "VERB", "depensa", 1) in apply_wolff_roots(rows, ["gidepensahan"], lex)
    assert apply_wolff_roots(rows, ["gidipinsahan"], lex) == rows


def test_a_linker_form_of_a_word_is_not_a_root_of_its_own():
    """nakitang is nakita + the linker -ng, not na- + a root kitang."""
    rows = {("kitang", "VERB", "kitang", 1), ("nakita", "VERB", "kita", 1)}
    lex = wolff(wolff_entry("kitang", ("v", "A; a", "a made-up root")))
    assert apply_wolff_roots(rows, ["nakitang"], lex) == rows
    without = {("kitang", "VERB", "kitang", 1)}
    assert ("nakitang", "VERB", "kitang", 1) in apply_wolff_roots(without, ["nakitang"], lex)


def test_a_root_of_two_letters_moves_nothing():
    """magda (a name) as mag- + dá."""
    rows = {("da", "VERB", "da", 1)}
    assert apply_wolff_roots(rows, ["magda"], wolff(wolff_entry("dá", ("v", "A; a", "take")))) == rows


def test_only_a_content_word_is_a_root():
    """napud is na + the particle pud; liboan 'thousands' stays its own word (the owner,
    2026-10-22: the -an tens are words of their own)."""
    lex = wolff(wolff_entry("pud", ("v", "A; a", "a made-up verb")), wolff_entry("libu", ("v", "A; b", "count")))
    rows = {("pud", "PART", "pud", 1), ("libo", "NUM", "libo", 1), ("libo", "NOUN", "libo", 0)}
    assert apply_wolff_roots(rows, ["napud", "liboan"], lex) == rows
    # with the bare words in the corpus too: a word the table excludes is not respelled from it
    assert apply_wolff_roots(rows, ["napud", "liboan", "pud", "libo"], lex) == rows


def test_a_pronouns_homograph_is_a_root():
    """kita is 'we' by default and Wiktionary may have no verb reading at all; Wolff's kítà
    'see' is a verb at its root, and nakit-an is kita + na-an."""
    rows = {("kita", "PRON", "kita", 1)}
    lex = wolff(wolff_entry("kítà", ("v", "A; b", "see")))
    assert ("nakit-an", "VERB", "kita", 1) in apply_wolff_roots(rows, ["nakit-an"], lex)


def test_a_root_wiktionary_defaults_to_a_determiner_is_a_root_by_its_other_readings():
    """hurot 'used up' is a DET by Wiktionary's default, and a verb besides."""
    rows = {("hurot", "DET", "hurot", 1), ("hurot", "VERB", "hurot", 0)}
    lex = wolff(wolff_entry("hurut", ("v", "B; a", "be used up")))
    assert ("nahurot", "VERB", "hurot", 1) in apply_wolff_roots(rows, ["nahurot"], lex)


def test_a_root_the_table_lacks_is_spelled_as_the_corpus_spells_it():
    """apil 'join' is not in Wiktionary, so moapil had no table word to root to. The bare
    root in the corpus gives the spelling, the commonest first (apil before apel)."""
    lex = wolff(wolff_entry("apil", ("v", "A; a", "join")))
    assert apply_wolff_roots(set(), ["moapil", "apil", "apel"], lex) == {("moapil", "VERB", "apil", 1)}


# ── rule 6b's substring path (tunatale-y7kf) ──────────────────────────────────
#
# A root neither the table nor the corpus spells bare takes its spelling from the
# word itself (nag-kanayon), behind five gates: no row of its own, a prefix-only
# affix, not a name, not a substring the table reads as another word, not a contraction.

APIL = wolff_entry("apil", ("v", "A; a", "join"))


def test_a_root_neither_the_table_nor_the_corpus_spells_is_spelled_by_the_word_itself():
    assert apply_wolff_roots(set(), ["moapil"], wolff(APIL)) == {("moapil", "VERB", "apil", 1)}


def test_the_substring_keeps_the_words_own_e_or_i():
    """Wolff's i is also the table's e; the word's own letters decide (gikondena: kondena)."""
    lex = wolff(wolff_entry("kundina", ("v", "A; b", "condemn")))
    assert apply_wolff_roots(set(), ["gikondena"], lex) == {("gikondena", "VERB", "kondena", 1)}


def test_the_substring_path_leaves_a_word_with_a_row_of_its_own():
    """Gate 1: mapintas is Wiktionary's own adjective and stays so."""
    own = {("moapil", "ADJ", "moapil", 1)}
    assert apply_wolff_roots(own, ["moapil"], wolff(APIL)) == own


@pytest.mark.parametrize("word", ["apila", "apilan"])
def test_the_substring_path_needs_a_prefix(word):
    """Gate 2: suffix-only analyses are where names and loans come in (korea, media, silangan)."""
    assert apply_wolff_roots(set(), [word], wolff(APIL)) == set()


@pytest.mark.parametrize(("capitalised", "rooted"), [(4, False), (3, False), (2, True), (0, True)])
def test_the_substring_path_roots_no_name(capitalised, rooted):
    """Gate 3: a word the news writes capitalised half the time or more is a name
    (kawasaki, mongaya); measured, good words 0.00-0.32 and names 0.56-1.00."""
    out = apply_wolff_roots(set(), ["moapil"], wolff(APIL), counts={"moapil": 6}, capitalised={"moapil": capitalised})
    assert (out == {("moapil", "VERB", "apil", 1)}) is rooted


def test_the_substring_path_skips_a_substring_the_table_reads_as_another_word():
    """Gate 4: nasab is not sab, which the table reads as usab (ysn9 § 2.1)."""
    rows = {("apil", "PART", "usab", 1)}
    assert apply_wolff_roots(rows, ["moapil"], wolff(APIL)) == rows


@pytest.mark.parametrize(("n_form", "rooted"), [(5, False), (6, False), (4, True), (0, True)])
def test_the_substring_path_roots_no_contraction(n_form, rooted):
    """Gate 5: gihapoy is gihapon + y. A word in y is a contraction when the same word with
    n for the y is at least as common."""
    lex = wolff(wolff_entry("balay", ("v", "A; a", "build a house")))
    counts = {"mobalay": 5, "mobalan": n_form}
    out = apply_wolff_roots(set(), ["mobalay"], lex, counts=counts)
    assert (out == {("mobalay", "VERB", "balay", 1)}) is rooted


def test_a_syncopated_word_has_no_substring_and_no_row():
    """sugdan / gisugdan: the root sugud is not written whole inside the word."""
    lex = wolff(wolff_entry("sugud", ("v", "A; b", "begin")))
    assert apply_wolff_roots(set(), ["masugdan", "nasugdan"], lex) == set()


def test_corpus_capitalised_reads_the_surface_tables_third_column(tmp_path):
    path = tmp_path / "surface.tsv.gz"
    with gzip.open(path, "wt", encoding="utf-8") as fh:
        fh.write("#source=s\nsa\t10\t0\nkorea\t6\t5\n")
    assert corpus_capitalised(path) == {"sa": 0, "korea": 5}


def test_a_bare_word_the_table_reads_as_another_word_spells_no_root():
    """The table reads sab as usab, so the corpus's bare sab spells no root and nasab has
    none (tunatale-ysn9)."""
    lex = wolff(wolff_entry("apil", ("v", "A; a", "join")))
    read_as_another = {("apil", "PART", "usab", 1)}
    assert apply_wolff_roots(read_as_another, ["moapil", "apil"], lex) == read_as_another
    # control: with no such row, the corpus spells it
    assert ("moapil", "VERB", "apil", 1) in apply_wolff_roots(set(), ["moapil", "apil"], lex)


def test_the_next_spelling_of_a_root_is_used_when_the_first_reads_as_another_word():
    lex = wolff(wolff_entry("kúyug", ("v", "A; a", "go along")))
    rows = {("kuyog", "NOUN", "lain", 1)}
    assert ("mokuyog", "VERB", "kuyug", 1) in apply_wolff_roots(rows, ["mokuyog", "kuyog", "kuyug"], lex)


def test_a_word_listed_as_its_own_verb_needs_no_corpus_count():
    """imnan (inom) is under the corpus cut of 5 uses, but Wiktionary heads it, so it is no
    typo (tunatale-ysn9). VERB only: an adjective headword outside the corpus stays itself."""
    rows = {("mobilar", "VERB", "mobilar", 1), ("bilar", "NOUN", "bilar", 1)}
    assert ("mobilar", "VERB", "bilar", 1) in apply_wolff_roots(rows, [], wolff(BILAR))
    adjective = {("mobilar", "ADJ", "mobilar", 1), ("bilar", "NOUN", "bilar", 1)}
    assert apply_wolff_roots(adjective, [], wolff(BILAR)) == adjective
    assert apply_wolff_roots(rows, [], wolff(BILAR), keep={"mobilar"}) == rows


def test_the_build_reads_whole_words_never_lemma_counts():
    """cebuano_frequency.tsv.gz counts tokens by the lemma THIS table gives them, so reading it
    made the build its own input: 4,248 rooted words fell to 87 on one rebuild (tunatale-ysn9)."""
    assert CORPUS_WORDS.name == "cebuano_surface_frequency.tsv.gz"


def test_a_reading_listed_under_both_flags_is_written_default_first(tmp_path):
    """mobilar is generated from bilar (not its default: Wiktionary heads it) and rule 6b makes the
    same reading the default. The sort left that tie to set order, so two builds of one input
    wrote different files (tunatale-ysn9)."""
    out = tmp_path / "out.tsv.gz"
    frequency = tmp_path / "freq.tsv.gz"
    with gzip.open(frequency, "wt", encoding="utf-8") as fh:
        fh.write("mobilar\t5\n")
    source = write_fixture(tmp_path, [entry("bilar", "verb"), entry("mobilar", "verb")])
    build_from_path(source, out, frequency=frequency, wolff=wolff(BILAR))
    with gzip.open(out, "rt", encoding="utf-8") as fh:
        lines = fh.read().splitlines()
    assert [line for line in lines if line.startswith("mobilar\tVERB\tbilar")] == [
        "mobilar\tVERB\tbilar\t1",
        "mobilar\tVERB\tbilar\t0",
    ]


# ── rule 8: contractions (Wolff, Beginning Cebuano 3 F; tunatale-u8nz.36) ──────
#
# The written ones: ug/og -> g, nga/ang/ni -> ng, and the y particle -> y, onto
# the word before (sa/si -> s is spoken, not written: 3 F 2). After n the n drops (daghan ug -> daghag, man y -> may); a
# postpositive drops its final consonant (gyud ug -> gyug, sab y -> say). The
# contracted surface reads as its host, the marker dropped, as rule 4's linker
# and the hand rows unsay/kinsay already do.

_HOSTS = {
    ("kini", "PRON", "kini", 1),
    ("balay", "NOUN", "balay", 1),
    ("daghan", "ADJ", "daghan", 1),
    ("gyud", "ADV", "gyud", 1),
    ("sab", "ADV", "usab", 1),  # rule 7 has already sent sab to its main spelling
    ("lang", "PART", "lang", 1),
    ("ko", "PRON", "ko", 1),
    ("kon", "SCONJ", "kon", 1),
    ("man", "PART", "man", 1),
    ("may", "PROPN", "may", 1),
    ("ka", "PRON", "ka", 1),
    ("kay", "SCONJ", "kay", 1),
    ("pa", "ADV", "pa", 1),
    ("sa", "ADP", "sa", 1),
    ("lakaw", "VERB", "lakaw", 1),
}


def _default(rows, surface):
    return next(((u, lem) for s, u, lem, d in rows if s == surface and d == 1), None)


@pytest.mark.parametrize(
    ("surface", "reading"),
    [
        ("kinig", ("PRON", "kini")),  # kiní ug
        ("kog", ("PRON", "ko")),  # ko og
        ("balayng", ("NOUN", "balay")),  # baláy ni: -ng after y, which rule 4 leaves out
        ("daghag", ("ADJ", "daghan")),  # dághan ug: the n drops
        ("gyug", ("ADV", "gyud")),  # gyud ug: a postpositive drops its final consonant
        ("say", ("ADV", "usab")),  # sab y, read as the host's own default
        ("lay", ("PART", "lang")),  # lang y
    ],
)
def test_a_contracted_marker_reads_as_its_host(surface, reading):
    assert _default(apply_contractions(_HOSTS), surface) == reading


def test_a_word_already_in_the_table_keeps_its_reading_and_gains_the_contraction():
    """may is 'there is' in May bir, and man + y in Unsa may átò?: the context decides."""
    rows = apply_contractions(_HOSTS)
    assert ("may", "PROPN", "may", 1) in rows
    assert ("may", "PART", "man", 0) in rows


def test_the_plain_host_beats_one_that_dropped_its_n():
    """kog is ko + og before it is kon + og."""
    rows = apply_contractions(_HOSTS)
    assert _default(rows, "kog") == ("PRON", "ko")
    assert ("kog", "SCONJ", "kon", 0) in rows


@pytest.mark.parametrize("surface", ["pag", "mag", "nag", "manag", "lakawg", "kining", "daghang"])
def test_what_is_not_a_contraction_gets_no_row(surface):
    """pag is the prefix written apart, not pa + og; a verb is no host (rule 4's choice,
    kept); a vowel-final host's -ng and an n-final host's n+g are rule 4's rows."""
    hosts = _HOSTS | {("ma", "ADV", "ma", 1), ("na", "ADV", "na", 1), ("mana", "NOUN", "mana", 1)}
    assert not any(s == surface for s, *_ in apply_contractions(hosts) - hosts)


def test_a_marker_is_no_host():
    """sa y is no contraction: sag and say come from sad/sab, never from sa."""
    rows = apply_contractions(_HOSTS)
    assert not any(lem == "sa" for s, _, lem, _ in rows - _HOSTS)
    assert _default(rows, "sag") == ("ADV", "usab")


def test_a_reading_already_present_is_not_added_twice():
    rows = _HOSTS | {("kog", "PRON", "ko", 1)}
    assert {r for r in apply_contractions(rows) if r[0] == "kog"} == {
        ("kog", "PRON", "ko", 1),
        ("kog", "SCONJ", "kon", 0),
    }


def test_sa_joins_only_a_function_word():
    """An -s rule for every host read bukas 'tomorrow' as bukan + sa; since tunatale-07zk only a
    function word takes it (kini + sa -> kinis, Wolff 3 F 2)."""
    hosts = _HOSTS | {("bukan", "NOUN", "bukan", 1)}
    made = {(s, u) for s, u, *_ in apply_contractions(hosts) - hosts if s.endswith("s")}
    assert ("bukas", "NOUN") not in made
    assert made and all(u in {"PRON", "PART", "ADV", "SCONJ", "CCONJ", "ADP", "DET"} for _, u in made)


def test_a_word_wolff_lists_is_no_contraction():
    """subay 'along' is a word, not suba + y."""
    hosts = _HOSTS | {("suba", "NOUN", "suba", 1)}
    assert _default(apply_contractions(hosts), "subay") == ("NOUN", "suba")
    assert _default(apply_contractions(hosts, words=frozenset({"subay"})), "subay") is None


def test_a_contraction_never_outnumbers_its_host():
    """inig 646 against inin 202 in the news: inig is a word of its own."""
    hosts = _HOSTS | {("inin", "NOUN", "inin", 1)}
    assert _default(apply_contractions(hosts, frequency={"inig": 646, "inin": 202}), "inig") is None
    assert _default(apply_contractions(hosts, frequency={"inig": 20, "inin": 202}), "inig") == ("NOUN", "inin")


def test_a_hand_listed_surface_gets_no_contraction_reading():
    """A hand row (rule 6) is the owner's word on that surface: rule 8 adds nothing to it."""
    hosts = _HOSTS | {("akoy", "NOUN", "akoy", 1), ("ako", "PRON", "ako", 1)}
    assert ("akoy", "PRON", "ako", 0) in apply_contractions(hosts)
    assert {r for r in apply_contractions(hosts, keep={"akoy"}) if r[0] == "akoy"} == {("akoy", "NOUN", "akoy", 1)}


def test_the_gates_guard_only_words_the_table_lacks():
    """may is Wolff's word and the table's, and still gains man + y; lay is Wolff's
    word too, but lang + y is 3 F's own example; say outnumbers sab, never usab."""
    rows = apply_contractions(_HOSTS, words=frozenset({"may", "lay"}), frequency={"say": 824, "usab": 45564})
    assert ("may", "PART", "man", 0) in rows
    assert _default(rows, "lay") == ("PART", "lang")
    assert _default(rows, "say") == ("ADV", "usab")


def test_a_content_word_host_adds_no_reading_to_a_word_the_table_has():
    """barangay is a word; barangan + y would only be noise under its tag."""
    hosts = _HOSTS | {("barangan", "NOUN", "barangan", 1), ("barangay", "NOUN", "barangay", 1)}
    assert {r for r in apply_contractions(hosts) if r[0] == "barangay"} == {("barangay", "NOUN", "barangay", 1)}


def test_no_reading_is_added_under_a_tag_the_word_already_reads():
    """kay is SCONJ already; ka + y would join under PRON, a tag it lacks; under SCONJ it would not."""
    hosts = _HOSTS | {("kon", "SCONJ", "kon", 1)}
    rows = apply_contractions(hosts | {("koy", "SCONJ", "koy", 1)})
    assert ("koy", "PRON", "ko", 0) in rows
    assert ("koy", "SCONJ", "kon", 0) not in rows


# ── the marker in a joined word (tunatale-u8nz.37) ─────────────────────────────
#
# Design: .beads-tasks/briefs/design-u8nz37-contraction-markers-2026-12.md § 4.1.
# The host reading is unchanged; the reading gains the marker it dropped. -ng is
# nga, -g is og, -y is y (D2: the table cannot tell nga from ang or ni, nor og
# from ug 'and'). One shape function serves rule 8 and the marker pass.


@pytest.mark.parametrize(
    ("host", "shapes"),
    [
        # a vowel: -g, -ng (rule 4's linker) and -y
        ("ko", {("kog", "og", 0, False), ("kong", "nga", 0, True), ("koy", "y", 0, False)}),
        # w or y: all three are rule 8's
        ("balay", {("balayg", "og", 0, False), ("balayng", "nga", 0, False), ("balayy", "y", 0, False)}),
        # n: the n drops before g and y; n + g is rule 4's linker (daghang)
        ("daghan", {("daghag", "og", 1, False), ("daghay", "y", 1, False), ("daghang", "nga", 1, True)}),
        # a postpositive drops its final consonant (ng is one consonant)
        ("sab", {("sag", "og", 2, False), ("sang", "nga", 2, False), ("say", "y", 2, False)}),
        ("lang", {("lag", "og", 2, False), ("lang", "nga", 2, False), ("lay", "y", 2, False)}),
        ("tuod", {("tuog", "og", 2, False), ("tuong", "nga", 2, False), ("tuoy", "y", 2, False)}),
        # any other final consonant takes none
        ("lakat", set()),
    ],
)
def test_a_hosts_contracted_shapes_name_their_marker(host, shapes):
    assert set(contracted_shapes(host)) == shapes


def test_rule_8_reads_the_shared_shapes_without_rule_4s():
    from scripts.build_cebuano_lemma_table import _contractions

    for host in ("ko", "balay", "daghan", "sab", "lang", "lakat"):
        assert set(_contractions(host)) == {(s, r) for s, _, r, linker in contracted_shapes(host) if not linker}


def _marked(rows, forced=None):
    return contraction_markers(rows, forced or {})


def test_a_contraction_reading_carries_its_marker_whichever_rule_made_it():
    """kog came from rule 8, akong from rule 4, kadtong from Wiktionary: the shape marks all three."""
    rows = {
        ("ko", "PRON", "ko", 1),
        ("ako", "PRON", "ako", 1),
        ("kadto", "PRON", "kadto", 1),
        ("daghan", "ADJ", "daghan", 1),
        ("kog", "PRON", "ko", 1),
        ("akong", "PRON", "ako", 1),
        ("kadtong", "PRON", "kadto", 1),
        ("daghang", "ADJ", "daghan", 1),
        ("daghag", "ADJ", "daghan", 1),
    }
    assert _marked(rows) == {
        ("kog", "PRON", "ko"): "og",
        ("akong", "PRON", "ako"): "nga",
        ("kadtong", "PRON", "kadto"): "nga",
        ("daghang", "ADJ", "daghan"): "nga",
        ("daghag", "ADJ", "daghan"): "og",
    }


def test_a_reading_of_its_own_and_a_lookalike_carry_no_marker():
    """may the month is itself; tulog is no host ('tulo' + g reads tulo, not tulog)."""
    rows = {
        ("man", "PART", "man", 1),
        ("may", "PROPN", "may", 1),
        ("may", "PART", "man", 0),
        ("tulo", "NUM", "tulo", 1),
        ("tulog", "VERB", "tulog", 1),
    }
    assert _marked(rows) == {("may", "PART", "man"): "y"}


def test_a_marker_word_is_no_host():
    """sang's ADP sa reading: sa + nga is no contraction (sa is a marker)."""
    rows = {("sa", "ADP", "sa", 1), ("sang", "ADP", "sa", 1), ("sab", "ADV", "usab", 1), ("sang", "ADV", "usab", 0)}
    assert _marked(rows) == {("sang", "ADV", "usab"): "nga"}


def test_a_shape_is_read_against_the_hosts_default_lemma():
    """say is sab + y, and sab's default lemma is usab (rule 7)."""
    rows = {("sab", "ADV", "usab", 1), ("say", "ADV", "usab", 1)}
    assert _marked(rows) == {("say", "ADV", "usab"): "y"}


def test_a_hand_row_forces_its_marker_or_none():
    """ning is kini + nga though ni's default is ni; maay is maayo with no marker (Wolff 3 F 4)."""
    rows = {
        ("ni", "DET", "ni", 1),
        ("ning", "PRON", "kini", 1),
        ("maayo", "ADJ", "maayo", 1),
        ("maa", "NOUN", "maa", 1),
    }
    rows |= {("maay", "ADJ", "maayo", 1), ("maay", "NOUN", "maa", 0)}
    forced = {("ning", "PRON", "kini"): "nga", ("maay", "ADJ", "maayo"): ""}
    assert _marked(rows, forced) == {("ning", "PRON", "kini"): "nga", ("maay", "NOUN", "maa"): "y"}


def test_the_built_table_writes_the_marker_as_a_fifth_column(tmp_path):
    """Only a marked row has five fields; every other row keeps four."""
    out = tmp_path / "out.tsv.gz"
    build_from_path(write_fixture(tmp_path, [entry("ako", "pron"), entry("kaon", "verb")]), out)
    with gzip.open(out, "rt", encoding="utf-8") as fh:
        lines = fh.read().splitlines()[1:]
    assert "akong\tPRON\tako\t1\tnga" in lines
    assert "kaon\tVERB\tkaon\t1" in lines


def test_the_builder_reads_the_hand_rows_marker_column(tmp_path):
    cc = tmp_path / "cc.tsv"
    cc.write_text(
        "surface\tupos\tlemma\tnote\tonly\tmarker\n"
        "ning\tPRON\tkini\tkini + the linker\t\tnga\n"
        "kini\tPRON\tkini\tthis\n",
        encoding="utf-8",
    )
    out = tmp_path / "out.tsv.gz"
    build_from_path(write_fixture(tmp_path, [entry("kini", "pron")]), out, closed_class=cc)
    with gzip.open(out, "rt", encoding="utf-8") as fh:
        lines = fh.read().splitlines()[1:]
    assert "ning\tPRON\tkini\t1\tnga" in lines


@pytest.mark.parametrize("value", ["ung", "+"])
def test_load_refuses_an_unknown_marker(tmp_path, value):
    cc = tmp_path / "cc.tsv"
    cc.write_text(f"surface\tupos\tlemma\tnote\tonly\tmarker\nning\tPRON\tkini\tx\t\t{value}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="marker"):
        load_closed_class_markers(cc)


def test_load_reads_the_marker_column(tmp_path):
    cc = tmp_path / "cc.tsv"
    cc.write_text(
        "surface\tupos\tlemma\tnote\tonly\tmarker\nning\tPRON\tkini\tx\t\tnga\nmaay\tADJ\tmaayo\tx\t\t-\nang\tDET\tang\ty\n",
        encoding="utf-8",
    )
    assert load_closed_class_markers(cc) == {("ning", "PRON", "kini"): "nga", ("maay", "ADJ", "maayo"): ""}


def test_committed_rows_reads_a_five_column_table(tmp_path):
    from scripts.build_cebuano_lemma_table import committed_rows

    out = tmp_path / "out.tsv.gz"
    build_from_path(write_fixture(tmp_path, [entry("ako", "pron")]), out)
    assert ("akong", "PRON", "ako", 1) in committed_rows(out)


def test_the_builder_ranks_the_marked_defaults_by_corpus_use(tmp_path):
    """iiwm.16: the marked defaults the corpus uses most, for review. 'marked by their shape alone' was empty
    for rule 4's wrong hosts (pang = pan + nga, 5,085 uses), so only a ranking by use could show them."""
    frequency = tmp_path / "freq.tsv.gz"
    with gzip.open(frequency, "wt", encoding="utf-8") as fh:
        fh.write("#total_tokens=20\nakoy\t3\nakong\t9\nako\t8\n")
    stats = build_from_path(
        write_fixture(tmp_path, [entry("ako", "pron")]), tmp_path / "out.tsv.gz", frequency=frequency
    )
    assert stats["commonest_marked"][:2] == [("akong", "PRON", "ako", "nga", 9), ("akoy", "PRON", "ako", "y", 3)]
    assert all(row[0] != "ako" for row in stats["commonest_marked"])


def test_without_a_corpus_the_builder_ranks_nothing(tmp_path):
    stats = build_from_path(write_fixture(tmp_path, [entry("ako", "pron")]), tmp_path / "out.tsv.gz")
    assert stats["commonest_marked"] == []


# ── -s joins (tunatale-07zk): sa -> s after a function-word host (Wolff 3 F 2) ─────────────────────────


@pytest.mark.parametrize(
    ("host", "shapes"),
    [
        ("siya", [("siyas", "sa", 0, False)]),  # a vowel: siyás (3 F 2: Dídtos baláy)
        ("daghan", [("daghas", "sa", 1, False)]),  # n drops: kadaghánas
        ("lang", [("las", "sa", 2, False)]),  # a postpositive drops its final consonant
        ("lakat", []),
    ],
)
def test_a_hosts_s_shape(host, shapes):
    from scripts.build_cebuano_lemma_table import s_shapes

    assert s_shapes(host) == shapes


def test_only_a_function_word_takes_the_s_join():
    """Rule 8 left -s out because as a rule it read Spanish plurals as joins: a noun host takes none."""
    from scripts.build_cebuano_lemma_table import apply_contractions

    rows = apply_contractions({("siya", "PRON", "siya", 1), ("kwarto", "NOUN", "kwarto", 1)})
    assert ("siyas", "PRON", "siya", 1) in rows
    assert not any(s == "kwartos" for s, *_ in rows)


def test_an_existing_word_gains_no_s_reading():
    """alas 'o'clock' is no ala + sa: the -s join only makes a word the table lacks."""
    from scripts.build_cebuano_lemma_table import apply_contractions

    rows = {("ala", "ADV", "ala", 1), ("alas", "ADV", "alas", 1)}
    assert {r for r in apply_contractions(rows) if r[0] == "alas"} == {("alas", "ADV", "alas", 1)}


def test_the_marker_pass_marks_an_s_join_only_after_a_function_word():
    from scripts.build_cebuano_lemma_table import contraction_markers

    rows = {
        ("siya", "PRON", "siya", 1),
        ("siyas", "PRON", "siya", 1),
        ("kwarto", "NOUN", "kwarto", 1),
        ("kwartos", "NOUN", "kwarto", 1),  # a Spanish plural, not kwarto + sa
    }
    markers = contraction_markers(rows)
    assert markers.get(("siyas", "PRON", "siya")) == "sa"
    assert ("kwartos", "NOUN", "kwarto") not in markers


# ── the record of what the committed table was built from (tunatale-yokp) ──────
# Design and measurements: .beads-tasks/briefs/findings-yokp-lemma-table-input-guard-2026-12.md.
# Each input is digested through the build's own loader, so a change the build does
# not read (a note column, an hb spelling, the surface table's header) moves nothing.

_BASE = [("verb", "eat", "kaon", "reviewed"), ("noun", "house", "balay", "reviewed")]
_CLOSED = [("ang", "DET", "ang", ""), ("nay", "ADV", "na", "only")]
_VARIANTS = [("puwede", "pwede", "spelling")]
_SURFACE = [("sa", 9, 1), ("balay", 4, 0)]
_SURFACE_HEADER = ("#source=x", "#total_tokens=13", "#lemma_defaults_sha256=abc")
_WOLFF_ENTRIES = (
    wolff_entry("kaon", ("v", "A", "eat"), subs=(("pagkaon", (("n", None, "food"),)),)),
    wolff_entry("balay", ("n", None, "house")),
)
_REC_HOSTS = ("ako", "kini")


def _write_inputs(
    folder,
    base=_BASE,
    closed=_CLOSED,
    variants=_VARIANTS,
    surface=_SURFACE,
    header=_SURFACE_HEADER,
    comment="# hand-kept",
    note="a note",
):
    folder.mkdir(parents=True)
    base_path = folder / "base625.tsv"
    base_path.write_text(
        f"{comment}\ncategory\tenglish\tcebuano\tstatus\n" + "".join(f"{c}\t{e}\t{w}\t{s}\n" for c, e, w, s in base),
        encoding="utf-8",
    )
    closed_path = folder / "closed_class.tsv"
    closed_path.write_text(
        f"{comment}\nsurface\tupos\tlemma\tnote\tonly\tmarker\n"
        + "".join(f"{s}\t{u}\t{lem}\t{note}\t{o}\t\n" for s, u, lem, o in closed),
        encoding="utf-8",
    )
    variants_path = folder / "spelling_variants.tsv"
    variants_path.write_text(
        f"{comment}\nvariant\tmain\tkind\tnote\n" + "".join(f"{v}\t{m}\t{k}\t{note}\n" for v, m, k in variants),
        encoding="utf-8",
    )
    surface_path = folder / "cebuano_surface_frequency.tsv.gz"
    with gzip.open(surface_path, "wt", encoding="utf-8") as fh:
        fh.write("".join(f"{h}\n" for h in header) + "".join(f"{w}\t{n}\t{c}\n" for w, n, c in surface))
    return base_path, closed_path, variants_path, surface_path


def _lemma_inputs(folder, entries=_WOLFF_ENTRIES, hosts=_REC_HOSTS, **tables):
    from app.plugins.languages.ceb.affixes import lexicon
    from scripts.build_cebuano_lemma_table import input_digests

    base, closed, variants, surface = _write_inputs(folder, **tables)
    return input_digests(
        base_list=base,
        closed_class=closed,
        spelling_variants=variants,
        corpus=surface,
        wolff=lexicon(entries, hosts=hosts),
    )


def test_the_lemma_build_records_exactly_the_six_measured_inputs():
    from app.plugins.languages.ceb.affixes import lexicon
    from scripts.build_cebuano_lemma_table import input_digests

    assert set(input_digests(wolff=lexicon(_WOLFF_ENTRIES))) == {
        "base625.tsv",
        "closed_class.tsv",
        "spelling_variants.tsv",
        "cebuano_surface_frequency.tsv.gz",
        "wolff_lexicon.json.gz",
        "pronouns.json, spatial.json",
    }


@pytest.mark.parametrize(
    ("change", "moved"),
    [
        ({"closed": _CLOSED[:1]}, "closed_class.tsv"),  # a row removed: the semantic test's gap
        ({"closed": [_CLOSED[0], ("nay", "ADV", "na", "")]}, "closed_class.tsv"),  # `only` dropped
        ({"variants": [*_VARIANTS, ("sab", "usab", "spelling")]}, "spelling_variants.tsv"),
        ({"base": [*_BASE, ("adjective", "good", "maayo", "reviewed")]}, "base625.tsv"),
        ({"surface": [("sa", 10, 1), ("balay", 4, 0)]}, "cebuano_surface_frequency.tsv.gz"),
        ({"surface": [("sa", 9, 2), ("balay", 4, 0)]}, "cebuano_surface_frequency.tsv.gz"),  # capitalised
        ({"surface": [("balay", 4, 0), ("sa", 9, 1)]}, "cebuano_surface_frequency.tsv.gz"),  # word order
        ({"hosts": (*_REC_HOSTS, "siya")}, "pronouns.json, spatial.json"),
    ],
)
def test_a_change_the_build_reads_moves_only_its_inputs_digest(tmp_path, change, moved):
    from scripts.build_cebuano_lemma_table import stale_inputs

    before = _lemma_inputs(tmp_path / "a")
    after = _lemma_inputs(tmp_path / "b", **change)
    assert stale_inputs(before, after) == [moved]


def test_a_form_that_licenses_an_affix_moves_only_the_lexicons_digest(tmp_path):
    from scripts.build_cebuano_lemma_table import stale_inputs

    licensed = (
        wolff_entry("kaon", ("v", "A", "eat"), subs=(("pagkaon", (("n", None, "food"),)), ("ka-an", ()))),
        _WOLFF_ENTRIES[1],
    )
    before = _lemma_inputs(tmp_path / "a")
    after = _lemma_inputs(tmp_path / "b", entries=licensed)
    assert stale_inputs(before, after) == ["wolff_lexicon.json.gz"]


def test_a_lexicon_change_the_decoder_does_not_read_moves_nothing(tmp_path):
    """hb, short hb, phrase and attested are not in the decoder's view (the #495 -> 94738efe shape)."""
    from scripts.build_cebuano_lemma_table import stale_inputs

    changed = json.loads(json.dumps(_WOLFF_ENTRIES))
    for e in changed:
        e["attested"] = True
        for f in e["forms"]:
            f["hb"] = f["hb"] + "x"
            f["short"] = [{"hb": "y"}]
            for s in f["senses"]:
                s["phrase"] = "a phrase"
    before = _lemma_inputs(tmp_path / "a")
    after = _lemma_inputs(tmp_path / "b", entries=changed)
    assert stale_inputs(before, after) == []


def test_what_the_lemma_build_does_not_read_moves_no_digest(tmp_path):
    """Notes, comments, the variants' kind, base625's English and non-mintable rows,
    the surface table's header lines and closed_class's row order."""
    from scripts.build_cebuano_lemma_table import stale_inputs

    before = _lemma_inputs(tmp_path / "a")
    after = _lemma_inputs(
        tmp_path / "b",
        closed=list(reversed(_CLOSED)),
        variants=[("puwede", "pwede", "regional")],
        base=[
            ("verb", "to eat", "kaon", "reviewed"),
            *_BASE[1:],
            ("noun", "two words", "ka balay", "reviewed"),
            ("noun", "rejected", "wala", "rejected"),
        ],
        header=("#source=y", "#total_tokens=99", "#lemma_defaults_sha256=def"),
        comment="# another comment",
        note="another note",
    )
    assert stale_inputs(before, after) == []


def test_a_value_the_digest_cannot_order_is_refused_loudly():
    """A loader that starts returning another type must be digested on purpose, not by its repr."""
    from types import MappingProxyType

    from scripts.build_cebuano_lemma_table import _digest

    assert _digest({"b": frozenset({"y", "x"}), "a": 1}) == _digest({"a": 1, "b": {"x", "y"}})
    with pytest.raises(TypeError, match="mappingproxy"):
        _digest(MappingProxyType({"a": 1}))


def test_the_lemma_tables_record_sits_beside_it(tmp_path):
    from scripts.build_cebuano_lemma_table import INPUTS_PATH, OUTPUT, inputs_path

    assert inputs_path(OUTPUT) == INPUTS_PATH == OUTPUT.with_name("cebuano_lemmas.inputs.json")
    assert inputs_path(tmp_path / "x.tsv.gz") == tmp_path / "x.inputs.json"


def test_the_lemma_stale_message_names_the_inputs_the_rebuild_and_the_cycle():
    from scripts.build_cebuano_lemma_table import stale_message

    msg = stale_message(["closed_class.tsv", "spelling_variants.tsv"])
    assert "closed_class.tsv, spelling_variants.tsv" in msg
    assert "uv run python scripts/build_cebuano_lemma_table.py" in msg
    assert "cebuano_lemmas.inputs.json" in msg
    assert "rebuild the lemma table once more" in msg
    assert "test_build_cebuano_frequency" in msg


def test_build_committed_writes_the_record_beside_its_output(tmp_path):
    from app.plugins.languages.ceb.affixes import lexicon
    from scripts.build_cebuano_lemma_table import (
        ABOUT,
        BASE_LIST,
        CLOSED_CLASS,
        OUTPUT,
        SPELLING_VARIANTS,
        build_committed,
        input_digests,
    )

    before = OUTPUT.read_bytes()
    src = write_fixture(tmp_path, [entry("kaon", "verb"), entry("ako", "pron")])
    out = tmp_path / "x.tsv.gz"
    seen = []

    def build(source, output, *inputs):
        seen.append((source, output, inputs[:4]))
        return build_from_path(source, output)

    lex = lexicon(_WOLFF_ENTRIES, hosts=_REC_HOSTS)
    build_committed(src, out, build=build, wolff=lex)
    assert seen == [(src, out, (BASE_LIST, CLOSED_CLASS, SPELLING_VARIANTS, CORPUS_WORDS))]
    assert out.exists()
    record = json.loads((tmp_path / "x.inputs.json").read_text(encoding="utf-8"))
    assert record == {"about": ABOUT, "inputs": input_digests(wolff=lex)}
    assert OUTPUT.read_bytes() == before


def test_build_from_path_writes_no_record(tmp_path):
    """The unit tests' builds use their own tables: only build_committed records the committed inputs."""
    src = write_fixture(tmp_path, [entry("kaon", "verb")])
    build_from_path(src, tmp_path / "x.tsv.gz")
    assert not (tmp_path / "x.inputs.json").exists()


def test_the_committed_lemma_table_was_built_from_the_committed_inputs():
    from scripts.build_cebuano_lemma_table import INPUTS_PATH, input_digests, stale_inputs, stale_message

    recorded = json.loads(INPUTS_PATH.read_text(encoding="utf-8"))["inputs"]
    moved = stale_inputs(recorded, input_digests())
    assert moved == [], stale_message(moved)


def test_rule_6b_reads_the_same_across_a_process_pool():
    """jobs > 1 decodes the words in worker processes (the CI check's ~120 s, tunatale-1l26.17);
    the rows must be exactly those of one process, gates and spelling order included."""
    lex = wolff(
        APIL,
        wolff_entry("kúyug", ("v", "A; a", "go along")),
        wolff_entry("kítà", ("v", "A; b", "see")),
        wolff_entry("hurut", ("v", "B; a", "be used up")),
    )
    rows = {
        ("kita", "PRON", "kita", 1),
        ("hurot", "DET", "hurot", 1),
        ("hurot", "VERB", "hurot", 0),
        ("kuyug", "VERB", "kuyug", 1),
    }
    surfaces = ["moapil", "apil", "apel", "mokuyog", "kuyog", "nakit-an", "nahurot", "napud", "magda"]
    serial = apply_wolff_roots(rows, surfaces, lex, counts={"moapil": 6})
    assert serial - rows >= {
        ("moapil", "VERB", "apil", 1),
        ("nakit-an", "VERB", "kita", 1),
        ("nahurot", "VERB", "hurot", 1),
    }
    assert apply_wolff_roots(rows, surfaces, lex, counts={"moapil": 6}, jobs=3) == serial


def test_the_committed_build_decodes_over_every_core(tmp_path, monkeypatch):
    """deploy.sh rebuilds the table before each box deploy: on one core that was 9 minutes (2026-12-19)."""
    from scripts import build_cebuano_lemma_table as mod

    asked = []
    real = mod.apply_wolff_roots

    def recording(*args, jobs=1, **kwargs):
        asked.append(jobs)
        return real(*args, jobs=1, **kwargs)

    monkeypatch.setattr(mod, "apply_wolff_roots", recording)
    monkeypatch.setattr(mod, "corpus_words", lambda path: ["mobilar"])
    monkeypatch.setattr(mod, "load_spelling_variants", lambda path: [])  # they name words this fixture lacks
    monkeypatch.setattr(mod.os, "cpu_count", lambda: 7)
    mod.build_committed(write_fixture(tmp_path, [entry("bilar", "verb")]), tmp_path / "x.tsv.gz", wolff=wolff(BILAR))
    assert asked == [7]
