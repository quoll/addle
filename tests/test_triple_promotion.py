"""A triple whose predicate OWL or RDFS already defines builds the axiom.

Both spellings parse — ``(a, b) : p`` and ``p(a, b)`` — and both used to build
an ordinary property assertion: RDFS vocabulary treated as one of the
document's own properties, and both names left as individuals.

The RDF was never wrong. ``<a> rdfs:subPropertyOf <b>`` is the triple either
way, and a real sub-property axiom serialises to exactly that, so recognising
the predicate costs nothing and buys the axiom.
"""

import owlready2
import pytest
from owlready2 import World

import addle
from addle.vocab import TRIPLE_PREDICATES

H = "@prefix : <http://e.org/#>\n"

#: Every predicate in the table, as written.
PREDICATES = [
    "rdfs:subClassOf", "rdfs:subPropertyOf", "rdfs:domain", "rdfs:range", "rdf:type",
    "owl:equivalentClass", "owl:equivalentProperty", "owl:inverseOf",
    "owl:disjointWith", "owl:sameAs", "owl:differentFrom",
]


def load(text):
    return addle.loads(H + text, world=World(), warnings=[])


def entity(onto, local):
    return onto.world["http://e.org/#" + local]


def statements(onto):
    return [l for l in addle.dumps(onto, include_header=False).splitlines()
            if l.strip() and not l.startswith("@")]


def rewrite(text):
    return statements(load(text))


def test_the_table_and_the_test_list_agree():
    """So a predicate cannot be added to one without the other."""
    assert len(PREDICATES) == len(TRIPLE_PREDICATES)


# ── what each one becomes ───────────────────────────────────────────────────

@pytest.mark.parametrize(
    "document,expected",
    [
        ("C ⊑ ⊤\nD ⊑ ⊤\n(C, D) : rdfs:subClassOf\n", "C ⊑ D"),
        ("q ⊑ owl:topObjectProperty\n(p, q) : rdfs:subPropertyOf\n", "p ⊑ q"),
        ("C ⊑ ⊤\n(p, C) : rdfs:domain\n", "∃p.⊤ ⊑ C"),
        ("C ⊑ ⊤\n(p, C) : rdfs:range\n", "⊤ ⊑ ∀p.C"),
        ("C ⊑ ⊤\n(a, C) : rdf:type\n", "a : C"),
        ("C ⊑ ⊤\nD ⊑ ⊤\n(C, D) : owl:equivalentClass\n", "C ≡ D"),
        ("∃p.⊤ ⊑ C\n∃q.⊤ ⊑ C\n(p, q) : owl:inverseOf\n", "p ≡ q⁻"),
        ("C ⊑ ⊤\nD ⊑ ⊤\n(C, D) : owl:disjointWith\n", "C ⊓ D ⊑ ⊥"),
        ("(a, b) : owl:sameAs\n", "a = b"),
        ("(a, b) : owl:differentFrom\n", "a ≠ b"),
    ],
    ids=lambda v: v.splitlines()[-1] if "\n" in v else v,
)
def test_a_triple_becomes_the_statement_dle_has_for_it(document, expected):
    assert expected in rewrite(document), rewrite(document)


@pytest.mark.parametrize("predicate", PREDICATES)
def test_both_spellings_agree(predicate):
    """The colon form and the FOL form mean one thing and must not come apart."""
    assert rewrite("(a, b) : %s\n" % predicate) == rewrite("%s(a, b)\n" % predicate)


@pytest.mark.parametrize("predicate", PREDICATES)
def test_no_triple_is_left_as_an_assertion(predicate):
    assert not any(" : " in line and "(" in line
                   for line in rewrite("(a, b) : %s\n" % predicate)), predicate


# ── what the promotion stops doing ──────────────────────────────────────────

def test_the_vocabulary_is_not_one_of_the_documents_properties():
    onto = load("(a, b) : rdfs:subClassOf\n")
    assert onto.world["http://www.w3.org/2000/01/rdf-schema#subClassOf"] is None


def test_the_names_are_not_individuals_as_well():
    onto = load("(a, b) : rdfs:subClassOf\n")
    assert list(onto.individuals()) == [], "a subsumption is not about individuals"


def test_an_unrecognised_predicate_is_still_an_assertion():
    assert "(a,b) : knows" in rewrite("(a, b) : knows\n")


def test_vocabulary_that_cannot_fit_one_line_is_left_alone():
    """owl:unionOf needs a list; that is a graph, not a statement."""
    assert "(a,b) : owl:unionOf" in rewrite("(a, b) : owl:unionOf\n")


# ── the kind-dependent three ────────────────────────────────────────────────

def test_domain_follows_the_propertys_kind():
    assert "(≥1 p) ⊑ C" in rewrite("⊤ ⊑ ∀p.xsd:string\nC ⊑ ⊤\n(p, C) : rdfs:domain\n")
    assert "∃p.⊤ ⊑ C" in rewrite("∃p.⊤ ⊑ D\nC ⊑ ⊤\n(p, C) : rdfs:domain\n")


def test_range_follows_the_propertys_kind():
    assert "⊤ ⊑ ∀p.xsd:integer" in rewrite(
        "⊤ ⊑ ∀p.xsd:string\n(p, xsd:integer) : rdfs:range\n")


def test_the_kind_reaches_both_ends_of_a_sub_property_triple():
    """Without the two ends being tied, this built an object property beneath a
    data property — an axiom OWL does not have — and said nothing about it."""
    onto = load("⊤ ⊑ ∀q.xsd:string\n(p, q) : rdfs:subPropertyOf\n")
    assert isinstance(entity(onto, "p"), owlready2.DataPropertyClass)
    assert isinstance(entity(onto, "q"), owlready2.DataPropertyClass)


def test_a_triple_tells_the_reader_what_its_subject_is():
    """`(p, C) : rdfs:domain` is how p comes to be a property at all."""
    onto = load("C ⊑ ⊤\n(p, C) : rdfs:domain\n")
    assert isinstance(entity(onto, "p"), owlready2.PropertyClass)


# ── rdf:type has two meanings ───────────────────────────────────────────────

def test_type_against_a_metaclass_declares_rather_than_asserts():
    onto = load("(X, owl:Class) : rdf:type\n")
    assert isinstance(entity(onto, "X"), owlready2.ThingClass)
    assert "X : owl:Class" not in rewrite("(X, owl:Class) : rdf:type\n")


def test_type_against_an_ordinary_class_is_still_a_class_assertion():
    assert "a : C" in rewrite("C ⊑ ⊤\n(a, C) : rdf:type\n")


# ── writing ─────────────────────────────────────────────────────────────────

def test_promotion_is_one_way_and_then_settles():
    """The first generation normalises into the spelling DLe has; the second is
    stable. The document is not returned verbatim, which is the point."""
    once = rewrite("C ⊑ ⊤\nD ⊑ ⊤\n(C, D) : rdfs:subClassOf\n(a, C) : rdf:type\n")
    assert "C ⊑ D" in once and "a : C" in once
    assert not any("rdfs:subClassOf" in line for line in once), once
    assert statements(addle.loads("\n".join(once) + "\n", world=World(),
                                  warnings=[])) == once
