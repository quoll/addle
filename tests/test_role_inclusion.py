"""``⊑ᵣ`` — role inclusion, said rather than inferred.

When a super-property is also a class, ``sub ⊑ super`` has two readings and the
reader picks one by evidence gathered elsewhere in the document. The reference
implementation added the operator so the role reading can be asked for.

Owlready2 maps one IRI to one entity, so addle cannot hold that pun at all
(#24) and never has the ambiguity the operator resolves. What it must do is
read the operator — a document written by the reference implementation will
contain it — and mean by it exactly what ``⊑`` means between two properties.
"""

import owlready2
import pytest
from owlready2 import World

import addle

H = "@prefix : <http://e.org/#>\n"


def load(text):
    return addle.loads(H + text, world=World(), warnings=[])


def entity(onto, local):
    return onto.world["http://e.org/#" + local]


def rewrite(text):
    return addle.dumps(load(text), include_header=False).strip()


def test_the_operator_builds_a_sub_property_axiom():
    onto = load("q ⊑ owl:topObjectProperty\np ⊑ᵣ q\n")
    assert entity(onto, "q") in entity(onto, "p").is_a


def test_it_means_the_same_as_the_symbolic_form():
    """Two spellings of one axiom; addle has no ambiguity to resolve between them."""
    assert rewrite("q ⊑ owl:topObjectProperty\np ⊑ᵣ q\n") == \
           rewrite("q ⊑ owl:topObjectProperty\np ⊑ q\n")


def test_the_kind_reaches_the_sub_property():
    """`⊑ᵣ` says the names are properties, not which kind.

    The kind travels the inclusion exactly as it does for `⊑`, so a range that
    proves the super-property takes data makes both ends data properties. The
    alternative — pinning them as object properties on sight — would build an
    object property beneath a data property, which OWL does not have.
    """
    onto = load("⊤ ⊑ ∀q.xsd:string\np ⊑ᵣ q\n")
    assert isinstance(entity(onto, "p"), owlready2.DataPropertyClass)
    assert isinstance(entity(onto, "q"), owlready2.DataPropertyClass)


def test_a_name_with_no_other_evidence_is_still_a_property():
    """The operator is enough on its own: both ends are roles by position."""
    onto = load("p ⊑ᵣ q\n")
    assert isinstance(entity(onto, "p"), owlready2.PropertyClass)
    assert isinstance(entity(onto, "q"), owlready2.PropertyClass)


def test_an_inverse_super_property_is_accepted():
    onto = load("q ⊑ owl:topObjectProperty\np ⊑ᵣ q⁻\n")
    assert any(isinstance(parent, owlready2.Inverse) for parent in entity(onto, "p").is_a)


def test_a_property_below_its_own_inverse_is_symmetry():
    """Whichever operator says it, OWL has a dedicated axiom for it."""
    onto = load("r ⊑ owl:topObjectProperty\nr ⊑ᵣ r⁻\n")
    assert owlready2.SymmetricProperty in entity(onto, "r").is_a


def test_a_property_below_itself_says_nothing():
    """And Owlready2 refuses a class as its own base, so it must not be built."""
    onto = load("r ⊑ owl:topObjectProperty\nr ⊑ᵣ r\n")
    assert entity(onto, "r") not in entity(onto, "r").is_a


@pytest.mark.parametrize(
    "document",
    [
        "q ⊑ owl:topObjectProperty\np ⊑ᵣ q\n",
        "⊤ ⊑ ∀q.xsd:string\np ⊑ᵣ q\n",
        "q ⊑ owl:topObjectProperty\np ⊑ᵣ q⁻\n",
    ],
    ids=lambda d: d.splitlines()[-1],
)
def test_a_document_using_the_operator_settles(document):
    """Written back as `⊑`, because addle can hold no pun to disambiguate.

    That is a normalisation, not a loss: the two operators mean one thing when
    the names are unambiguous, and here they always are.
    """
    once = rewrite(document)
    assert "⊑ᵣ" not in once, once
    assert addle.dumps(addle.loads(once, world=World(), warnings=[]),
                       include_header=False).strip() == once


def test_the_reference_implementations_output_reads_back():
    """The case this exists for: owltx writes `⊑ᵣ` for a punned super-property.

    addle drops the class side of the pun with a warning, which it already did,
    and keeps the role inclusion — which before this it could not even parse.
    """
    warnings = []
    onto = addle.loads(
        H
        + "myClass ⊑ ⊤\n"
        + "myPun ⊑ owl:topObjectProperty\n"
        + "∃myPun.⊤ ⊑ myClass\n"
        + "mySubPun ⊑ᵣ myPun\n",
        world=World(), warnings=warnings)
    assert entity(onto, "myPun") in entity(onto, "mySubPun").is_a
