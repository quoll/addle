"""The ``@prefix`` lines a document declared are kept with the ontology.

Owlready2 records no prefix map, and OWL has no slot for one — OWLAPI hangs
prefixes off the *format* object, because a prefix map is a serialisation
concern rather than part of the model. So the author's choice of name was gone
the moment parsing ended, and the writer coined a new one from the namespace.

That loses more than tidiness. A predicate definition is stored as text and
keeps the name the document used, so a document whose prefixes were re-coined
could no longer be read back at all.

They are kept as repeated annotations on the ontology, each holding exactly
what follows ``@prefix`` in the document — so the convention is "it is the
line" rather than a format of its own.
"""

from owlready2 import World

import addle
from addle.vocab import PREFIX_IRI


def load(text):
    return addle.loads(text, world=World(filename=":memory:"), warnings=[])


def statements(onto):
    return [l for l in addle.dumps(onto, include_header=False).splitlines() if l.strip()]


def prefix_lines(onto):
    return [l for l in statements(onto) if l.startswith("@prefix")]


def stored(onto):
    world = onto.world
    subject = world._abbreviate(onto.base_iri.rstrip("#/"))
    return [world._to_python(v, d) for _, _, v, d in world._get_data_triples_spod_spod(
        subject, world._abbreviate(PREFIX_IRI), None, None)]


DOC = ("@ontology <http://e.org/f>\n"
       "@prefix ex: <http://e.org/vocab/>\n"
       "@prefix : <http://e.org/#>\n"
       "A ⊑ ⊤\n")


def test_a_declaration_is_kept_verbatim():
    assert "ex: <http://e.org/vocab/>" in stored(load(DOC))


def test_the_implicit_prefixes_are_not_kept():
    """They are built into both implementations and never written, so recording
    them would be noise in every document."""
    onto = load("@prefix owl: <http://www.w3.org/2002/07/owl#>\n"
                "@prefix : <http://e.org/#>\nA ⊑ ⊤\n")
    assert not [v for v in stored(onto) if v.startswith("owl:")], stored(onto)


def test_the_name_the_author_chose_is_written_back():
    assert "@prefix ex: <http://e.org/vocab/>" in prefix_lines(load(DOC))


def test_no_dle_machinery_reaches_the_document():
    """The stored form is mechanism, and a document shows none of it.

    It is held on the ontology, which the writer does not walk as an entity, so
    nothing has to exclude it — the `known` set lists it for completeness
    rather than to prevent a leak. This asserts the outcome, which is what
    matters, and would catch a future change that started walking the ontology.
    """
    assert not [l for l in statements(load(DOC)) if "dle:" in l], statements(load(DOC))


# ── what it was losing ──────────────────────────────────────────────────────

def test_a_document_using_a_prefix_only_in_a_definition_reads_back():
    """A ``≝`` body is stored as text and keeps the name the document used, so
    nothing in the model carries that namespace and no prefix was declared for
    it. The output then used a prefix it had not declared."""
    text = addle.dumps(load(
        "@prefix ex: <http://e.org/vocab/>\n"
        "@prefix : <http://e.org/#>\n"
        "ex:big(x) ≝ x > 10\n"
        "⊤ ⊑ ∀size.xsd:integer\n"
        "Large ≡ ∃size.ex:big\n"), include_header=False)
    assert "@prefix ex: <http://e.org/vocab/>" in text, text
    addle.loads(text, world=World(filename=":memory:"), warnings=[])  # must not raise


def test_a_declared_prefix_outlives_its_last_use():
    """Someone deletes the last name using a prefix, round-trips, then adds one
    back — and must not meet an error about a line they never removed."""
    onto = load("@prefix spare: <http://spare.org/>\n@prefix : <http://e.org/#>\nA ⊑ ⊤\n")
    assert "@prefix spare: <http://spare.org/>" in prefix_lines(onto)


def test_a_declaration_survives_a_second_generation():
    once = addle.dumps(load(DOC), include_header=False)
    twice = addle.dumps(load(once), include_header=False)
    assert "@prefix ex: <http://e.org/vocab/>" in twice
    assert once == twice, "and it settles"
