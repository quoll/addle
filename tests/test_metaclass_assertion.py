"""``X : owl:Class`` and its kin say what X *is*, not what it belongs to.

A datatype is the reason this exists. Nothing in the language could introduce
one, so ``graphlake:iso8601-date-interval`` used as a filler was read as a class
and the property it ranged on became an object property — a failure two lines
away from the cause. ``T : rdfs:Datatype`` declares it, and the five OWL
metaclasses come along for the same price.

These are the compact spellings of ``(X, owl:Class) : rdf:type``, so each one
has to mean what the triple already meant.
"""

import owlready2
import pytest
from owlready2 import World

import addle

GL = "http://graphlake.net/types/"
NS = "http://e.org/#"
H = "@prefix : <%s>\n@prefix graphlake: <%s>\n" % (NS, GL)

#: Metaclass, the name asserted to belong to it, and the kind that declares.
METACLASSES = [
    ("owl:Class", "X", owlready2.ThingClass),
    ("owl:ObjectProperty", "Y", owlready2.ObjectPropertyClass),
    ("owl:DatatypeProperty", "Z", owlready2.DataPropertyClass),
    ("owl:AnnotationProperty", "A", owlready2.AnnotationPropertyClass),
    ("rdfs:Datatype", "T", owlready2.DatatypeClass),
]


def test_a_datatype_is_declared_by_the_assertion_form(parse):
    onto = parse(H + "graphlake:iso8601-date-interval : rdfs:Datatype\n")
    assert isinstance(onto.world[GL + "iso8601-date-interval"],
                      owlready2.DatatypeClass)
    assert not list(onto.individuals()), \
        "it says what the name is, not what it belongs to"


def test_the_declaration_reaches_a_use_above_it(parse):
    """The point of declaring it.

    A filler decides whether its property takes objects or data, and a name
    nothing has declared is a class — so this used to make ``live`` an object
    property and then fail on the sub-property axiom two lines down.
    """
    onto = parse(
        H
        + "graphlake:iso8601-date-interval : rdfs:Datatype\n"
        + "Field ⊑ owl:topDataProperty\n"
        + "live ⊑ Field\n"
        + "⊤ ⊑ ∀live.graphlake:iso8601-date-interval\n"
    )
    assert isinstance(onto.world[NS + "live"], owlready2.DataPropertyClass), \
        "live ranges on a declared datatype, so it is a data property"


def test_the_declaration_may_come_after_the_use(parse):
    """Order must not matter, which is why the pre-pass reads it."""
    onto = parse(
        H
        + "Field ⊑ owl:topDataProperty\n"
        + "live ⊑ Field\n"
        + "⊤ ⊑ ∀live.graphlake:iso8601-date-interval\n"
        + "graphlake:iso8601-date-interval : rdfs:Datatype\n"
    )
    assert isinstance(onto.world[NS + "live"], owlready2.DataPropertyClass)


@pytest.mark.parametrize("metaclass,name,kind", METACLASSES)
def test_every_metaclass_declares_its_own_kind(parse, metaclass, name, kind):
    onto = parse(H + "%s : %s\n" % (name, metaclass))
    entity = onto.world[NS + name]
    assert isinstance(entity, kind), \
        "%s : %s declared a %s" % (name, metaclass, type(entity).__name__)


def test_a_named_individual_declaration_is_not_a_class(parse):
    """``owl:NamedIndividual`` has no kind of its own in Owlready2 — an
    individual is an instance of ``Thing`` — so the test is that it did not
    become a class or a property."""
    onto = parse(H + "i : owl:NamedIndividual\n")
    assert not list(onto.classes())
    assert not list(onto.properties())


def test_an_ordinary_class_is_still_an_assertion(parse):
    onto = parse(H + "C ⊑ ⊤\na : C\n")
    individuals = list(onto.individuals())
    assert [i.name for i in individuals] == ["a"]
    assert "C" in [c.name for c in individuals[0].is_a]


@pytest.mark.parametrize("metaclass,name,kind", METACLASSES)
@pytest.mark.parametrize("spelling", [
    "%s : %s\n", "(%s, %s) : rdf:type\n", "rdf:type(%s, %s)\n",
])
def test_it_agrees_with_the_rdf_type_triple(spelling, metaclass, name, kind):
    """The compact form means what the triple already meant, in both
    spellings of the triple.

    Each spelling gets a world of its own. Parsed into a shared one they all
    passed without the scanner knowing anything: the first parse created the
    entity and the other two found it already there.
    """
    onto = addle.loads(H + spelling % (name, metaclass),
                       world=World(filename=":memory:"), warnings=[])
    assert isinstance(onto.world[NS + name], kind)


@pytest.mark.parametrize("spelling", [
    "(%s, rdfs:Datatype) : rdf:type\n", "rdf:type(%s, rdfs:Datatype)\n",
])
def test_the_triple_spelling_also_reaches_a_use_above_it(parse, spelling):
    """The pre-pass reads the written-out spellings too, or the datatype is
    only known once the filler that needed it has already been read."""
    onto = parse(
        H
        + spelling % "graphlake:iso8601-date-interval"
        + "Field ⊑ owl:topDataProperty\n"
        + "live ⊑ Field\n"
        + "⊤ ⊑ ∀live.graphlake:iso8601-date-interval\n"
    )
    assert isinstance(onto.world[NS + "live"], owlready2.DataPropertyClass)
