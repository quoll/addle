"""A pun is two resources that share an IRI, so addle gives them two.

Owlready2 maps one IRI to one entity, so a name used as both a class and a
property cannot be held as both. That used to mean dropping the class side with
a warning — and because role classification crosses a pun downward, every name
subsumed by one was then read as a property too.

Nothing about the two resources is a problem except the sharing. The class half
is given its own IRI with ``ₜ`` appended, the property keeps the original, and
the writer puts the original name back on the way out. The document that goes
in is the document that comes out, and both halves are in the model.

The reference implementation writes a pun as the pair ``X ⊑ ⊤`` and
``X ⊑ owl:topObjectProperty``; that is the shape these tests use.
"""

import owlready2
from owlready2 import World

import addle

PREFIX = "@prefix : <http://e.org/>\n"

PUNNED = (
    "Reference ⊑ ⊤\n"
    "Reference ⊑ owl:topObjectProperty\n"
    "Dependency ⊑ Reference\n"
    "Component ⊑ ∃Reference.Component\n"
)


def load(body):
    warnings = []
    onto = addle.loads(PREFIX + body, world=World(filename=":memory:"),
                       warnings=warnings)
    return onto, [str(w) for w in warnings]


def iri(local):
    return "http://e.org/" + local


def statements(onto):
    return [l for l in addle.dumps(onto, include_header=False).splitlines()
            if l.strip() and not l.startswith("@prefix")]


# ── both halves exist ───────────────────────────────────────────────────────

def test_both_halves_of_the_pun_are_built():
    onto, _ = load(PUNNED)
    assert isinstance(onto.world[iri("Reference")], owlready2.ObjectPropertyClass)
    assert isinstance(onto.world[iri("Referenceₜ")], owlready2.ThingClass)


def test_the_property_keeps_the_original_iri():
    """Whenever a pun involves a property the property is the focus, so the
    names that reach the Owlready2 API unaltered are the ones most used there."""
    onto, _ = load(PUNNED)
    assert onto.world[iri("Reference")].iri == iri("Reference")


def test_nothing_is_dropped_and_nothing_is_warned_about():
    onto, warnings = load(PUNNED)
    assert warnings == []


def test_a_name_beneath_the_pun_is_no_longer_retyped():
    """The cost the old warning described. `Dependency ⊑ Reference` is a
    sub-property axiom, and it no longer drags the class side away with it."""
    onto, _ = load(PUNNED)
    assert isinstance(onto.world[iri("Dependency")], owlready2.ObjectPropertyClass)
    assert isinstance(onto.world[iri("Component")], owlready2.ThingClass)


def test_a_punned_name_in_a_class_position_is_the_class_half():
    """A filler is a class position, so the name there means the class.

    Without this the filler resolved to the property half and the restriction
    was built over a property where a class belongs.
    """
    onto, _ = load(PUNNED + "Holder ⊑ ∃other.Reference\nother ⊑ owl:topObjectProperty\n")
    holder = onto.world[iri("Holder")]
    filler = [p.value for p in holder.is_a if hasattr(p, "value")]
    assert filler and filler[0].iri == iri("Referenceₜ"), holder.is_a


def test_a_plain_property_hierarchy_is_not_mistaken_for_a_pun():
    """A name is only split when it is used both ways.

    `p ⊑ q` between two bare names reads as a sub-property axiom, and the
    call site already declines to note a class for a name it knows is a
    property, so a property hierarchy never acquires a class half.
    """
    onto, _ = load("∃p.⊤ ⊑ C\nC ⊑ ⊤\np ⊑ q\nq ⊑ owl:topObjectProperty\n")
    assert onto.world[iri("pₜ")] is None
    assert onto.world[iri("qₜ")] is None


def test_an_ordinary_document_is_not_split():
    """The boundary: splitting every name would be worth nothing."""
    onto, _ = load("A ⊑ B\nC ⊑ ∃r.A\nr ⊑ owl:topObjectProperty\n")
    assert onto.world[iri("Aₜ")] is None
    assert onto.world[iri("rₜ")] is None


# ── the document survives ───────────────────────────────────────────────────

def test_the_original_name_is_written_back():
    onto, _ = load(PUNNED)
    out = statements(onto)
    assert not any("ₜ" in line for line in out), out
    assert "Reference ⊑ ⊤" in out, out


def test_the_class_marker_is_kept_even_though_it_looks_redundant():
    """`C ⊑ ⊤` beside other statements about C is normally dropped as saying
    nothing. For the class half of a pun it is the only thing saying the name
    is a class at all, and dropping it loses the pun while leaving text that
    still looks right."""
    onto, _ = load(PUNNED)
    assert "Reference ⊑ ⊤" in statements(onto)


def test_the_pun_survives_a_round_trip():
    onto, _ = load(PUNNED)
    once = statements(onto)
    again = addle.loads(PREFIX + "\n".join(once) + "\n",
                        world=World(filename=":memory:"), warnings=[])
    assert isinstance(again.world[iri("Referenceₜ")], owlready2.ThingClass), once
    assert isinstance(again.world[iri("Reference")], owlready2.ObjectPropertyClass)
    assert statements(again) == once, "and it settles"


# ── annotations stay on the original IRI ────────────────────────────────────

def test_an_annotation_goes_on_the_iri_the_document_wrote():
    """OWL puts an annotation on an IRI, not on an entity, so addle does too.
    Where a property is involved it holds the original IRI, so the ordinary
    Owlready2 accessor keeps working."""
    onto, _ = load(PUNNED + '@label Reference "a punned name"\n')
    assert onto.world[iri("Reference")].label == ["a punned name"]
    assert onto.world[iri("Referenceₜ")].label == []


def test_the_annotation_is_written_once():
    onto, _ = load(PUNNED + '@label Reference "a punned name"\n')
    out = statements(onto)
    assert out.count('@label Reference "a punned name"') == 1, out


def test_the_recovery_annotation_is_not_written_out():
    """The original IRI is recorded on the renamed half so the writer never has
    to guess from the spelling. It is machinery, not content."""
    onto, _ = load(PUNNED)
    assert not any("originalIRI" in line for line in statements(onto))


def test_a_name_that_really_ends_in_the_suffix_is_left_alone():
    """Which is why the original is recorded rather than inferred: truncating
    on sight would rename a name its author chose."""
    onto, _ = load("Thingₜ ⊑ ⊤\n")
    assert "Thingₜ ⊑ ⊤" in statements(onto)
