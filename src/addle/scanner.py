"""Pass 1: classify every name in a document as class, property or predicate.

DLe is locally ambiguous about entity types. In ``∃r.C`` the name ``r`` is an
object property if ``C`` is a class expression and a data property if ``C`` is a
datatype — and ``locatedIn ⊑ containedIn`` is syntactically indistinguishable
from ``Animal ⊑ WildlifeConcept``. Neither can be decided without seeing the
whole document, so classification happens in its own pass before any Owlready2
entity is created.

This mirrors ``EntityTypeScanner`` in the Java implementation, including its
propagation of property kinds across sub-property axioms.
"""

from antlr4.tree.Tree import TerminalNode

from ._antlr.DLESyntaxParser import DLESyntaxParser as P
from .vocab import (
    OWL_NS,
    RDF_NS,
    RDFS_NS,
    TOP_DATA_PROPERTY_IRI,
    TOP_OBJECT_PROPERTY_IRI,
    TRIPLE_CLASS,
    TRIPLE_OBJECT_PROPERTY,
    TRIPLE_PREDICATES,
    TRIPLE_PREDICATE_NAMES,
    TRIPLE_PROPERTY,
    is_datatype_name,
)

#: The top data range. A name under it is a datatype, by declaration.
RDFS_LITERAL_IRI = RDFS_NS + "Literal"

#: The metaclass a datatype declaration asserts membership of.
RDFS_DATATYPE_IRI = RDFS_NS + "Datatype"

OBJECT = "object"
DATA = "data"
ANNOTATION = "annotation"
UNKNOWN = "unknown"


def _name_text(ctx):
    return ctx.getText() if ctx is not None else None


def _predicate_ref_name(ctx):
    """The name inside a ``predicateRef``, through any number of parentheses."""
    while ctx.name() is None:
        ctx = ctx.predicateRef()
    return _name_text(ctx.name())


def _ofn_key_groups(ctx):
    """Each property of a functional-syntax key, paired with its declared kind.

    ANTLR flattens both parenthesised groups into one ``propertyExpr()`` list, so
    the boundary is recovered by counting the parentheses the axiom itself opens:
    the first belongs to HasKey, the second to the object group, the third to the
    data group. Parentheses inside the class expression are that node's children,
    not these, so they cannot be miscounted.
    """
    depth = 0
    out = []
    for child in ctx.children:
        if isinstance(child, TerminalNode):
            if child.getText() == "(":
                depth += 1
        elif isinstance(child, P.PropertyExprContext):
            out.append((child, OBJECT if depth == 2 else DATA))
    return out


def _is_inverted(ctx):
    """Whether a ``propertyExpr`` applies an odd number of inverse markers.

    ``r⁻`` is inverted, ``r⁻⁻`` is not, and parentheses make no difference. Only
    an object property can be inverted at all, so this is kind evidence.
    """
    inverted = False
    while True:
        if isinstance(ctx, P.InversePropertyExprContext):
            inverted = not inverted
            ctx = ctx.propertyExpr()
        elif isinstance(ctx, P.ParenPropertyExprContext):
            ctx = ctx.propertyExpr()
        else:
            return inverted


def _property_name(ctx):
    """The bare name of a ``propertyExpr``, ignoring inverse markers and parentheses.

    ``propertyExpr`` nests, so ``r``, ``r⁻``, ``(r)⁻`` and ``r⁻⁻`` all name ``r``.
    Only the name matters to this pass: which kind of property it is cannot depend
    on how many times it was inverted.
    """
    while True:
        if isinstance(ctx, P.SimplePropertyExprContext):
            return _name_text(ctx.name())
        if isinstance(ctx, (P.InversePropertyExprContext, P.ParenPropertyExprContext)):
            ctx = ctx.propertyExpr()
            continue
        return None


class EntityKinds:
    """The result of pass 1: what kind of thing each name denotes."""

    def __init__(self, datatype_iris=(), expand=None):
        self.properties = {}       # name -> OBJECT | DATA | ANNOTATION | UNKNOWN
        self.predicates = set()    # names defined with ≝
        self.individuals = set()   # names appearing inside { … }
        self.class_names = set()   # names used in class position
        #: Names a position *proved* to be a class, kept even when the name is
        #: also a property. `class_names` has the pun removed from it at the end
        #: of propagation, because almost everything downstream wants one kind
        #: per name; this is what remembers that there were two.
        self.class_evidence = set()
        #: Names used as both a class and a property. Filled by `propagate`.
        self.punned = set()
        #: Names whose kind the document states outright, with
        #: `⊑ owl:topObjectProperty` or `⊑ owl:topDataProperty`. Firmer than
        #: any inferred position, and the writer has to put the marker back or
        #: the kind is lost on the next read.
        self.stated_kinds = set()
        self.datatypes = set()     # names denoting datatypes
        self._subproperty = []     # (sub, super) candidate pairs
        # Datatypes the document's imports declare, as IRIs: the importing
        # document may reach them through a different prefix, so the name as
        # written is not enough to match on.
        self._imported_datatype_iris = frozenset(datatype_iris)
        self._expand = expand
        # Datatypes this document declares, as written. Filled by the pre-pass
        # before the scan starts and not touched after, so that what a name
        # means cannot depend on how far down the file the scan has got.
        self.declared_datatypes = set()

    def names_datatype(self, name):
        """Whether this name denotes a datatype rather than a class.

        Built in, declared by this document, or declared by something it
        imports. It matters because a filler is what says whether its property
        takes objects or data, and a name nothing has declared is a class — so
        a range on an undeclared datatype made its property an object
        property, and the contradiction surfaced far away from the cause.
        """
        if is_datatype_name(name) or name in self.declared_datatypes:
            return True
        if not self._imported_datatype_iris or self._expand is None:
            return False
        iri = self._expand(name)
        return iri is not None and iri in self._imported_datatype_iris

    # ── recording ────────────────────────────────────────────────────────────

    def note_property(self, name, kind=UNKNOWN):
        if name is None:
            return
        current = self.properties.get(name, UNKNOWN)
        # A definite classification always wins over UNKNOWN. When two definite
        # kinds collide the document is inconsistent; DATA wins, matching the
        # Java implementation's `nameToPropertyOrClass`.
        if current == UNKNOWN or kind == DATA:
            self.properties[name] = kind if kind != UNKNOWN else current

    def note_stated_property(self, name, kind):
        """Record a kind the document states outright, which outranks inference.

        ``note_property`` lets DATA win a collision, which is right for two
        inferred positions but not here: the marker is the document saying so,
        and the reference treats it as firmer than any position and firmer than
        anything propagation reaches.
        """
        if name is None:
            return
        self.properties[name] = kind
        self.stated_kinds.add(name)

    def note_class(self, name, proves=True):
        """Record a name used in class position.

        ``proves`` says whether the position settles it. Almost every one does
        — a filler, an assertion's type, a conjunct, the right of a domain
        idiom. The exception is a bare name on each side of a ``⊑``, which is a
        sub-property axiom just as readily and is left to propagation.

        The distinction only matters to ``class_evidence``, which is read when
        deciding where a property hierarchy ends: a name whose only "class
        position" is an ambiguous subsumption would otherwise look like the
        boundary and stop the walk at every edge.
        """
        if name is None:
            return
        if self.names_datatype(name):
            self.datatypes.add(name)
        else:
            self.class_names.add(name)
            if proves:
                self.class_evidence.add(name)

    def kind_of_property(self, name):
        return self.properties.get(name, UNKNOWN)

    def is_property(self, name):
        return name in self.properties

    def is_object_property(self, name):
        return self.properties.get(name) == OBJECT

    def is_data_property(self, name):
        return self.properties.get(name) == DATA

    def is_annotation_property(self, name):
        return self.properties.get(name) == ANNOTATION

    def is_class(self, name):
        if name in self.properties or self.names_datatype(name):
            return False
        if name in self.predicates:
            # A ≝ definition on its own declares nothing: the reference
            # implementation leaves the name untyped and writes only the
            # rdf:value annotation. What makes an upper-case definition
            # "usable in DL axioms" is the document going on to *use* it in
            # class position, so that is the question asked here. Deciding on
            # the initial letter instead would disagree with the reference,
            # which types `senior ≝ …` as an object property the moment
            # `∃senior.⊤` appears.
            return name in self.class_names
        return True

    # ── propagation ──────────────────────────────────────────────────────────

    def _property_hierarchy(self):
        """Names that are properties because of where they sit, not what they say.

        A property hierarchy and a class hierarchy are both written ``a ⊑ b``,
        so an edge alone settles nothing. Membership used to spread along every
        edge from any property, which in a document whose class hierarchy is
        written that way — every SNOMED extract — walked up to the root and
        flooded back down: 16 classes where the reference sees 48.

        A name with no kind of its own belongs to the property hierarchy when
        everything beneath it does. Reaching a name the document proved to be a
        class means the subtree is mixed, and a mixed node is where the
        property hierarchy ends — the least common root of the properties, and
        the point the reference also stops at. The edge from there to its
        parent is then a class subsumption, which is what makes that name the
        pun.

        Not a search for the boundary: each node is judged by what lies under
        it, and the boundary is where the answer changes.

        Downward is a separate matter and not in doubt. Nothing but a property
        is subsumed by a property, so everything under one is one, whatever
        else the document says.
        """
        children = {}
        for sub, sup in self._subproperty:
            children.setdefault(sup, set()).add(sub)
        evidence = set(self.properties)
        # A pun is a property as much as a class, so its class side must not
        # read as the hierarchy ending. Only a name that is a class and nothing
        # else marks the boundary.
        class_only = self.class_evidence - evidence

        # Upward: a name with no kind of its own joins the hierarchy when
        # everything beneath it is in it.
        found = set()
        for name in {n for pair in self._subproperty for n in pair}:
            if name in evidence:
                continue
            below = _reachable(name, children)
            if below & evidence and not below & class_only:
                found.add(name)

        # Downward: nothing but a property is subsumed by a property, so this
        # direction is forced rather than inferred and needs no boundary.
        for name in list(evidence | found):
            found |= _reachable(name, children)
        return found - evidence

    def propagate(self):
        """Spread definite property kinds across sub-property axioms.

        Runs to a fixpoint in both directions: a known sub-property tells us
        about its super-property and vice versa. Anything still unknown at the
        end defaults to an object property, which is OWL's own default.
        """
        for name in self._property_hierarchy():
            self.properties.setdefault(name, UNKNOWN)

        # Object or data, among names already settled to be properties. Both
        # directions, because OWL requires a sub-property and its super to be
        # the same kind, so either end settles the other.
        changed = True
        while changed:
            changed = False
            for sub, sup in self._subproperty:
                if sub not in self.properties or sup not in self.properties:
                    continue
                sub_kind = self.properties[sub]
                sup_kind = self.properties[sup]
                if sub_kind != UNKNOWN and sup_kind == UNKNOWN:
                    self.properties[sup] = sub_kind
                    changed = True
                elif sup_kind != UNKNOWN and sub_kind == UNKNOWN:
                    self.properties[sub] = sup_kind
                    changed = True

        for name, kind in self.properties.items():
            if kind == UNKNOWN:
                self.properties[name] = OBJECT

        # Where the property hierarchy ends, the edge to the parent joins a
        # property to a class — which is not a sub-property axiom but a
        # subsumption of the property's class side. That is what makes the
        # boundary name a pun, and it is how the reference writes this shape.
        for sub, sup in self._subproperty:
            if sub in self.properties and sup not in self.properties:
                self.class_evidence.add(sub)

        # Names the document used both ways. Settled here, after propagation,
        # because which names are properties is not final until then.
        self.punned = self.class_evidence & set(self.properties)

        # A name classified as a property is not also a class.
        self.class_names -= set(self.properties)


class _Scanner:
    """Walks the parse tree recording what it learns about each name."""

    def __init__(self, datatype_iris=(), expand=None):
        self.kinds = EntityKinds(datatype_iris, expand)

    # ── entry ────────────────────────────────────────────────────────────────

    def scan(self, tree):
        self._collect_datatype_declarations(tree)
        for statement in tree.statement():
            child = statement.getChild(0)
            if isinstance(child, P.AnnotationContext):
                self._annotation(child)
            elif isinstance(child, P.AxiomContext):
                self._axiom(child)
        self.kinds.propagate()
        return self.kinds

    # ── datatype declarations ────────────────────────────────────────────────

    def _collect_datatype_declarations(self, tree):
        """Record the datatypes this document declares, before anything reads them.

        DL has no way to say what kind of thing a name is, so DLe says it the
        only way the language allows: ``T ⊑ rdfs:Literal`` puts the name under
        the top data range, and ``A ≡ xsd:string`` defines one in terms of
        another. Neither is an axiom worth keeping — both are carriers for
        something the logic cannot state.

        Run to a fixpoint, because the walk reads the set it is filling:
        ``A2 ≡ A1`` is only recognised once ``A1`` is known. A single pass in
        document order answers differently for each ordering of the same
        statements, and this pre-pass exists to remove an order dependence, so
        it must not have one of its own.
        """
        before = -1
        while len(self.kinds.declared_datatypes) != before:
            before = len(self.kinds.declared_datatypes)
            self._collect_datatype_declarations_once(tree)
        # `datatypes` is what the reader asks when deciding whether a name was
        # used as a type at all; a declaration is the strongest way to say so.
        self.kinds.datatypes |= self.kinds.declared_datatypes

    def _collect_datatype_declarations_once(self, node):
        if isinstance(node, P.SubClassAxiomContext):
            left = _single_bare_name(node.classExpr(0))
            right = _single_bare_name(node.classExpr(1))
            if left is not None and self._is_rdfs_literal(right):
                self.kinds.declared_datatypes.add(left)
        elif isinstance(node, (P.ObjectAssertionAxiomContext,
                               P.BinaryPredicateAssertionContext)):
            # `(T, rdfs:Datatype) : rdf:type` and `rdf:type(T, rdfs:Datatype)`,
            # the written-out spellings of the line below.
            names = ([node.name(2), node.name(0), node.name(1)]
                     if isinstance(node, P.ObjectAssertionAxiomContext)
                     else [node.name(0), node.name(1), node.name(2)])
            if (self._resolves_to(_name_text(names[0]), RDF_NS + "type")
                    and self._resolves_to(_name_text(names[2]), RDFS_DATATYPE_IRI)):
                self.kinds.declared_datatypes.add(_name_text(names[1]))
        elif isinstance(node, P.ClassAssertionAxiomContext):
            # `T : rdfs:Datatype` — the assertion spelling of a declaration, and
            # the one a reader reaches for when the question is what a name is.
            # Collected here with the others so a use of T above the line
            # resolves the same way as one below it.
            cls = _single_bare_name(node.classExpr())
            if cls is not None and self._resolves_to(cls, RDFS_DATATYPE_IRI):
                self.kinds.declared_datatypes.add(node.name().getText())
        elif isinstance(node, P.EquivAxiomContext):
            operands = node.classExpr()
            for i, operand in enumerate(operands):
                name = _single_bare_name(operand)
                if name is None or self.kinds.names_datatype(name):
                    continue
                if any(self._is_data_expr(other)
                       for j, other in enumerate(operands) if j != i):
                    self.kinds.declared_datatypes.add(name)
        for i in range(node.getChildCount()):
            child = node.getChild(i)
            if hasattr(child, "getChildCount"):
                self._collect_datatype_declarations_once(child)

    def _is_rdfs_literal(self, name):
        return _is_rdfs_literal_name(name, self.kinds._expand)

    def _resolves_to(self, name, iri):
        """Whether a name denotes a given IRI, by the prefix map or by spelling.

        The spelling fallback is for a scan run without a prefix map; `rdfs:`
        and `owl:` are implicit in every DLe document, so those spellings
        cannot mean anything else.
        """
        expand = self.kinds._expand
        if expand is not None and expand(name) == iri:
            return True
        prefix = ("rdfs:" if iri.startswith(RDFS_NS)
                  else "rdf:" if iri.startswith(RDF_NS) else "owl:")
        return name == prefix + iri.rsplit("#", 1)[1]

    def _is_data_expr(self, ctx):
        """Whether a class expression is a data range rather than a class.

        Built strictly from data atoms joined by ⊔ and ⊓. A restriction is
        never one however data-ish its filler: `∃flag.{true}` describes the
        individuals that have a boolean flag, so it is a class, and reading it
        as a data range made every name equivalent to one into a datatype.
        """
        if isinstance(ctx, P.UnionOfContext):
            return (self._is_data_expr(ctx.classExpr())
                    and self._is_data_intersection(ctx.intersectionExpr()))
        if isinstance(ctx, P.IntersectionWrapContext):
            return self._is_data_intersection(ctx.intersectionExpr())
        return False

    def _is_data_intersection(self, ctx):
        if isinstance(ctx, P.IntersectionOfContext):
            return (self._is_data_intersection(ctx.intersectionExpr())
                    and self._is_data_primary(ctx.primary()))
        if isinstance(ctx, P.PrimaryWrapContext):
            return self._is_data_primary(ctx.primary())
        return False

    def _is_data_primary(self, ctx):
        # Only `atom` can be a data range; every other primary is a
        # restriction or a complement, and so a class.
        return isinstance(ctx, P.AtomWrapContext) and self._is_data_atom(ctx.atom())

    def _is_data_atom(self, atom):
        if isinstance(atom, P.NameAtomContext):
            return self.kinds.names_datatype(_name_text(atom))
        if isinstance(atom, P.OneOfAtomContext):
            return _one_of_is_literals(atom.oneOfList())
        if isinstance(atom, (P.EmptyAtomContext,          # () is an empty data range
                             P.DataRangeAtomContext,      # [datatype ⊓ [facet …]]
                             P.RestrictedDatatypeAtomContext)):  # xsd:integer[≥1]
            return True
        if isinstance(atom, P.ParenAtomContext):
            return self._is_data_expr(atom.classExpr())
        return False

    # ── annotations ──────────────────────────────────────────────────────────

    def _annotation(self, ctx):
        if isinstance(ctx, P.PredicateDefinitionContext):
            self.kinds.predicates.add(_name_text(ctx.name(0)))
        elif isinstance(ctx, P.FolAnnotationContext):
            self.kinds.predicates.add(_name_text(ctx.name()))
        elif isinstance(ctx, P.AnnAnnotationContext):
            self.kinds.note_property(_name_text(ctx.name(1)), ANNOTATION)
        # @label/@doc/@db/@storage tell us nothing about the subject's kind.

    # ── axioms ───────────────────────────────────────────────────────────────

    def _axiom(self, ctx):
        if isinstance(ctx, (P.TransitiveRoleAxiomContext, P.ReflexiveRoleAxiomContext,
                            P.IrreflexiveRoleAxiomContext, P.SymmetricRoleAxiomContext,
                            P.AsymmetricRoleAxiomContext)):
            # These characteristics only exist for object properties.
            self.kinds.note_property(_property_name(ctx.propertyExpr()), OBJECT)

        elif isinstance(ctx, P.SubRoleAxiomContext):
            # `p ⊑ᵣ q` — the role reading, said rather than inferred. Both ends
            # are properties by position, which is the point of the operator; of
            # which kind is left open, so evidence anywhere can still settle it.
            # Recorded as a sub-property pair for the same reason `p ⊑ q` is:
            # propagation is what carries a kind from one end to the other.
            names = [_property_name(e) for e in ctx.propertyExpr()]
            # `p ⊑ᵣ owl:topDataProperty` is the same kind marker, in the
            # spelling a name that is also a class has to use — `⊑` would read
            # as a class subsumption there. Same statement, same handling.
            marker = self._top_property_kind(names[1]) if len(names) == 2 else None
            if marker is not None and names[0]:
                self.kinds.note_stated_property(names[0], marker)
                return
            for name in names:
                self.kinds.note_property(name)
            if len(names) == 2 and all(names):
                self.kinds._subproperty.append((names[0], names[1]))

        elif isinstance(ctx, P.FunctionalRoleAxiomContext):
            # Func() applies to both object and data properties — kind unknown.
            # Func(r⁻) is the exception: only an object property has an inverse.
            expr = ctx.propertyExpr()
            kind = OBJECT if _is_inverted(expr) else UNKNOWN
            self.kinds.note_property(_property_name(expr), kind)

        elif isinstance(ctx, P.DisjointRoleAxiomContext):
            # Disj() likewise applies to either kind.
            for expr in ctx.propertyExpr():
                self.kinds.note_property(_property_name(expr), UNKNOWN)

        elif isinstance(ctx, (P.AnnPropDomainAxiomContext, P.AnnPropRangeAxiomContext)):
            self.kinds.note_property(_name_text(ctx.name(0)), ANNOTATION)
            self.kinds.note_class(_name_text(ctx.name(1)))

        elif isinstance(ctx, P.FunctionalPropertyAxiomContext):
            self.kinds.note_property(_property_name(ctx.propertyExpr()), UNKNOWN)
            self._class_expr(ctx.classExpr())

        elif isinstance(ctx, P.HasKeyAxiomContext):
            self._class_expr(ctx.classExpr())
            for expr in ctx.keyExpr().propertyExpr():
                self.kinds.note_property(_property_name(expr), UNKNOWN)

        elif isinstance(ctx, P.UnaryPredicateAssertionContext):
            self.kinds.note_class(_name_text(ctx.name(0)))

        elif isinstance(ctx, P.BinaryPredicateAssertionContext):
            if not self._triple(ctx.name(0), ctx.name(1), ctx.name(2)):
                self.kinds.note_property(_name_text(ctx.name(0)), OBJECT)

        elif isinstance(ctx, P.BinaryDataPredicateAssertionContext):
            self.kinds.note_property(_name_text(ctx.name(0)), DATA)

        elif isinstance(ctx, P.OfnHasKeyAxiomContext):
            # The functional syntax states the object/data split itself, which
            # makes it the strongest evidence available: a property in the data
            # group is a data property because the document said so.
            self._class_expr(ctx.classExpr())
            for expr, kind in _ofn_key_groups(ctx):
                self.kinds.note_property(_property_name(expr), kind)

        elif isinstance(ctx, (P.SameIndividualAxiomContext,
                              P.DifferentIndividualsAxiomContext)):
            # Every name here is an individual. This pass records the kinds of
            # names that must be one thing, and an individual is not one of
            # those — a name can be an individual and a class at once.
            pass

        elif isinstance(ctx, P.ObjectAssertionAxiomContext):
            # (a,b) : r — the value is a name, so r relates individuals.
            if not self._triple(ctx.name(2), ctx.name(0), ctx.name(1)):
                self.kinds.note_property(_name_text(ctx.name(2)), OBJECT)

        elif isinstance(ctx, P.DataAssertionAxiomContext):
            # (a,"x") : d — the value is a literal, so d is a data property.
            self.kinds.note_property(_name_text(ctx.name(1)), DATA)

        elif isinstance(ctx, P.NegativeObjectAssertionAxiomContext):
            self.kinds.note_property(_name_text(ctx.name(2)), OBJECT)

        elif isinstance(ctx, P.NegativeDataAssertionAxiomContext):
            self.kinds.note_property(_name_text(ctx.name(1)), DATA)

        elif isinstance(ctx, P.ClassAssertionAxiomContext):
            # Whichever way the individual/class split resolves, the right-hand
            # side is a class. The individual is not recorded: a name can be an
            # individual and a class at once, and this pass decides kinds for
            # names that must be one thing.
            name = _single_bare_name(ctx.classExpr())
            # Unless the right-hand side is an OWL metaclass, in which case the
            # statement says what the *left* name is. The datatype case is read
            # in the pre-pass, where order cannot matter.
            if self._note_metaclass_kind(ctx.name().getText(), name):
                return
            if name is not None:
                self.kinds.note_class(name)
            self._class_expr(ctx.classExpr())

        elif isinstance(ctx, P.PrefixedClassAssertionAxiomContext):
            text = _name_text(ctx.PREFIXED_NAME())
            local = text.partition(":")[2]
            if local:
                self.kinds.note_class(local)

        elif isinstance(ctx, P.SubPropertyChainAxiomContext):
            self._chain(ctx.chainExpr())
            self.kinds.note_property(_property_name(ctx.propertyExpr()), OBJECT)

        elif isinstance(ctx, P.PropertyChainEquivAxiomContext):
            self.kinds.note_property(_name_text(ctx.name()), OBJECT)
            self._chain(ctx.chainExpr())

        elif isinstance(ctx, P.ChainedEquivSubAxiomContext):
            for expr in ctx.propertyExpr():
                self.kinds.note_property(_property_name(expr), OBJECT)

        elif isinstance(ctx, P.SubClassAxiomContext):
            left, right = ctx.classExpr(0), ctx.classExpr(1)
            self._subsumption(left, right)

        elif isinstance(ctx, P.EquivAxiomContext):
            left, right = ctx.classExpr(0), ctx.classExpr(1)
            self._equivalence(left, right)

    def _triple(self, predicate_ctx, subject_ctx, object_ctx):
        """Classify a triple whose predicate OWL or RDFS already defines.

        Returns False for an ordinary predicate, which stays a property
        assertion. For a recognised one the predicate is *not* a property of
        this document — reading ``rdfs:domain`` as one is what declared RDFS
        vocabulary as user vocabulary — and each end says what its position
        says.

        Evidence, not decoration: ``(p, C) : rdfs:domain`` is how the reader
        comes to know that ``p`` is a property at all, and whether it is a data
        one is left to the rest of the document.
        """
        predicate = _triple_predicate_iri(
            _name_text(predicate_ctx), self.kinds._expand)
        positions = TRIPLE_PREDICATES.get(predicate)
        if positions is None:
            return False
        subject, obj = _name_text(subject_ctx), _name_text(object_ctx)
        # `(X, owl:Class) : rdf:type` is the compact `X : owl:Class` written out,
        # and the two must not come apart.
        if predicate == RDF_NS + "type" and self._note_metaclass_kind(subject, obj):
            return True
        self._triple_position(subject, positions[0])
        self._triple_position(obj, positions[1])
        if positions[0] == positions[1] == TRIPLE_PROPERTY:
            # Tied, so a kind known at either end reaches the other: OWL has no
            # axiom that mixes the object and data hierarchies.
            self.kinds._subproperty.append((subject, obj))
        return True

    #: What an OWL metaclass says about the name asserted to belong to it.
    _METACLASS_KINDS = {
        "Class": "class",
        "ObjectProperty": OBJECT,
        "DatatypeProperty": DATA,
        "AnnotationProperty": ANNOTATION,
        "NamedIndividual": "individual",
    }

    def _note_metaclass_kind(self, subject, cls):
        """Record what `X : owl:ObjectProperty` and its kin say about X.

        Returns whether the statement was one of them. The datatype spelling is
        handled in the pre-pass instead: a datatype decides how the fillers that
        mention it read, so it has to be known before the walk starts.
        """
        if cls is None or subject is None:
            return False
        if self._resolves_to(cls, RDFS_DATATYPE_IRI):
            return True            # already recorded by the pre-pass
        for local, kind in self._METACLASS_KINDS.items():
            if not self._resolves_to(cls, OWL_NS + local):
                continue
            if kind == "class":
                self.kinds.note_class(subject)
            elif kind != "individual":
                self.kinds.note_property(subject, kind)
            return True
        return False

    def _triple_position(self, name, position):
        if name is None:
            return
        if position == TRIPLE_CLASS:
            self.kinds.note_class(name)
        elif position == TRIPLE_PROPERTY:
            self.kinds.note_property(name)
        elif position == TRIPLE_OBJECT_PROPERTY:
            self.kinds.note_property(name, OBJECT)

    def _top_property_kind(self, name):
        """``OBJECT``/``DATA`` if ``name`` is one of the two kind markers, else None.

        DL has no way to state what kind of thing a name is, so DLe states it
        with the one subsumption always true of a property. The reference
        writes these for every name whose kind a reader could not otherwise
        infer — puns, and names breaking the case convention — which is
        precisely where the marker is the only evidence there is, and where
        ignoring it left the name a class (#38).
        """
        if name is None:
            return None
        if self._resolves_to(name, TOP_OBJECT_PROPERTY_IRI):
            return OBJECT
        if self._resolves_to(name, TOP_DATA_PROPERTY_IRI):
            return DATA
        return None

    def _subsumption(self, left, right):
        left_name = _single_bare_name(left)
        right_name = _single_bare_name(right)

        # `p ⊑ owl:topDataProperty` states p's kind. It is not a sub-property
        # axiom and the top property is not a name of this document, so neither
        # the pair nor the class note below applies — recording them made the
        # marker a plain subsumption between two classes and the one line
        # saying what p is said nothing at all.
        marker = self._top_property_kind(right_name)
        if left_name and marker is not None:
            self.kinds.note_stated_property(left_name, marker)
            return

        # `a ⊑ b` with two bare names is a sub-property axiom when either side is
        # already known to be a property; recorded either way and resolved during
        # propagation.
        if left_name and right_name:
            self.kinds._subproperty.append((left_name, right_name))
            if not self.kinds.is_property(left_name):
                self.kinds.note_class(left_name, proves=False)
            if not self.kinds.is_property(right_name):
                self.kinds.note_class(right_name, proves=False)
            return

        # `p ⊑ q⁻` is a sub-property axiom: only a property has an inverse, so
        # both ends are properties and the left one is not a class. It was read
        # as a class expression, which left `p` a ThingClass carrying
        # `Inverse(q)` as a base — not a thing OWL has — and the document then
        # did not settle, because writing it back produced a plain `⊑` that was
        # read differently again.
        right_inverse = _single_inverse_name(right)
        if left_name and right_inverse:
            self.kinds.note_property(left_name, OBJECT)
            self.kinds.note_property(right_inverse, OBJECT)
            return

        # `A ⊓ B ⊑ ⊥` is disjointness, and properties are made disjoint with
        # the same spelling — the reference reads exactly this shape as
        # DisjointObjectProperties. So the operands are a class position that
        # does not prove anything, like a bare name on each side of a `⊑`.
        if _is_bottom(right):
            names = [_name_text(atom) for atom in _leaf_atoms(left)
                     if isinstance(atom, P.NameAtomContext)]
            if len(names) > 1 and all(names):
                for name in names:
                    self.kinds.note_class(name, proves=False)
                return

        # `p⁻` on the right of a subsumption is a property axiom (e.g. symmetry).
        self._class_expr(left)
        self._class_expr(right)

    def _equivalence(self, left, right):
        left_name = _single_bare_name(left)
        right_inverse = _single_inverse_name(right)
        if left_name and right_inverse:
            # `contains ≡ locatedIn⁻` — both sides are object properties.
            self.kinds.note_property(left_name, OBJECT)
            self.kinds.note_property(right_inverse, OBJECT)
            return
        self._class_expr(left)
        self._class_expr(right)

    def _chain(self, ctx):
        for expr in ctx.propertyExpr():
            self.kinds.note_property(_property_name(expr), OBJECT)

    # ── class expressions ────────────────────────────────────────────────────

    def _class_expr(self, ctx):
        if ctx is None:
            return
        if isinstance(ctx, P.UnionOfContext):
            self._class_expr(ctx.classExpr())
            self._class_expr(ctx.intersectionExpr())
        elif isinstance(ctx, P.IntersectionWrapContext):
            self._class_expr(ctx.intersectionExpr())
        elif isinstance(ctx, P.IntersectionOfContext):
            self._class_expr(ctx.intersectionExpr())
            self._class_expr(ctx.primary())
        elif isinstance(ctx, P.PrimaryWrapContext):
            self._class_expr(ctx.primary())
        else:
            self._primary(ctx)

    def _primary(self, ctx):
        if ctx is None:
            return

        if isinstance(ctx, P.ComplementContext):
            self._class_expr(ctx.primary())

        elif isinstance(ctx, (P.MultiRoleSomeValuesFromContext,
                              P.MultiRoleAllValuesFromContext)):
            # ∃r₁,r₂.pred — the filler is a predicate, which says nothing
            # about the roles. These usually do compare attribute values, but
            # "usually" recorded as DATA is evidence, and DATA always wins:
            # `common:workspace`, with a class range two lines above, came out
            # a data property whose range was a class. The reference treats the
            # position as no evidence at all, and so does this.
            for expr in ctx.propertyExpr():
                self.kinds.note_property(_property_name(expr))
            self.kinds.predicates.add(_predicate_ref_name(ctx.predicateRef()))

        elif isinstance(ctx, (P.SomeValuesFromContext, P.AllValuesFromContext,
                              P.ImplicitSomeValuesFromContext,
                              P.CardinalityRestrictionContext)):
            role = _property_name(ctx.propertyExpr())
            filler = ctx.primary()
            self.kinds.note_property(role, self._filler_kind(filler, role))
            self._filler(filler, role)

        elif isinstance(ctx, P.UnqualifiedCardinalityRestrictionContext):
            self.kinds.note_property(_property_name(ctx.propertyExpr()), UNKNOWN)

        elif isinstance(ctx, P.AtomWrapContext):
            self._atom(ctx.atom())

        else:
            self._atom(ctx)

    def _filler_kind(self, filler, role):
        """Decide the role's kind from the shape of its filler."""
        if filler is None:
            return UNKNOWN

        atom = _unwrap_atom(filler)
        if atom is None:
            # A compound filler (union/intersection) — inspect its leaves.
            return self._compound_filler_kind(filler)

        if isinstance(atom, (P.RestrictedDatatypeAtomContext, P.DataRangeAtomContext)):
            return DATA
        if isinstance(atom, P.NameAtomContext):
            name = _name_text(atom)
            if self.kinds.names_datatype(name):
                return DATA
            if name in self.kinds.predicates:
                return DATA
            return OBJECT
        if isinstance(atom, P.OneOfAtomContext):
            return DATA if _one_of_is_literals(atom.oneOfList()) else OBJECT
        if isinstance(atom, (P.TopAtomContext, P.BottomAtomContext)):
            return UNKNOWN  # ⊤/⊥ are legal for either kind
        if isinstance(atom, P.SelfAtomContext):
            return OBJECT
        if isinstance(atom, P.ParenAtomContext):
            return self._compound_filler_kind(atom.classExpr())
        return UNKNOWN

    def _compound_filler_kind(self, ctx):
        """Kind implied by a union/intersection filler: DATA if any leaf is a datatype."""
        kinds = set()
        for atom in _leaf_atoms(ctx):
            if isinstance(atom, (P.RestrictedDatatypeAtomContext, P.DataRangeAtomContext)):
                kinds.add(DATA)
            elif isinstance(atom, P.NameAtomContext):
                kinds.add(DATA if self.kinds.names_datatype(_name_text(atom)) else OBJECT)
            elif isinstance(atom, P.OneOfAtomContext):
                kinds.add(DATA if _one_of_is_literals(atom.oneOfList()) else OBJECT)
        if DATA in kinds:
            return DATA
        if OBJECT in kinds:
            return OBJECT
        return UNKNOWN

    def _filler(self, filler, role):
        if filler is None:
            return
        atom = _unwrap_atom(filler)
        if isinstance(atom, P.NameAtomContext):
            name = _name_text(atom)
            if name not in self.kinds.predicates:
                self.kinds.note_class(name)
            return
        if isinstance(atom, P.OneOfAtomContext):
            self._one_of(atom.oneOfList(), role)
            return
        if atom is None:
            self._primary(filler)
        else:
            self._atom(atom)

    def _atom(self, ctx):
        if ctx is None:
            return
        if isinstance(ctx, P.NameAtomContext):
            self.kinds.note_class(_name_text(ctx))
        elif isinstance(ctx, P.InversePropertyAtomContext):
            self.kinds.note_property(_property_name(ctx.propertyExpr()), OBJECT)
        elif isinstance(ctx, P.RestrictedDatatypeAtomContext):
            self.kinds.datatypes.add(_name_text(ctx.name()))
        elif isinstance(ctx, P.DataRangeAtomContext):
            self.kinds.datatypes.add(_name_text(ctx.datatypeRestriction().name()))
        elif isinstance(ctx, P.OneOfAtomContext):
            self._one_of(ctx.oneOfList(), None)
        elif isinstance(ctx, P.ParenAtomContext):
            self._class_expr(ctx.classExpr())

    def _one_of(self, ctx, role):
        for elem in ctx.oneOfElem():
            if isinstance(elem, P.IndividualElemContext):
                self.kinds.individuals.add(_name_text(elem.name()))


# ── tree shape helpers ───────────────────────────────────────────────────────


def _is_rdfs_literal_name(name, expand=None):
    """Whether a name, or a class expression, is the top data range.

    Resolved rather than compared as text, because a document may bind
    ``rdfs:`` to something else, or reach rdfs:Literal through a prefix of its
    own. Accepts a parse node for the convenience of callers holding one.
    """
    if name is not None and not isinstance(name, str):
        name = _single_bare_name(name)
    if name is None:
        return False
    if name == "rdfs:Literal":
        return True
    return expand is not None and expand(name) == RDFS_LITERAL_IRI


def _triple_predicate_iri(name, expand=None):
    """The IRI a predicate name resolves to, by the prefix map or by spelling.

    The spelling fallback is for a scan run without a prefix map: ``rdfs:`` and
    ``rdf:`` are implicit in every DLe document, so ``rdfs:domain`` cannot mean
    anything else — and a document that rebinds the prefix is caught by the map,
    which is asked first.
    """
    if name is None:
        return None
    if expand is not None:
        expanded = expand(name)
        if expanded is not None:
            return expanded
    return TRIPLE_PREDICATE_NAMES.get(name)


def _is_bottom(ctx):
    return isinstance(_unwrap_class_expr_atom(ctx), P.BottomAtomContext)


def _reachable(start, children):
    """Everything below ``start`` in the subsumption graph, cycles included."""
    seen, stack = set(), [start]
    while stack:
        for child in children.get(stack.pop(), ()):
            if child not in seen:
                seen.add(child)
                stack.append(child)
    return seen


def _single_bare_name(ctx):
    """The name text if ``ctx`` is nothing but a single bare name, else None."""
    atom = _unwrap_class_expr_atom(ctx)
    if isinstance(atom, P.NameAtomContext):
        return _name_text(atom)
    return None


def _single_inverse_name(ctx):
    """The name text if ``ctx`` is exactly ``name⁻``, else None."""
    atom = _unwrap_class_expr_atom(ctx)
    if isinstance(atom, P.InversePropertyAtomContext):
        # The atom is `propertyExpr INVERSE`, so it carries one ⁻ of its own and
        # the inner expression may carry more. Exactly one in total is `name⁻`;
        # two is `name` again and names no inverse at all.
        inner = atom.propertyExpr()
        if not _is_inverted(inner):
            return _property_name(inner)
    return None


def _unwrap_class_expr_atom(ctx):
    """Strip the union/intersection/primary wrappers, and parentheses, around a
    lone atom.

    Parentheses group and carry no meaning of their own, and generators emit
    them whether or not they are needed. Not seeing through them meant
    ``operatorOf ≡ (operatedBy⁻)`` was not recognised as naming an inverse, so
    ``operatorOf`` became a class whose equivalent was an Inverse construct —
    a different statement from the one the document made.
    """
    while True:
        if not isinstance(ctx, P.IntersectionWrapContext):
            return None
        inter = ctx.intersectionExpr()
        if not isinstance(inter, P.PrimaryWrapContext):
            return None
        atom = _unwrap_atom(inter.primary())
        if not isinstance(atom, P.ParenAtomContext):
            return atom
        ctx = atom.classExpr()


def _unwrap_atom(primary):
    """The atom inside a ``primary``, or None if it is a restriction."""
    if isinstance(primary, P.AtomWrapContext):
        return primary.atom()
    return None


def _leaf_atoms(ctx):
    """Every atom reachable from a class expression, ignoring restrictions."""
    found = []

    def walk(node):
        if node is None:
            return
        if isinstance(node, P.AtomContext) or isinstance(
            node, (P.NameAtomContext, P.TopAtomContext, P.BottomAtomContext,
                   P.SelfAtomContext, P.OneOfAtomContext, P.RestrictedDatatypeAtomContext,
                   P.DataRangeAtomContext, P.InversePropertyAtomContext,
                   P.EmptyAtomContext)
        ):
            found.append(node)
            if isinstance(node, P.ParenAtomContext):
                walk(node.classExpr())
            return
        for i in range(node.getChildCount()):
            child = node.getChild(i)
            if hasattr(child, "getChildCount"):
                walk(child)

    walk(ctx)
    return found


def _one_of_is_literals(ctx):
    """Whether a ``{ … }`` enumeration holds literals rather than individuals."""
    return any(isinstance(e, P.LiteralElemContext) for e in ctx.oneOfElem())


def scan(tree, datatype_iris=(), expand=None):
    """Classify every name in ``tree``. Returns :class:`EntityKinds`.

    ``datatype_iris`` are the datatypes the document's imports declare, and
    ``expand`` turns a name into an IRI so they can be recognised under
    whatever prefix this document uses for them.
    """
    return _Scanner(datatype_iris, expand).scan(tree)
