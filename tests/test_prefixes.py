"""Every namespace the document uses gets a prefix, so every name stays a name.

Without one, names in that namespace are written as bare ``<http://…>`` IRIs —
and a bare IRI is not a ``name`` in the grammar, so the output cannot be read
back at all.

A name the document declared is kept, because Owlready2 records no prefix map
and addle keeps one on the ontology for exactly this. A name is coined only for
a namespace that arrives without one: built through the Owlready2 API, or
reached through an import. The coined names are a convenience; the IRIs they
stand for are exact.
"""

import types

import pytest
from owlready2 import ObjectProperty, Thing, World

import addle


def _render(src):
    return addle.dumps(addle.loads(src, world=World()), include_header=False)


def _render_built(namespaces):
    """Render an ontology built through the API, where nothing declared a prefix."""
    world = World(filename=":memory:")
    onto = world.get_ontology("http://ex.org/")
    with onto:
        a = types.new_class("A", (Thing,))
        b = types.new_class("B", (Thing,))
    for index, namespace in enumerate(namespaces):
        # In the ontology being written, but in a foreign namespace — which is
        # how an entity arrives without a prefix: built through the API, or
        # reached through an import.
        with onto.get_namespace(namespace):
            rel = types.new_class("rel%d" % index, (ObjectProperty,))
        with onto:
            a.is_a.append(rel.some(b))
    return addle.dumps(onto, include_header=False)


def _prefix_lines(text):
    return [l for l in text.splitlines() if l.startswith("@prefix")]


def test_no_name_is_written_as_a_bare_iri():
    text = _render("@prefix : <http://ex.org/>\n@prefix mm: <http://mm.org/>\n"
                   "A ⊑ ∃mm:rel.B\n")
    axioms = [l for l in text.splitlines() if l.strip() and not l.startswith("@")]
    assert not [l for l in axioms if "<http" in l], axioms


@pytest.mark.parametrize(
    "namespace,expected",
    [
        ("http://mm.org/", "mm"),             # nothing but a host
        ("http://ex.org/model/", "model"),    # a path segment names the vocabulary
        ("http://snomed.info/id/", "id"),
        ("http://ex.org/v2#", "v2"),          # a hash fragment
    ],
)
def test_a_readable_prefix_is_coined(namespace, expected):
    """For a namespace that arrived with no declaration to honour."""
    text = _render_built([namespace])
    assert "@prefix %s: <%s>" % (expected, namespace) in _prefix_lines(text), text


def test_the_name_the_document_declared_is_kept():
    """Coining is the fallback, not the rule. A document that says `p:` means
    `p:`, and a predicate definition is stored as text carrying that very name,
    so re-coining it would leave a document that cannot be read back."""
    text = _render("@prefix : <http://ex.org/>\n@prefix p: <http://mm.org/>\n"
                   "A ⊑ ∃p:rel.B\n")
    assert "@prefix p: <http://mm.org/>" in _prefix_lines(text), text


def test_a_declared_prefix_survives_losing_its_last_use():
    """Someone deletes the last name using a prefix, round-trips, then adds one
    back — and must not meet an error about a line they never removed."""
    text = _render("@prefix : <http://ex.org/>\n@prefix spare: <http://spare.org/>\n"
                   "A ⊑ ⊤\n")
    assert "@prefix spare: <http://spare.org/>" in _prefix_lines(text), text


def test_colliding_names_are_counted_apart():
    """Two undeclared namespaces whose last segment is the same word."""
    lines = _prefix_lines(_render_built(["http://one.org/model/", "http://two.org/model/"]))
    assert "@prefix model: <http://one.org/model/>" in lines, lines
    assert "@prefix model2: <http://two.org/model/>" in lines, lines


def test_the_output_can_be_read_back():
    """The point of all of it."""
    src = "@prefix : <http://ex.org/>\n@prefix mm: <http://mm.org/>\nA ⊑ ∃mm:rel.B\n"
    once = _render(src)
    onto = addle.loads(once, world=World())
    assert onto.search_one(iri="http://mm.org/rel") is not None


def test_a_second_pass_is_stable():
    """The coined name is only chosen once; after that it is in the document."""
    src = "@prefix : <http://ex.org/>\n@prefix mm: <http://mm.org/>\nA ⊑ ∃mm:rel.B\n"
    once = _render(src)
    assert once == addle.dumps(addle.loads(once, world=World()), include_header=False)


def test_implicit_prefixes_are_not_recoined():
    text = _render("@prefix : <http://ex.org/>\nA ⊑ ∀d.xsd:integer\n")
    assert not [l for l in _prefix_lines(text) if "XMLSchema" in l]
