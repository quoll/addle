"""`X ⊑ owl:topObjectProperty` states what kind of thing X is.

DL has no way to say it, so DLe says it with the one subsumption always true
of a property — and the reference writes these into every document it produces,
for exactly the names whose kind a reader could not otherwise infer: puns, and
names that break the case convention. Those are the cases where the marker is
the only evidence there is, and addle ignored it (#38), so the name stayed a
class, `owl:topDataProperty` became a class of the document, and a punned
document written by the reference could not be read at all.
"""

import owlready2
import pytest
from owlready2 import World

import addle
from addle._tree import parse_text
from addle.scanner import DATA, OBJECT, scan

H = "@prefix : <http://e.org/#>\n"
TOP_OBJECT = "http://www.w3.org/2002/07/owl#topObjectProperty"
TOP_DATA = "http://www.w3.org/2002/07/owl#topDataProperty"

MARKERS = [("owl:topObjectProperty", OBJECT, owlready2.ObjectPropertyClass),
           ("owl:topDataProperty", DATA, owlready2.DataPropertyClass)]


def kinds(text):
    tree, _, _ = parse_text(text)
    return scan(tree)


@pytest.mark.parametrize("marker,kind,_cls", MARKERS)
def test_the_marker_states_the_kind(marker, kind, _cls):
    assert kinds(H + "q ⊑ %s\n" % marker).properties["q"] == kind


@pytest.mark.parametrize("marker,kind,_cls", MARKERS)
def test_the_role_inclusion_spelling_states_it_too(marker, kind, _cls):
    """`⊑ᵣ` is the spelling a name that is also a class has to use, since `⊑`
    would read as a class subsumption there."""
    assert kinds(H + "q ⊑ᵣ %s\n" % marker).properties["q"] == kind


@pytest.mark.parametrize("marker,kind,cls", MARKERS)
def test_the_kind_reaches_a_name_below_it(parse, marker, kind, cls):
    """The case the marker exists for: nothing else here says what either name
    is, so without it both were classes and the sub-property axiom was lost."""
    onto = parse(H + "q ⊑ %s\np ⊑ q\n" % marker)
    assert isinstance(onto.world["http://e.org/#p"], cls)
    assert isinstance(onto.world["http://e.org/#q"], cls)


@pytest.mark.parametrize("operator", ["⊑", "⊑ᵣ"])
@pytest.mark.parametrize("marker,_kind,_cls", MARKERS)
def test_the_top_property_is_not_a_name_of_this_document(
        parse, marker, _kind, _cls, operator):
    onto = parse(H + "q %s %s\n" % (operator, marker))
    assert onto.world[TOP_OBJECT] is None and onto.world[TOP_DATA] is None, \
        "OWL's own vocabulary is not an entity the document declares"
    assert not list(onto.classes())


@pytest.mark.parametrize("operator", ["⊑", "⊑ᵣ"])
@pytest.mark.parametrize("marker,_kind,base", [
    ("owl:topObjectProperty", OBJECT, owlready2.ObjectProperty),
    ("owl:topDataProperty", DATA, owlready2.DatatypeProperty),
])
def test_the_marker_builds_no_axiom_but_does_declare(
        parse, marker, _kind, base, operator):
    """The reference removes the equivalent axiom after parsing — see
    removeImplicitKindAxioms — leaving the declaration and nothing else.

    Owlready2 gives every property its own kind as a base, so that one is the
    empty answer here; anything beyond it would be an axiom the marker invented.
    """
    onto = parse(H + "q %s %s\n" % (operator, marker))
    entity = onto.world["http://e.org/#q"]
    assert entity is not None, "the statement declares the property"
    assert entity.is_a == [base], \
        "and asserts nothing about it: %r" % (entity.is_a,)


@pytest.mark.parametrize("marker,_kind,_cls", MARKERS)
def test_no_warning_is_raised(marker, _kind, _cls):
    """It used to warn that a subsumption about a property had been dropped."""
    warnings = []
    addle.loads(H + "q ⊑ %s\np ⊑ q\n" % marker,
                world=World(filename=":memory:"), warnings=warnings)
    assert warnings == []


def test_a_stated_kind_outranks_an_inferred_one():
    """`note_property` lets DATA win a collision, which is right for two
    inferred positions and wrong here — the marker is the document saying so."""
    k = kinds(H + "⊤ ⊑ ∀q.xsd:string\nq ⊑ owl:topObjectProperty\n")
    assert k.properties["q"] == OBJECT
    assert "q" in k.stated_kinds


def test_the_order_of_the_marker_does_not_matter():
    assert kinds(H + "p ⊑ q\nq ⊑ owl:topDataProperty\n").properties["q"] == DATA


def test_the_punned_document_the_reference_writes_reads_as_a_pun(parse):
    """`Pun ⊑ owl:topObjectProperty` with `Pun ⊑ ⊤` is how the reference spells
    a class/property pun. Both halves have to survive: addle read the whole of
    it as classes, and dropped `Pun ⊑ ⊤` from what it wrote back."""
    onto = parse(H + "Pun ⊑ owl:topObjectProperty\nPun ⊑ ⊤\nSub ⊑ Pun\n")
    assert isinstance(onto.world["http://e.org/#Pun"], owlready2.ObjectPropertyClass)
    assert onto.world["http://e.org/#Punₜ"] is not None, \
        "the class half, which addle splits onto its own IRI"
    written = addle.dumps(onto, include_header=False)
    assert "Pun ⊑ ⊤" in written, "the class half must be written back: " + written


def test_an_ordinary_subsumption_is_untouched(parse):
    onto = parse(H + "Dog ⊑ Animal\n")
    assert sorted(c.name for c in onto.classes()) == ["Animal", "Dog"]
    assert "Animal" in [c.name for c in onto.world["http://e.org/#Dog"].is_a]


# ── Writing them back ───────────────────────────────────────────────────────
#
# Reading the marker is half of it. A kind read correctly here was lost the
# moment the document was written, because nothing put the marker back: `q ⊑
# owl:topDataProperty` with `p ⊑ q` came out as `p ⊑ q` alone, which reads as
# two classes (#53).


def round_trip(text):
    """``(kinds as read, kinds after a write and re-read, what was written)``."""
    first = addle.loads(text, world=World(filename=":memory:"), warnings=[])
    written = addle.dumps(first, include_header=False)
    second = addle.loads(written, world=World(filename=":memory:"), warnings=[])
    kinds = lambda o: {p.name: type(p).__name__ for p in o.properties()}  # noqa: E731
    return kinds(first), kinds(second), written


def statements(written):
    return [line for line in written.splitlines()
            if line.strip() and not line.startswith(("#", "@prefix"))]


@pytest.mark.parametrize("marker,_kind,_cls", MARKERS)
def test_the_kind_survives_being_written(marker, _kind, _cls):
    before, after, written = round_trip(H + "q ⊑ %s\np ⊑ q\n" % marker)
    assert before == after, written


@pytest.mark.parametrize("marker,_kind,_cls", MARKERS)
def test_the_marker_is_written_on_the_super(marker, _kind, _cls):
    """The kind travels down a sub-property chain, so the statement belongs at
    the top of it — one line, not one per member, which is where the reference
    puts it too."""
    _before, _after, written = round_trip(H + "q ⊑ %s\np ⊑ q\n" % marker)
    assert "q ⊑ %s" % marker in statements(written), written
    assert "p ⊑ %s" % marker not in statements(written), written


@pytest.mark.parametrize("marker,_kind,_cls", MARKERS)
def test_a_declaration_only_property_is_written_at_all(marker, _kind, _cls):
    """It appears in no axiom, so the marker is the whole of its block — and
    without it the name vanished from the document entirely."""
    _before, after, written = round_trip(H + "q ⊑ᵣ %s\n" % marker)
    assert statements(written) == ["q ⊑ %s" % marker], written
    assert after, "the property must still be there after a round trip"


def test_nothing_is_written_where_the_kind_is_evident(parse):
    """A range says what the property is, so the statement would say it twice.
    Every corpus document is this case, and none of them gains a line."""
    _before, _after, written = round_trip(
        H + "⊤ ⊑ ∀age.xsd:integer\n⊤ ⊑ ∀owns.Widget\n")
    assert not [line for line in statements(written) if "owl:top" in line], written


def test_the_punned_document_survives_being_written():
    before, after, written = round_trip(
        H + "Pun ⊑ owl:topObjectProperty\nPun ⊑ ⊤\nSub ⊑ Pun\n")
    assert before == after, written
    assert "Pun ⊑ owl:topObjectProperty" in statements(written), written
    assert "Pun ⊑ ⊤" in statements(written), "the class half too: " + written


@pytest.mark.parametrize("document", [
    "q ⊑ owl:topDataProperty\np ⊑ q\n",
    "q ⊑ᵣ owl:topObjectProperty\n",
    "Pun ⊑ owl:topObjectProperty\nPun ⊑ ⊤\nSub ⊑ Pun\n",
    "⊤ ⊑ ∀age.xsd:integer\n",
])
def test_writing_settles(document):
    """The marker must not accumulate, or be added and dropped in turn."""
    first = addle.loads(H + document, world=World(filename=":memory:"), warnings=[])
    one = addle.dumps(first, include_header=False)
    two = addle.dumps(addle.loads(one, world=World(filename=":memory:"), warnings=[]),
                      include_header=False)
    assert one == two, "%r then %r" % (one, two)
