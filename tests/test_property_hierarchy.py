"""Where a property hierarchy ends, and where the class hierarchy resumes.

A property hierarchy and a class hierarchy are both written ``a ⊑ b``, so an
edge on its own settles nothing. Membership used to spread along every edge
from any property, which in a document whose class hierarchy is written that
way — every SNOMED extract — walked up to the shared root and flooded back
down: 16 classes where the reference sees 48, and ``sct:64572001`` (a disorder)
read as an object property.

A name with no kind of its own belongs to the property hierarchy when
everything beneath it does. Reaching a name the document proved to be a class
means the subtree is mixed, and a mixed node is where the hierarchy ends — the
least common root of the properties. The edge from there to its parent is a
class subsumption, which is what makes that name the pun.

Downward is not in doubt and is treated separately: nothing but a property is
subsumed by a property.
"""

import owlready2
from owlready2 import World

import addle

H = "@prefix : <http://e.org/#>\n"

#: The SNOMED shape: one property branch and one class branch under a shared
#: root, with the properties several levels down.
SHARED_ROOT = (
    "root ⊑ ⊤\n"
    "modelComp ⊑ root\n"
    "linkage ⊑ modelComp\n"
    "attr ⊑ linkage\n"
    "r ⊑ attr\n"
    "∃r.⊤ ⊑ finding\n"
    "finding ⊑ root\n"
    "disease ⊑ finding\n"
    "Sick ≡ disease ⊓ ∃r.finding\n"
)


def load(text):
    return addle.loads(H + text, world=World(filename=":memory:"), warnings=[])


def kind(onto, local):
    entity = onto.world["http://e.org/#" + local]
    if entity is None:
        return None
    if isinstance(entity, owlready2.PropertyClass):
        return "property"
    if isinstance(entity, owlready2.ThingClass):
        return "class"
    return type(entity).__name__


def test_the_class_branch_is_not_flooded():
    """The defect: property-ness reached the shared root and came back down."""
    onto = load(SHARED_ROOT)
    assert kind(onto, "disease") == "class"
    assert kind(onto, "finding") == "class"
    assert kind(onto, "root") == "class"


def test_the_property_branch_is_still_a_property_branch():
    """And the fix must not cost the names that really are properties."""
    onto = load(SHARED_ROOT)
    for local in ("r", "attr", "linkage", "modelComp"):
        assert kind(onto, local) == "property", local


def test_the_boundary_name_is_the_pun():
    """`modelComp` is the highest name whose subtree is all properties. Its
    parent is the shared root, a class, so that edge is a class subsumption and
    the name is both."""
    onto = load(SHARED_ROOT)
    assert onto.world["http://e.org/#modelCompₜ"] is not None
    assert kind(onto, "modelComp") == "property"


def test_a_name_under_a_property_is_a_property():
    """Forced rather than inferred: nothing else can be subsumed by one."""
    onto = load("⊤ ⊑ ∀attribute.xsd:string\ntagId ⊑ attribute\n")
    assert kind(onto, "tagId") == "property"


def test_a_mixed_subtree_stops_the_walk():
    """One class branch below is enough; it need not be the majority."""
    onto = load("top ⊑ ⊤\nmid ⊑ top\n∃p.⊤ ⊑ C\np ⊑ mid\nC ⊑ ⊤\nq ⊑ mid\nD ≡ q ⊓ C\n")
    assert kind(onto, "mid") == "class", "q is proved a class, so mid is mixed"


def test_an_all_class_hierarchy_is_untouched():
    """The boundary. A document with no properties at all gains none."""
    onto = load("A ⊑ B\nB ⊑ C\nC ⊑ ⊤\n")
    for local in ("A", "B", "C"):
        assert kind(onto, local) == "class", local


# ── positions that look like class evidence and are not ─────────────────────

def test_disjointness_does_not_prove_a_class():
    """`A ⊓ B ⊑ ⊥` is how properties are made disjoint too — the reference
    reads exactly this shape as DisjointObjectProperties.

    The disjoint pair here has no property evidence of its own, which is the
    shape that matters and the one `foundation.dle` has: counting the position
    as proof made them class-only, and one class-only name under a property
    root stops the walk there. A pair that is independently known to be
    properties cannot show the fault, because a name with property evidence
    never counts as the boundary.
    """
    onto = load("∃p.⊤ ⊑ C\nC ⊑ ⊤\nref ⊑ ⊤\n"
                "p ⊑ ref\nx ⊑ ref\ny ⊑ ref\nx ⊓ y ⊑ ⊥\n")
    assert kind(onto, "ref") == "property"


def test_a_bare_subsumption_does_not_prove_a_class():
    """The same reason: `a ⊑ b` is a sub-property axiom just as readily."""
    onto = load("∃p.⊤ ⊑ C\nC ⊑ ⊤\nmid ⊑ ⊤\np ⊑ mid\nq ⊑ mid\n")
    assert kind(onto, "mid") == "property"
