"""Declaring a datatype.

DL has no way to say what kind of thing a name is, so DLe says it the only way
the language allows: ``T ⊑ rdfs:Literal`` puts the name under the top data
range, and ``A ≡ xsd:string`` defines one in terms of another. Neither is an
axiom worth keeping — both are carriers for something the logic cannot state,
and what they carry is the entity's kind.

Reading them as ordinary subsumptions is what crashed: ``rdfs:Literal``
resolves to Python ``str``, so a ``ThingClass`` was built for the name and
``str`` appended to its ``is_a``, which Owlready2 refuses with a TypeError
about object layouts. Nothing in the document was wrong.
"""

import owlready2
import pytest
from owlready2 import World

import addle

H = "@prefix : <http://e.org/f#>\n"


def load(text):
    return addle.loads(H + text, world=World(), warnings=[])


def rewrite(text):
    onto = load(text)
    return addle.dumps(onto, include_header=False).strip()


def entity(onto, local):
    return onto.world["http://e.org/f#" + local]


# ── the entity that gets built ──────────────────────────────────────────────

def test_a_declared_datatype_is_a_datatype_not_a_class():
    onto = load("T ⊑ rdfs:Literal\n")
    assert isinstance(entity(onto, "T"), owlready2.DatatypeClass)


def test_the_declaration_is_a_marker_and_not_an_axiom():
    """It says what T is; there is no subsumption left to record."""
    onto = load("T ⊑ rdfs:Literal\n")
    assert list(entity(onto, "T").equivalent_to) == []
    assert not list(onto.general_class_axioms())


def test_a_property_ranging_on_one_is_a_data_property():
    """The point of declaring it: a filler is what fixes its property's kind."""
    onto = load("T ⊑ rdfs:Literal\n⊤ ⊑ ∀p.T\n")
    prop = entity(onto, "p")
    assert owlready2.DatatypeProperty in prop.is_a
    assert prop.range == [entity(onto, "T")]


def test_a_definition_in_terms_of_another_datatype():
    onto = load("A ≡ xsd:string\n")
    assert isinstance(entity(onto, "A"), owlready2.DatatypeClass)
    assert list(entity(onto, "A").equivalent_to) == [str]


def test_rdfs_literal_is_recognised_through_any_prefix():
    """Resolved, not compared as text: a document may name the namespace itself."""
    onto = addle.loads("@prefix : <http://e.org/f#>\n"
                       "@prefix s: <http://www.w3.org/2000/01/rdf-schema#>\n"
                       "T ⊑ s:Literal\n", world=World(), warnings=[])
    assert isinstance(onto.world["http://e.org/f#T"], owlready2.DatatypeClass)


# ── order independence ──────────────────────────────────────────────────────

CHAIN_ORDERS = [
    "A1 ≡ xsd:string\nA2 ≡ A1\nA3 ≡ A2\n",
    "A3 ≡ A2\nA2 ≡ A1\nA1 ≡ xsd:string\n",
    "A2 ≡ A1\nA3 ≡ A2\nA1 ≡ xsd:string\n",
    "A3 ≡ A2\nA1 ≡ xsd:string\nA2 ≡ A1\n",
]


@pytest.mark.parametrize("document", CHAIN_ORDERS, ids=range(len(CHAIN_ORDERS)))
def test_a_chain_of_definitions_reads_the_same_in_any_order(document):
    """The pre-pass exists to remove an order dependence, so it must not have one.

    A single pass in document order finds three datatypes, two, or one
    depending on how the statements are arranged — and the pass that finds
    fewest goes on to declare a datatype as a class.
    """
    onto = load(document)
    for local in ("A1", "A2", "A3"):
        assert isinstance(entity(onto, local), owlready2.DatatypeClass), local


def test_the_statements_come_back_in_one_canonical_order():
    outputs = {rewrite(document) for document in CHAIN_ORDERS}
    assert len(outputs) == 1, outputs


# ── the boundary ────────────────────────────────────────────────────────────

def test_a_restriction_with_a_data_filler_is_still_a_class():
    """`∃flag.{true}` describes individuals that have a boolean flag.

    A data range is built from data atoms alone. Counting any expression that
    mentions data made every such name a datatype, and `On` here is the shape
    that caught it.
    """
    onto = load("⊤ ⊑ ∀flag.xsd:boolean\nOn ≡ ∃flag.{true}\n")
    assert isinstance(entity(onto, "On"), owlready2.ThingClass)


def test_an_ordinary_class_equivalence_is_untouched():
    onto = load("Both ≡ A ⊓ ¬B\n")
    assert isinstance(entity(onto, "Both"), owlready2.ThingClass)


def test_a_definition_that_cannot_be_stored_warns():
    """Owlready2 has no datatype to hold a facet or an enumeration.

    Reported rather than dropped: the name is still a datatype, but what it
    was defined as is gone, and only the warning says so.
    """
    warnings = []
    addle.loads(H + 'A ≡ xsd:string[matches "[A-Z]{3}"]\n',
                world=World(), warnings=warnings)
    assert any("cannot store" in w for w in warnings), warnings


# ── round trips ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize(
    "document",
    [
        "T ⊑ rdfs:Literal\n",
        "A ≡ xsd:string\n",
        "T ⊑ rdfs:Literal\n⊤ ⊑ ∀p.T\n",
        "A1 ≡ xsd:string\nA2 ≡ A1\n",
    ],
    ids=lambda d: d.replace("\n", " / ").strip(),
)
def test_a_declaration_survives_being_written_back(document):
    """It has to be written or the name comes back as a class.

    The subsumption carries nothing a reader could infer, which is exactly why
    dropping it looks harmless and is not.
    """
    once = rewrite(document)
    for line in document.strip().splitlines():
        assert line in once, once
    assert rewrite(once[len(H):] if once.startswith(H) else once) == once


def test_the_reference_implementations_output_reads_back(tmp_path):
    """The interop case: owltx writes the declaration, so addle must read it.

    Before this, any ontology with a datatype could be written by the
    reference implementation and not read by addle at all.
    """
    document = (H + "T ⊑ rdfs:Literal\n"
                "A ≡ xsd:string\n"
                "⊤ ⊑ ∀p.T\n"
                "C ⊑ ∃q.A\n")
    path = tmp_path / "doc.dle"
    path.write_text(document, encoding="utf-8")
    onto = addle.load(path, world=World(), warnings=[])

    out = tmp_path / "out.dle"
    addle.dump(onto, out, include_header=False)
    again = addle.load(out, world=World(), warnings=[])
    assert isinstance(again.world["http://e.org/f#T"], owlready2.DatatypeClass)
    assert isinstance(again.world["http://e.org/f#A"], owlready2.DatatypeClass)
