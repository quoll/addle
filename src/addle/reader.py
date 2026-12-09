"""Pass 2: turn a classified parse tree into an Owlready2 ontology.

Runs after :mod:`addle.scanner` has decided what each name denotes. Everything
here is about mapping DLe constructs onto Owlready2's object model — and, where
DLe says something OWL has no vocabulary for, onto the same annotation-based
encoding the Java implementation uses, so documents survive a trip through
either library.
"""

import types

import owlready2
from antlr4 import Token
from owlready2 import (
    AllDifferent,
    AllDisjoint,
    AnnotationProperty,
    AsymmetricProperty,
    ConstrainedDatatype,
    DataProperty,
    Datatype,
    FunctionalProperty,
    GeneralClassAxiom,
    Inverse,
    IrreflexiveProperty,
    Not,
    Nothing,
    ObjectProperty,
    OneOf,
    PropertyChain,
    ReflexiveProperty,
    Restriction,
    SymmetricProperty,
    Thing,
    TransitiveProperty,
)
from owlready2.class_construct import Construct
from owlready2.util import locstr
from owlready2 import InverseFunctionalProperty
from owlready2.base import EXACTLY, HAS_SELF, MAX, MIN, ONLY, SOME

from ._antlr.DLESyntaxLexer import DLESyntaxLexer
from ._antlr.DLESyntaxParser import DLESyntaxParser as P
from . import scanner
from .errors import DleSemanticError
from .imports import (
    declared_datatypes,
    document_iri,
    resolve_iri_import,
    resolve_quoted_import,
)
from .scanner import DATA, OBJECT, ANNOTATION

#: Appended to the class half of a punned IRI; see entity_for.
CLASS_SUFFIX = "\u209c"
from .vocab import (
    COMMENT_IRI,
    DB_IRI,
    DEFAULT_NS,
    DOC_IRI,
    FACET_KEYWORDS,
    IMPLICIT_PREFIXES,
    WELL_KNOWN_PREFIXES,
    INLINE_COMMENT_IRI,
    LABEL_IRI,
    OWL_NS,
    RDF_NS,
    PREDICATE_IRI,
    RDFS_NS,
    ORIGINAL_IRI,
    TOP_DATA_PROPERTY_IRI,
    TOP_OBJECT_PROPERTY_IRI,
    PREFIX_IRI,
    STORAGE_IRI,
    TRIPLE_METACLASSES,
    TRIPLE_PREDICATES_BY_IRI,
    XSD_NS,
    is_datatype_name,
    split_iri,
    synthetic_class_iri,
)

#: XSD/RDF datatype IRI → the Python type Owlready2 uses for it.
_DATATYPE_BY_IRI = {}


def _build_datatype_table():
    base = owlready2.base
    # Owlready2's own IRI → type mapping, which covers the XSD subtypes: xsd:int
    # is int and xsd:token is normstr, neither of which appears in the reverse
    # table below. Reading only the reverse table degraded both to xsd:string.
    for iri, abbrev in base._universal_iri_2_abbrev.items():
        datatype = base._universal_abbrev_2_datatype.get(abbrev)
        if datatype is not None and iri not in _DATATYPE_BY_IRI:
            _DATATYPE_BY_IRI[iri] = datatype
    for datatype, abbrev in base._universal_datatype_2_abbrev.items():
        iri = base._universal_abbrev_2_iri.get(abbrev)
        if iri and iri not in _DATATYPE_BY_IRI:
            _DATATYPE_BY_IRI[iri] = datatype
    # `float` is registered against xsd:decimal; xsd:double and xsd:float carry
    # the same Python type even though the IRI is not preserved on write.
    _DATATYPE_BY_IRI.setdefault(XSD_NS + "double", float)
    _DATATYPE_BY_IRI.setdefault(XSD_NS + "float", float)


_build_datatype_table()

_CHARACTERISTICS = {
    P.TransitiveRoleAxiomContext: TransitiveProperty,
    P.FunctionalRoleAxiomContext: FunctionalProperty,
    P.ReflexiveRoleAxiomContext: ReflexiveProperty,
    P.IrreflexiveRoleAxiomContext: IrreflexiveProperty,
    P.SymmetricRoleAxiomContext: SymmetricProperty,
    P.AsymmetricRoleAxiomContext: AsymmetricProperty,
}


class Reader:
    """Builds one Owlready2 ontology from one DLe parse tree."""

    def __init__(self, world=None, onto=None, base_iri=None, source=None):
        self.world = world or (onto.world if onto is not None else owlready2.default_world)
        self.onto = onto
        self.requested_base_iri = base_iri
        #: Where this document is, so a relative `@import` has something to
        #: resolve against. None for a document read from a string.
        self.document_iri = document_iri(source)
        self.prefixes = dict(IMPLICIT_PREFIXES)
        self.kinds = None
        self.warnings = []
        self._namespaces = {}
        self._entities = {}
        self._key_axioms = []

    # ── entry point ──────────────────────────────────────────────────────────

    def read(self, tree, tokens=None):
        # Declarations first, and that order is load-bearing: the prefix map
        # has to exist before an import can be resolved, and what the imports
        # declare has to be known before the kinds are settled rather than
        # after. Reading them afterwards is what let a property's range on an
        # imported datatype make it an object property.
        self._read_declarations(tree)
        self.kinds = scanner.scan(
            tree,
            datatype_iris=declared_datatypes(self.imports, self.warnings.append),
            expand=self._expand_or_none,
        )
        self._ensure_ontology()
        comments = _CommentIndex(tokens) if tokens is not None else None

        for statement in tree.statement():
            node = statement.getChild(0)
            if isinstance(node, P.AnnotationContext):
                self._annotation(node)
            else:
                self._axiom(node)
            # Comments are attached after the statement they precede, so the
            # entity they describe already exists as the right kind of thing.
            if comments is not None:
                self._attach_comments(comments, statement, node)

        self._apply_key_axioms()
        return self.onto

    # ── document-level declarations ──────────────────────────────────────────

    def _read_declarations(self, tree):
        self.ontology_iri = None
        self.version_iri = None
        self.imports = []

        self.declared_prefixes = []
        for decl in tree.prefixDecl():
            prefix = decl.PNAME_NS().getText()[:-1]
            namespace = self._declared_iri(decl)
            self.prefixes[prefix] = namespace
            # The implicit six need no recording: they are built into both
            # implementations and never written. Anything else is the author's
            # choice of name, which nothing else in the model remembers.
            if IMPLICIT_PREFIXES.get(prefix) != namespace:
                self.declared_prefixes.append((prefix, namespace))
        for decl in tree.ontologyDecl():
            self.ontology_iri = self._declared_iri(decl)
        for decl in tree.versionDecl():
            self.version_iri = self._declared_iri(decl)
        for decl in tree.importDecl():
            self.imports.append(self._import_iri(decl))

    def _import_iri(self, decl):
        """Where an ``@import`` points, resolved against this document.

        A relative reference names a file beside the one that declared it,
        which is the only base that means anything, and is the shape every
        ontology split across files has. Handed on as written it named nothing.
        The two spellings resolve differently: the bracketed form is an IRI
        reference already, while a quoted one is a literal path and is
        percent-encoded on the way through.

        A prefixed name is neither — it expands through the prefix map to an
        absolute IRI, and there is nothing left to resolve.
        """
        text = decl.STRING()
        if text is not None:
            quoted, _lang = _split_tagged(text.getText())
            return resolve_quoted_import(self.document_iri, quoted[1:-1])
        ref = decl.iriRef()
        if ref.IRI() is None:
            return self.expand(ref.name().getText())
        return resolve_iri_import(self.document_iri, _strip_angle(ref.IRI().getText()))

    def _declared_iri(self, decl):
        """The IRI a document-level declaration names.

        Every one of them accepts either an angle-bracketed IRI or a quoted
        string, because a model asked to write a document reaches for quotes as
        often as for brackets. The two mean the same thing; no escape processing
        applies to the string form, an IRI having no escapes to process.
        """
        text = decl.STRING()
        if text is not None:
            quoted, _lang = _split_tagged(text.getText())
            return quoted[1:-1]
        if hasattr(decl, "iriRef"):
            return self._iri_ref(decl.iriRef())
        return _strip_angle(decl.IRI().getText())

    def _ensure_ontology(self):
        if self.onto is None:
            base = (
                self.requested_base_iri
                or self.ontology_iri
                or self.prefixes.get("")
                or DEFAULT_NS
            )
            self.onto = self.world.get_ontology(base)

        if self.version_iri:
            self._add_object_triple(
                self.onto.base_iri.rstrip("#/"), OWL_NS + "versionIRI", self.version_iri
            )
        for iri in self.imports:
            self.onto.imported_ontologies.append(self.world.get_ontology(iri))

        self._persist_declared_prefixes()

    def _persist_declared_prefixes(self):
        """Keep the document's own ``@prefix`` lines on the ontology.

        Owlready2 stores no prefix map, so without this the author's choice of
        name is gone the moment parsing ends and the writer has to coin one from
        the namespace. That loses more than tidiness: a predicate definition is
        stored as text and keeps the name the document used, so a document whose
        prefixes were re-coined could no longer be read back at all.

        Declared rather than used, so a prefix whose last use was deleted does
        not vanish from the document. Someone adding a use back would otherwise
        meet an error about a line they never removed.
        """
        subject = self.onto.base_iri.rstrip("#/")
        for prefix, namespace in self.declared_prefixes:
            self._add_data_triple(subject, PREFIX_IRI, "%s: <%s>" % (prefix, namespace))

    # ── names and entities ───────────────────────────────────────────────────

    def _iri_ref(self, ctx):
        if ctx.IRI() is not None:
            return _strip_angle(ctx.IRI().getText())
        return self.expand(ctx.name().getText())

    def _is_known_prefix(self, prefix):
        """Whether a name may use this prefix: declared, or well known.

        Asked where the decision turns on a prefix *existing* rather than on what
        it expands to. Those must not depend on how far into the document the
        reader has got — ``skos:a:C`` has to mean the same thing at the top of a
        file and at the bottom — so they ask here rather than waiting for
        :meth:`expand` to have bound it.
        """
        return prefix in self.prefixes or prefix in WELL_KNOWN_PREFIXES

    def expand(self, name):
        """Expand a DLe name to a full IRI using the document's prefix map."""
        if name.startswith("<") and name.endswith(">"):
            return name[1:-1]
        if ":" in name:
            prefix, _, local = name.partition(":")
            namespace = self.prefixes.get(prefix)
            if namespace is None:
                namespace = WELL_KNOWN_PREFIXES.get(prefix)
                if namespace is None:
                    raise DleSemanticError("Unknown prefix %r in name %r" % (prefix, name))
                # Binding it here is what puts it in the output: the writer declares
                # every prefix that is not implicit. A document that never names one
                # never reaches this line, so never acquires the declaration.
                self.prefixes[prefix] = namespace
            return namespace + local
        return self.prefixes.get("", DEFAULT_NS) + name

    def _expand_or_none(self, name):
        """:meth:`expand` for a question, not for a decision.

        The scan asks about names it has not classified yet, including ones
        under a prefix the document never declares. That is an answer — the
        name is not an imported datatype — not an error, and it must not bind
        a well-known prefix as a side effect, which would put a declaration in
        the output for a prefix the document never used.
        """
        if ":" not in name or name.startswith("<"):
            return self.expand(name)
        prefix = name.partition(":")[0]
        if prefix not in self.prefixes and prefix not in WELL_KNOWN_PREFIXES:
            return None
        namespace = self.prefixes.get(prefix) or WELL_KNOWN_PREFIXES.get(prefix)
        return namespace + name.partition(":")[2]

    def _namespace(self, ns_iri):
        ns = self._namespaces.get(ns_iri)
        if ns is None:
            ns = self.onto.get_namespace(ns_iri)
            self._namespaces[ns_iri] = ns
        return ns

    def _names_a_type(self, name):
        """Whether pass 1 says this name denotes a class, property or datatype."""
        # `is_class` is a default — true for anything that is not a property, a
        # predicate or a datatype, and so true of every individual. The question
        # here is whether the name was actually *used* in a class position.
        return (name in self.kinds.class_names or name in self.kinds.properties
                or name in self.kinds.datatypes)

    def _new_entity(self, iri, base):
        # Owlready2 takes the target namespace from the enclosing `with` block
        # rather than a constructor argument.
        ns_iri, local = split_iri(iri)
        with self._namespace(ns_iri):
            return types.new_class(local, (base,))

    def entity_for(self, name, want=None):
        """The Owlready2 entity for a DLe name, created on first use.

        The kind comes from pass 1, so a name is created as the same kind of
        entity wherever in the document it first happens to be mentioned.

        ``want="class"`` asks for the class half of a pun. A punned name is two
        resources sharing an IRI, and Owlready2 maps one IRI to one entity, so
        the class half is given its own IRI with ``ₜ`` appended and the
        property keeps the original. Which half a position wants is not a
        guess — a class position wants the class — so the caller says.
        """
        key = (name, want)
        if key in self._entities:
            return self._entities[key]

        punned = want == "class" and name in self.kinds.punned
        iri = self.expand(name) + (CLASS_SUFFIX if punned else "")
        kind = None if punned else self.kinds.properties.get(name)

        existing = self.world[iri]
        # An IRI that carries triples but no rdf:type comes back from Owlready2
        # as an individual. That happens when an annotation mentioned the name
        # before any axiom did, and it is not the entity we want — fall through
        # and declare the right kind instead.
        if existing is not None and isinstance(existing, type):
            self._entities[key] = existing
            return existing

        if existing is not None and not punned and not self._names_a_type(name):
            # A genuine individual, declared by an assertion earlier in the
            # document, and pass 1 does not claim the name for a class or a
            # property. Declaring a class over it would ask Owlready2 to change
            # the entity's metaclass, which it refuses outright — `@label bob`
            # after `bob : Person` was a TypeError about object layouts.
            self._entities[key] = existing
            return existing

        if punned:
            # The class half. Its kind is settled by the position that asked.
            entity = self._new_entity(iri, Thing)
            # What it was called. Recorded rather than left to be inferred from
            # the spelling: a name that genuinely ends in ₜ would otherwise be
            # truncated on the way out, and the writer has no other way to know.
            self._add_data_triple(iri, ORIGINAL_IRI, self.expand(name))
        elif self.kinds.names_datatype(name):
            # Not a class and not a property. Owlready2 has a metaclass for it,
            # and getting this wrong is not a near miss: a ThingClass with
            # `str` appended to its `is_a` is what the TypeError about object
            # layouts was.
            entity = self._new_entity(iri, Datatype)
        elif kind == OBJECT:
            entity = self._new_entity(iri, ObjectProperty)
        elif kind == DATA:
            entity = self._new_entity(iri, DataProperty)
        elif kind == ANNOTATION:
            entity = self._new_entity(iri, AnnotationProperty)
        else:
            entity = self._new_entity(iri, Thing)

        self._entities[key] = entity
        return entity

    def individual_for(self, name):
        """The named individual for a DLe name inside a ``{ … }`` enumeration."""
        iri = self.expand(name)
        existing = self.world[iri]
        if existing is not None:
            if not isinstance(existing, owlready2.Thing):
                # OWL allows an IRI to name both a class (or a property) and an
                # individual; Owlready2 maps one IRI to one entity, so the pun
                # cannot be represented. Report it rather than silently mangling
                # it, and name which kinds collided — the two cases differ in
                # what the caller can do about it.
                other = ("a class" if isinstance(existing, owlready2.ThingClass)
                         else "a property")
                self.warnings.append(
                    "%s is used both as %s and as an individual; Owlready2 cannot "
                    "represent this punning, so the individual reference reuses "
                    "the existing entity" % (name, other)
                )
            return existing
        ns_iri, local = split_iri(iri)
        return self._namespace(ns_iri)[local] or Thing(local, namespace=self._namespace(ns_iri))

    def datatype_for(self, name):
        """The Python type Owlready2 uses for a DLe datatype name."""
        iri = self.expand(name)
        datatype = _DATATYPE_BY_IRI.get(iri)
        if datatype is None:
            self.warnings.append(
                "no Owlready2 datatype for %s; treating it as xsd:string" % name
            )
            return str
        return datatype

    # ── raw triples ──────────────────────────────────────────────────────────
    #
    # Annotation assertions are written as triples rather than through the
    # `entity.label = [...]` accessors. That keeps predicate IRIs untyped (as
    # OWLAPI leaves them) and avoids depending on Owlready2 python_name lookup
    # for `@ann` properties whose names are not Python identifiers.

    def _storid(self, iri):
        return self.world._abbreviate(iri)

    def _add_data_triple(self, subject_iri, property_iri, value):
        obj, datatype = self.onto._to_rdf(value)
        self.onto._add_data_triple_spod(
            self._storid(subject_iri), self._storid(property_iri), obj, datatype
        )

    def _add_object_triple(self, subject_iri, property_iri, object_iri):
        self.onto._add_obj_triple_spo(
            self._storid(subject_iri), self._storid(property_iri), self._storid(object_iri)
        )

    # ── annotations ──────────────────────────────────────────────────────────

    def _annotation(self, ctx):
        if isinstance(ctx, P.LabelAnnotationContext):
            self._annotate(ctx.name(), LABEL_IRI, self._annotation_string(ctx.annotationString()))

        elif isinstance(ctx, P.DocAnnotationContext):
            self._annotate(ctx.name(), DOC_IRI, self._annotation_string(ctx.annotationString()))

        elif isinstance(ctx, P.StorageAnnotationContext):
            self._annotate(ctx.name(), STORAGE_IRI, self._annotation_string(ctx.annotationString()))

        elif isinstance(ctx, P.DbAnnotationContext):
            self._db_annotation(ctx)

        elif isinstance(ctx, P.AnnAnnotationContext):
            # The subject is declared for the same reason `_annotate` declares
            # its own: `@ann A p "x"` before `A ⊑ ⊤` otherwise left an untyped
            # individual at A's IRI, and the axiom could not then make it a class.
            # Only the property was declared here, which is why @label and @doc
            # never showed the fault and @ann did.
            self._declare_subject(ctx.name(0).getText())
            subject = self.expand(ctx.name(0).getText())
            prop = self.expand(ctx.name(1).getText())
            self.entity_for(ctx.name(1).getText())  # declare the annotation property
            value = ctx.annotationValue()
            if isinstance(value, P.StringAnnotationValueContext):
                self._add_data_triple(subject, prop, self._annotation_string(value.annotationString()))
            else:
                self._add_object_triple(subject, prop, self.expand(value.name().getText()))

        elif isinstance(ctx, P.PredicateDefinitionContext):
            # greaterThan(x,y) ≝ x > y  →  rdf:value "greaterThan(x,y) → x > y"
            names = ctx.name()
            args = ",".join(n.getText() for n in names[1:])
            body = _definition_body(ctx.DEFINED_AS_LINE().getText())
            signature = "%s(%s)" % (names[0].getText(), args)
            self._declare_if_used(names[0].getText())
            self._add_data_triple(
                self.expand(names[0].getText()), PREDICATE_IRI, "%s → %s" % (signature, body)
            )

        elif isinstance(ctx, P.FolAnnotationContext):
            body = _definition_body(ctx.DEFINED_AS_LINE().getText())
            self._declare_if_used(ctx.name().getText())
            self._add_data_triple(
                self.expand(ctx.name().getText()),
                PREDICATE_IRI,
                "%s → %s" % (ctx.name().getText(), body),
            )

    def _declare_if_used(self, name):
        """Create the entity for a ≝ name that is also used as one.

        Order matters here in a way it does not for OWLAPI. Writing the
        rdf:value triple first leaves an IRI carrying triples but no rdf:type,
        which Owlready2 hands back as an *individual*; asking it to become a
        class or a property afterwards is a metaclass change, which it refuses
        with an error about object layouts. Declaring first means the later
        axiom finds the entity it expects.

        A definition that is never used in a class or role position is still
        left untyped, which is what the reference implementation does.
        """
        if self._names_a_type(name):
            self.entity_for(name)

    def _declare_subject(self, name):
        """Declare what an annotation is about, before its triple is written.

        Order matters here in a way it does not for OWLAPI, which has no entity
        identity to get wrong. Writing a triple on an IRI that carries no
        ``rdf:type`` leaves Owlready2 holding an *individual* there, and asking
        that to become a class or a property afterwards is a metaclass change it
        refuses outright. Declaring first means a later axiom finds the entity it
        expects, whichever order the document puts them in.

        Predicates are not OWL entities and are deliberately left untyped,
        exactly as OWLAPI leaves them; only the annotation itself is written. One
        the document also uses as a class or a property is an entity after all.
        """
        if name not in self.kinds.predicates:
            self.entity_for(name)
        else:
            self._declare_if_used(name)

    def _db_annotation(self, ctx):
        """``@db`` in its three forms.

        ``rdfs:isDefinedBy`` ranges over rdfs:Resource, so the identifier may be
        a literal or an IRI: a string is a key the database is queried by, a
        name is the resource it is queried by once the store speaks RDF. The
        bare form names the subject itself, not its name written out as a
        string — ``@db A`` says A is in the database under its own identifier,
        and the identifier of a resource is its IRI.
        """
        name = ctx.name().getText()
        self._declare_subject(name)
        subject = self.expand(name)
        given = ctx.annotationValue()
        if given is None:
            self._add_object_triple(subject, DB_IRI, subject)
        elif isinstance(given, P.StringAnnotationValueContext):
            self._add_data_triple(
                subject, DB_IRI, self._annotation_string(given.annotationString()))
        else:
            self._add_object_triple(subject, DB_IRI, self.expand(given.name().getText()))

    def _annotate(self, name_ctx, property_iri, value):
        name = name_ctx.getText()
        self._declare_subject(name)
        self._add_data_triple(self.expand(name), property_iri, value)

    def _attach_comments(self, comments, statement, node):
        subject = self._statement_subject(node)
        if subject is None:
            return
        for text in comments.leading(statement):
            self._add_data_triple(subject, COMMENT_IRI, text)
        trailing = comments.trailing(statement)
        if trailing is not None:
            self._add_data_triple(subject, INLINE_COMMENT_IRI, trailing)

    def _statement_subject(self, node):
        """The IRI a statement's comments should be attached to."""
        try:
            if isinstance(node, (P.LabelAnnotationContext, P.DocAnnotationContext,
                                 P.StorageAnnotationContext, P.DbAnnotationContext)):
                return self.expand(node.name().getText())
            if isinstance(node, P.AnnAnnotationContext):
                return self.expand(node.name(0).getText())
            if isinstance(node, P.PredicateDefinitionContext):
                return self.expand(node.name(0).getText())
            if isinstance(node, P.FolAnnotationContext):
                return self.expand(node.name().getText())
            if isinstance(node, (P.SubClassAxiomContext, P.EquivAxiomContext)):
                name = scanner._single_bare_name(node.classExpr(0))
                if name:
                    return self.expand(name)
                return self._first_property_iri(node.classExpr(0))
            if isinstance(node, P.HasKeyAxiomContext):
                name = scanner._single_bare_name(node.classExpr())
                return self.expand(name) if name else None
            # A statement whose subject is a property expression rather than a
            # bare name: the chain axioms, and the role characteristics, which
            # all took a plain `name` before propertyExpr became recursive.
            if hasattr(node, "propertyExpr"):
                value = node.propertyExpr()
                if value is not None and not isinstance(value, list):
                    name = scanner._property_name(value)
                    if name is not None:
                        return self.expand(name)
            for attr in ("name",):
                if hasattr(node, attr):
                    value = getattr(node, attr)()
                    if value is not None and not isinstance(value, list):
                        return self.expand(value.getText())
        except DleSemanticError:
            return None
        return None

    def _first_property_iri(self, ctx):
        """The IRI of the first role mentioned in a class expression, if any."""
        stack = [ctx]
        while stack:
            node = stack.pop(0)
            if node is None or not hasattr(node, "getChildCount"):
                continue
            if isinstance(node, P.PropertyExprContext):
                name = scanner._property_name(node)
                if name is not None:
                    return self.expand(name)
                continue
            for i in range(node.getChildCount()):
                stack.append(node.getChild(i))
        return None

    # ── axioms ───────────────────────────────────────────────────────────────

    def _axiom(self, ctx):
        characteristic = _CHARACTERISTICS.get(type(ctx))
        if characteristic is not None:
            expr = ctx.propertyExpr()
            # Func(r⁻) is InverseFunctional(r). OWL has a dedicated axiom for it,
            # and the two say the same thing, so the dedicated one is what gets
            # built — matching the reference implementation, which writes both as
            # Functional(r⁻) and reads both back here.
            if characteristic is FunctionalProperty and scanner._is_inverted(expr):
                characteristic = InverseFunctionalProperty
            prop = self.entity_for(scanner._property_name(expr))
            if characteristic not in prop.is_a:
                prop.is_a.append(characteristic)
            return

        if isinstance(ctx, P.DisjointRoleAxiomContext):
            exprs = ctx.propertyExpr()
            # Disj(r, r⁻) is asymmetry: no pair in r has its converse in r.
            if len(exprs) == 2:
                names = [scanner._property_name(e) for e in exprs]
                if (names[0] is not None and names[0] == names[1]
                        and scanner._is_inverted(exprs[0])
                        != scanner._is_inverted(exprs[1])):
                    self._give_characteristic(names[0], AsymmetricProperty)
                    return
            props = [self._property_expr(e) for e in exprs]
            AllDisjoint(props, ontology=self.onto)
            return

        if isinstance(ctx, (P.AnnPropDomainAxiomContext, P.AnnPropRangeAxiomContext)):
            prop = self.entity_for(ctx.name(0).getText())
            target = self.entity_for(ctx.name(1).getText())
            attr = "domain" if isinstance(ctx, P.AnnPropDomainAxiomContext) else "range"
            getattr(prop, attr).append(target)
            return

        if isinstance(ctx, P.FunctionalPropertyAxiomContext):
            self._cardinality_axiom(ctx)
            return

        if isinstance(ctx, P.HasKeyAxiomContext):
            name = scanner._single_bare_name(ctx.classExpr())
            if name is None:
                self.warnings.append("key() on a complex class expression is not supported")
                return
            keys = [self._property_expr(e) for e in ctx.keyExpr().propertyExpr()]
            self._key_axioms.append((self.entity_for(name), keys))
            return

        if isinstance(ctx, P.SubRoleAxiomContext):
            # `p ⊑ᵣ q` — the same axiom `p ⊑ q` builds when nothing else claims
            # the names. The operator exists for when something does: a
            # super-property that is also a class makes the symbolic form
            # two-valued. Owlready2 cannot hold that pun at all (see #24), so
            # here the operator is simply the unambiguous way to say it.
            exprs = ctx.propertyExpr()
            self._role_inclusion(exprs[0], exprs[1])
            return

        if isinstance(ctx, P.SubPropertyChainAxiomContext):
            # r ∘ r ⊑ r is transitivity. Nobody writing a chain means the
            # degenerate one, and OWL has a dedicated axiom for what it says.
            exprs = ctx.chainExpr().propertyExpr()
            names = [scanner._property_name(e) for e in exprs]
            target_name = scanner._property_name(ctx.propertyExpr())
            if (len(names) == 2 and names[0] == names[1] == target_name
                    and target_name is not None
                    and not any(scanner._is_inverted(e) for e in exprs)
                    and not scanner._is_inverted(ctx.propertyExpr())):
                self._give_characteristic(target_name, TransitiveProperty)
                return
            chain = self._chain(ctx.chainExpr())
            target = self._property_expr(ctx.propertyExpr())
            target.property_chain.append(PropertyChain(chain))
            return

        if isinstance(ctx, P.PropertyChainEquivAxiomContext):
            chain = self._chain(ctx.chainExpr())
            target = self.entity_for(ctx.name().getText())
            target.property_chain.append(PropertyChain(chain))
            return

        if isinstance(ctx, P.ChainedEquivSubAxiomContext):
            exprs = [self._property_expr(e) for e in ctx.propertyExpr()]
            if len(exprs) == 3:
                target = exprs[2]
                target.property_chain.append(PropertyChain([exprs[0], exprs[1]]))
            return

        if isinstance(ctx, P.UnaryPredicateAssertionContext):
            # C(a) — the same statement as `a : C`, in the spelling first-order
            # logic uses and language models reach for unprompted.
            self._assert_named_class(ctx.name(1).getText(), ctx.name(0).getText())
            return

        if isinstance(ctx, P.BinaryPredicateAssertionContext):
            if not self._promote_triple(ctx.name(0), ctx.name(1), ctx.name(2)):
                self._assert_property(ctx.name(0), ctx.name(1), ctx.name(2))
            return

        if isinstance(ctx, P.BinaryDataPredicateAssertionContext):
            self._assert_property(ctx.name(0), ctx.name(1),
                                  self._literal_value(ctx.literal()))
            return

        if isinstance(ctx, P.OfnHasKeyAxiomContext):
            self._ofn_has_key(ctx)
            return

        if isinstance(ctx, P.SameIndividualAxiomContext):
            # `a = b = c` is one n-ary axiom, not a chain of pairs. owl:sameAs is
            # transitive and symmetric, so linking the rest to the first says all
            # of it without writing every pair.
            individuals = [self.individual_for(n.getText()) for n in ctx.name()]
            first, rest = individuals[0], individuals[1:]
            for other in rest:
                if other not in first.equivalent_to:
                    first.equivalent_to.append(other)
            return

        if isinstance(ctx, P.DifferentIndividualsAxiomContext):
            # AllDifferent, not a chain of pairwise inequalities: `x ≠ y ≠ z` says
            # all three differ, which pairwise links would also say but in three
            # axioms rather than one.
            individuals = [self.individual_for(n.getText()) for n in ctx.name()]
            AllDifferent(individuals)
            return

        if isinstance(ctx, P.ClassAssertionAxiomContext):
            self._class_assertion(ctx)
            return

        if isinstance(ctx, P.PrefixedClassAssertionAxiomContext):
            # `a:C` arrives as one token, indistinguishable from a prefixed name.
            # A lone prefixed name has never been a statement, so if the prefix is
            # declared this is simply not one; if it is not, the only reading left
            # is the assertion, and that is the textbook spelling.
            text = ctx.PREFIXED_NAME().getText()
            prefix, _, local = text.partition(":")
            if self._is_known_prefix(prefix):
                raise DleSemanticError(
                    "%r on its own is not a statement. %r is a declared prefix, so "
                    "this reads as a name rather than as the assertion %s(%s); put a "
                    "space around the colon if the assertion is what was meant."
                    % (text, prefix + ":", local, prefix))
            self._assert_named_class(prefix, local)
            return

        if isinstance(ctx, P.ObjectAssertionAxiomContext):
            self._require_bare_separator(ctx.PNAME_NS())
            if not self._promote_triple(ctx.name(2), ctx.name(0), ctx.name(1)):
                self._assert_property(ctx.name(2), ctx.name(0), ctx.name(1))
            return

        if isinstance(ctx, P.DataAssertionAxiomContext):
            self._require_bare_separator(ctx.PNAME_NS())
            self._assert_property(ctx.name(1), ctx.name(0),
                                  self._literal_value(ctx.literal()))
            return

        if isinstance(ctx, (P.NegativeObjectAssertionAxiomContext,
                            P.NegativeDataAssertionAxiomContext)):
            self._require_bare_separator(ctx.PNAME_NS())
            is_object = isinstance(ctx, P.NegativeObjectAssertionAxiomContext)
            target = (ctx.name(1) if is_object else self._literal_value(ctx.literal()))
            self._negative_assertion(
                ctx.name(2) if is_object else ctx.name(1), ctx.name(0), target, is_object)
            return

        if isinstance(ctx, P.SubClassAxiomContext):
            self._subclass_axiom(ctx.classExpr(0), ctx.classExpr(1))
            return

        if isinstance(ctx, P.EquivAxiomContext):
            # `A ≡ B ≡ C` is one axiom over all three. Only the first two were
            # read before, so every operand past the second was dropped in
            # silence. owl:equivalentClass is symmetric and transitive, so
            # relating the rest to the first says all of it.
            operands = ctx.classExpr()
            for right in operands[1:]:
                self._equivalence_axiom(operands[0], right)
            return

        self.warnings.append("unhandled axiom form: %s" % type(ctx).__name__)

    def _cardinality_axiom(self, ctx):
        """``≤1 p.⊤`` and friends: a bare cardinality bound on a property."""
        symbol = ctx.cardSymbol().getText()
        number = int(ctx.NUMBER().getText())
        prop = self._property_expr(ctx.propertyExpr())
        filler_is_top = scanner._single_bare_name(ctx.classExpr()) is None and _is_top(
            ctx.classExpr()
        )

        if symbol == "≤" and number == 1 and filler_is_top:
            if FunctionalProperty not in prop.is_a:
                prop.is_a.append(FunctionalProperty)
            return

        # Anything else is a global bound: ⊤ ⊑ (≥n p.C)
        restriction = self._restriction(
            symbol, number, prop, self._filler_or_none(ctx.classExpr())
        )
        self._add_universal_axiom(restriction)

    def _add_universal_axiom(self, target):
        """Assert ``⊤ ⊑ target``.

        Owlready2's ``GeneralClassAxiom`` requires a blank node on the left, so
        it cannot carry ``owl:Thing``. The axiom is written as the triple OWL
        actually uses — ``owl:Thing rdfs:subClassOf X`` — which every RDF
        consumer understands even though no Owlready2 accessor surfaces it.
        """
        if isinstance(target, Construct):
            if target.ontology is None:
                target._set_ontology(self.onto)
        self.onto._add_obj_triple_spo(
            Thing.storid, self._storid(RDFS_NS + "subClassOf"), target.storid
        )

    def _subclass_axiom(self, left, right):
        left_name = scanner._single_bare_name(left)

        # `p ⊑ owl:topDataProperty` is the kind marker. Pass one has already
        # read it; there is no axiom to build and nothing to warn about, and
        # naming the top property here would materialise OWL's own vocabulary
        # as a class of this document. The reference removes the equivalent
        # axiom after parsing — see removeImplicitKindAxioms — and arrives in
        # the same place: the declaration, and nothing else.
        if self._is_top_property_marker(right):
            if left_name is not None:
                self.entity_for(left_name)
            return

        # r ⊑ r⁻ and r⁻ ⊑ r are symmetry. One property, related to its own
        # inverse: nobody writes a sub-property axiom between a property and
        # itself, and OWL has a dedicated axiom for what it means.
        symmetric = self._own_inverse_shape(left, right)
        if symmetric is not None:
            self._give_characteristic(symmetric, SymmetricProperty)
            return

        # p ⊑ q between two properties is a sub-property axiom, and q may be an
        # inverse: `r ⊑ s⁻` is SubObjectPropertyOf(r, ObjectInverseOf(s)). Only a
        # bare name was handled, so the inverse form fell through to the class
        # path and failed there with a message about annotation properties.
        # The super has to be a property too. Where a property hierarchy ends,
        # its topmost name is subsumed by a class, and reading that as a
        # sub-property axiom gave a property whose base was a class — and the
        # writer then spelled it `⊑ᵣ`, a role inclusion into a class.
        if (left_name and self.kinds.is_property(left_name)
                and self._super_names_a_property(right)):
            super_side = self._property_side(right)
            if super_side is not None and super_side[0] is not None:
                sub = self.entity_for(left_name)
                super_name, inverted = super_side
                if super_name == left_name and not inverted:
                    # `r ⊑ r` says nothing, and Owlready2 refuses it outright:
                    # a class cannot be its own base.
                    return
                sup = self.entity_for(super_name)
                sup = self._inverse(sup) if inverted else sup
                if sup not in sub.is_a:
                    sub.is_a.append(sup)
                return

        # ∃p.⊤ ⊑ C  is p's domain.
        domain_prop = self._domain_shape(left)
        if domain_prop is not None:
            self.entity_for(domain_prop).domain.append(self._class_expr(right))
            return

        # ⊤ ⊑ ∀p.C  is p's range.
        range_prop, range_filler = self._range_shape(left, right)
        if range_prop is not None:
            self.entity_for(range_prop).range.append(self._class_expr_or_range(range_filler))
            return

        # p ⊓ q ⊑ ⊥ makes two properties disjoint.
        disjoint = self._disjoint_property_shape(left, right)
        if disjoint is not None:
            AllDisjoint([self.entity_for(n) for n in disjoint], ontology=self.onto)
            return

        # ∃p.Self ⊑ ⊥ is irreflexivity.
        self_prop = self._self_shape(left, right)
        if self_prop is not None:
            prop = self.entity_for(self_prop)
            if IrreflexiveProperty not in prop.is_a:
                prop.is_a.append(IrreflexiveProperty)
            return

        # ⊤ ⊑ ∃r.Self is reflexivity: everything is related to itself by r.
        if _is_top(left):
            reflexive = self._self_filler_name(right)
            if reflexive is not None:
                self._give_characteristic(reflexive, ReflexiveProperty)
                return

        # ⊤ ⊑ X, once the ∀-range and Self idioms above have been ruled out.
        if _is_top(left):
            self._add_universal_axiom(self._class_expr(right))
            return

        # `T ⊑ rdfs:Literal` says T is a datatype and nothing more. DL cannot
        # state a kind, so the language states it with the one subsumption
        # that is always true of a data range; the entity carries the meaning
        # and the axiom is spent. Before the entity, because `_class_expr`
        # would resolve rdfs:Literal to `str`.
        if left_name and self.kinds.names_datatype(left_name):
            self.entity_for(left_name)
            if scanner._is_rdfs_literal_name(right, self.expand):
                return
            self._datatype_definition(left_name, right)
            return

        # A punned name on the left: the right side says which half is meant. A
        # property there is a role inclusion — `⊑ᵣ` states that outright, and a
        # plain `⊑` still reads as one when the super is unambiguously a role.
        # Anything else is the class subsumption, which is the half the pun
        # exists to carry and which used to be reported and dropped.
        if left_name and left_name in self.kinds.punned and not self._is_role_side(right):
            cls = self.entity_for(left_name, want="class")
            target = self._class_expr(right)
            if target is Thing and cls.is_a == [Thing]:
                return
            if target not in cls.is_a:
                cls.is_a.append(target)
            if Thing in cls.is_a and len(cls.is_a) > 1:
                cls.is_a.remove(Thing)
            return

        target = self._class_expr(right)
        if left_name and self.kinds.is_class(left_name):
            cls = self.entity_for(left_name)
            if target is Thing and cls.is_a == [Thing]:
                return  # `C ⊑ ⊤` is already implied by Owlready2's default
            if target not in cls.is_a:
                cls.is_a.append(target)
            if Thing in cls.is_a and len(cls.is_a) > 1:
                cls.is_a.remove(Thing)
            return

        if left_name is not None and self.kinds.is_property(left_name):
            # The name is a property, and this says something about it in class
            # position — `p ⊑ ⊤` beside `p ⊑ owl:topObjectProperty`, which is
            # what a punned IRI looks like after the reference implementation
            # writes it. Owlready2 maps one IRI to one entity, so there is no
            # class here to subsume, and building a general class axiom over the
            # property raises an error about annotation properties instead.
            if target is Thing:
                # `p \u2291 \u22a4` beside `p \u2291 owl:topObjectProperty` is not a vacuous
                # subsumption that can be dropped in silence: it is the whole of
                # what says the name is also a class. Dropping it loses the pun,
                # and because role classification crosses a pun downward, every
                # name beneath it is then read as a property too \u2014 so one
                # unreported line retypes a hierarchy. The guard here used to
                # exclude exactly the case the comment above describes.
                self.warnings.append(
                    "%s is declared as both a class and a property, which Owlready2 "
                    "cannot represent in one IRI; the class side is dropped, and "
                    "names subsumed by it are read as properties" % left_name)
            else:
                self.warnings.append(
                    "%s is a property, so the subsumption stated about it in class "
                    "position cannot be represented and is dropped" % left_name)
            return

        axiom = GeneralClassAxiom(self._class_expr(left), namespace=self.onto)
        axiom.is_a.append(target)

    def _top_property_kind(self, name):
        """``OBJECT``/``DATA`` if the name is a kind marker, else ``None``."""
        if name is None:
            return None
        iri = self.expand(name)
        if iri == TOP_OBJECT_PROPERTY_IRI:
            return OBJECT
        if iri == TOP_DATA_PROPERTY_IRI:
            return DATA
        return None

    def _is_top_property_marker(self, right):
        """Whether the right of a ``⊑`` is one of the two kind markers."""
        return self._top_property_kind(scanner._single_bare_name(right)) is not None

    def _super_names_a_property(self, right):
        """Whether the right of a `⊑` is a property at all, punned or not.

        Distinct from :meth:`_is_role_side`, which also refuses a punned super
        because `⊑` is then two-valued and `⊑ᵣ` exists to say which was meant.
        Here the question is narrower — can this be a sub-property axiom — and
        a punned name is still a property.
        """
        side = self._property_side(right)
        return (side is not None and side[0] is not None
                and self.kinds.is_property(side[0]))

    def _is_role_side(self, right):
        """Whether the right of a `⊑` names a role rather than a class.

        Only a bare property name or an inverse counts. `⊤` does not, so
        `P ⊑ ⊤` — the class marker for a punned property — reads as the class
        subsumption it is.
        """
        side = self._property_side(right)
        if side is None or side[0] is None:
            return False
        return self.kinds.is_property(side[0]) and side[0] not in self.kinds.punned

    def _role_inclusion(self, sub_expr, super_expr):
        """``p ⊑ᵣ q``, in the one shape Owlready2 has for it.

        `r ⊑ᵣ r⁻` is symmetry, as it is for `⊑`: spelling the operator
        differently does not change which axiom OWL has for a property below its
        own inverse.
        """
        sub_name = scanner._property_name(sub_expr)
        super_name = scanner._property_name(super_expr)
        if sub_name is None or super_name is None:
            return
        # The kind marker again, in the spelling a name that is also a class
        # has to use. Same statement, so it builds no axiom here either — only
        # the declaration the statement amounts to.
        if self._top_property_kind(super_name) is not None:
            self.entity_for(sub_name)
            return
        if (sub_name == super_name
                and scanner._is_inverted(sub_expr) != scanner._is_inverted(super_expr)):
            self._give_characteristic(sub_name, SymmetricProperty)
            return
        if sub_name == super_name and not scanner._is_inverted(super_expr):
            # `r ⊑ᵣ r` says nothing, and Owlready2 refuses a class as its own base.
            return
        sub = self.entity_for(sub_name)
        sup = self.entity_for(super_name)
        if scanner._is_inverted(super_expr):
            sup = self._inverse(sup)
        if sup not in sub.is_a:
            sub.is_a.append(sup)

    def _equivalence_axiom(self, left, right):
        left_name = scanner._single_bare_name(left)
        right_inverse = scanner._single_inverse_name(right)

        # r ≡ r⁻ is symmetry: a property that is its own inverse. Declaring it
        # as its own inverse_property instead would be a different axiom, and
        # Owlready2 would be asked to make a property point at itself.
        if (left_name and right_inverse == left_name
                and self.kinds.is_property(left_name)):
            self._give_characteristic(left_name, SymmetricProperty)
            return

        # contains ≡ locatedIn⁻ — two different properties, an inverse pair.
        if left_name and right_inverse and self.kinds.is_property(left_name):
            prop = self.entity_for(left_name)
            prop.inverse_property = self.entity_for(right_inverse)
            return

        if left_name and self.kinds.is_property(left_name):
            prop = self.entity_for(left_name)
            prop.equivalent_to.append(self._class_expr(right))
            return

        if left_name and self.kinds.names_datatype(left_name):
            self._datatype_definition(left_name, right)
            return

        if left_name and self.kinds.is_class(left_name):
            cls = self.entity_for(left_name)
            cls.equivalent_to.append(self._class_expr(right))
            return

        # A general concept equivalence. Owlready2's GeneralClassAxiom models
        # subsumption only, so this becomes mutual subsumption — the same
        # semantics, expressed twice. Each direction gets freshly built
        # constructs: a construct is an RDF blank node, and Owlready2 refuses to
        # let one be shared between two axioms.
        forward = GeneralClassAxiom(self._class_expr(left), namespace=self.onto)
        forward.is_a.append(self._class_expr(right))
        backward = GeneralClassAxiom(self._class_expr(right), namespace=self.onto)
        backward.is_a.append(self._class_expr(left))

    def _datatype_definition(self, name, right):
        """``A ≡ xsd:string`` — one datatype defined as another.

        Written as the triple rather than through ``equivalent_to``, which
        takes entities: Owlready2 reads ``owl:equivalentClass`` on a datatype
        back as exactly this, but asking its setter to append a Python type
        raises, because the type has no ``equivalent_to`` of its own.
        """
        self.entity_for(name)
        target = scanner._single_bare_name(right)
        if target is None:
            # A facet or an enumeration, which has no IRI to point at. OWL puts
            # a data range there; Owlready2 has no datatype equivalent to hold
            # it, so say so rather than drop it without a word.
            self.warnings.append(
                "%s is defined as %s, which Owlready2 cannot store on a "
                "datatype; the definition is not kept" % (name, right.getText()))
            return
        self._add_object_triple(self.expand(name), OWL_NS + "equivalentClass",
                                self.expand(target))

    # ── axiom shape recognition ──────────────────────────────────────────────

    def _domain_shape(self, left):
        """Role name if ``left`` is a property's domain, else None.

        Two spellings, one meaning. An object property's domain is ``∃p.⊤ ⊑ C``;
        a data property's is ``(≥1 d) ⊑ C``, because ``∃d.⊤`` would put a data
        property where a class expression is expected — ⊤ is the top concept and
        the top data range is rdfs:Literal, a different thing. Only the second
        was unrecognised, so a data property's domain was read as an ordinary
        subsumption of an anonymous cardinality class and the property kept no
        domain at all.
        """
        primary = _unwrap_primary(left)
        if isinstance(primary, (P.SomeValuesFromContext, P.ImplicitSomeValuesFromContext)):
            if _is_top_primary(primary.primary()):
                expr = primary.propertyExpr()
                if isinstance(expr, P.SimplePropertyExprContext):
                    return expr.name().getText()
        # The canonical spelling parenthesises the bound — `(≥1 d) ⊑ C` — so the
        # restriction arrives wrapped in a ParenAtom and has to be unwrapped
        # before it can be recognised.
        while True:
            atom = _unwrap_atom_of(primary)
            if not isinstance(atom, P.ParenAtomContext):
                break
            primary = _unwrap_primary(atom.classExpr())
        if isinstance(primary, P.UnqualifiedCardinalityRestrictionContext):
            if (primary.cardSymbol().getText() == "≥"
                    and primary.NUMBER().getText() == "1"):
                expr = primary.propertyExpr()
                if isinstance(expr, P.SimplePropertyExprContext):
                    return expr.name().getText()
        return None

    def _range_shape(self, left, right):
        """(role name, filler) if the axiom is ``⊤ ⊑ ∀p.C``, else (None, None)."""
        if not _is_top(left):
            return None, None
        primary = _unwrap_primary(right)
        if isinstance(primary, P.AllValuesFromContext):
            expr = primary.propertyExpr()
            if isinstance(expr, P.SimplePropertyExprContext):
                return expr.name().getText(), primary.primary()
        return None, None

    def _disjoint_property_shape(self, left, right):
        """Property names if the axiom is ``p ⊓ q ⊑ ⊥``, else None."""
        if not _is_bottom(right):
            return None
        if not isinstance(left, P.IntersectionWrapContext):
            return None
        names = _intersection_bare_names(left.intersectionExpr())
        if names and all(self.kinds.is_property(n) for n in names):
            return names
        return None

    def _give_characteristic(self, property_name, characteristic):
        """Record a role characteristic recognised from an idiom."""
        prop = self.entity_for(property_name)
        if characteristic not in prop.is_a:
            prop.is_a.append(characteristic)

    def _own_inverse_shape(self, left, right):
        """Role name if the axiom relates one property to its own inverse.

        ``r ⊑ r⁻`` and ``r⁻ ⊑ r`` both say every pair in r has its converse in r
        too, which is symmetry. Two *different* properties related this way is an
        ordinary sub-property axiom and is left alone.
        """
        first = self._property_side(left)
        second = self._property_side(right)
        if first is None or second is None:
            return None
        name, inverted = first
        other, other_inverted = second
        if name is None or name != other:
            return None
        if inverted == other_inverted:
            return None  # r ⊑ r, which says nothing
        if not self.kinds.is_property(name):
            return None
        return name

    def _property_side(self, ctx):
        """``(name, inverted)`` if ``ctx`` is one property, else None.

        The two spellings arrive by different routes: ``r`` reaches the class
        grammar as a plain name atom and ``r⁻`` as an InversePropertyAtom, which
        carries one ⁻ of its own over whatever its inner expression carries.
        """
        name = scanner._single_bare_name(ctx)
        if name is not None:
            return name, False
        atom = _unwrap_atom_of(_unwrap_primary(ctx))
        if isinstance(atom, P.InversePropertyAtomContext):
            inner = atom.propertyExpr()
            return scanner._property_name(inner), not scanner._is_inverted(inner)
        return None

    def _self_filler_name(self, ctx):
        """Role name if ``ctx`` is exactly ``∃r.Self``, else None."""
        primary = _unwrap_primary(ctx)
        if isinstance(primary, (P.SomeValuesFromContext, P.ImplicitSomeValuesFromContext)):
            inner = _unwrap_atom_of(primary.primary())
            if isinstance(inner, P.SelfAtomContext):
                return scanner._property_name(primary.propertyExpr())
        return None

    def _self_shape(self, left, right):
        """Role name if the axiom is ``∃p.Self ⊑ ⊥``, else None."""
        if not _is_bottom(right):
            return None
        primary = _unwrap_primary(left)
        if isinstance(primary, (P.SomeValuesFromContext, P.ImplicitSomeValuesFromContext)):
            inner = _unwrap_atom_of(primary.primary())
            if isinstance(inner, P.SelfAtomContext):
                expr = primary.propertyExpr()
                if isinstance(expr, P.SimplePropertyExprContext):
                    return expr.name().getText()
        return None

    # ── expressions ──────────────────────────────────────────────────────────

    def _chain(self, ctx):
        return [self._property_expr(e) for e in ctx.propertyExpr()]

    def _property_expr(self, ctx):
        """``r``, ``r⁻``, ``(r⁻)``, ``(r)⁻``, ``r⁻⁻``.

        Parentheses group and carry no meaning of their own, and ⁻ is a postfix
        operator over whatever precedes it rather than over a name, so the shape
        is recursive. A doubled ⁻ cancels: that is handled in ``_inverse`` rather
        than here, because the cancellation is a property of the expression being
        built, not of the syntax.
        """
        if isinstance(ctx, P.ParenPropertyExprContext):
            return self._property_expr(ctx.propertyExpr())
        if isinstance(ctx, P.InversePropertyExprContext):
            return self._inverse(self._property_expr(ctx.propertyExpr()))
        return self.entity_for(ctx.name().getText())

    def _inverse(self, prop):
        """``p⁻`` as an Owlready2 property expression.

        ``Inverse`` collapses to the named inverse when the document declared
        one, so ``locatedIn⁻`` becomes ``contains`` rather than an anonymous
        construct. Anonymous inverses get their blank node assigned eagerly:
        ``PropertyChain`` serialises its members through ``_set_list``, which
        needs a storid already in place, and Owlready2 only assigns one when the
        construct is attached to an ontology.
        """
        # r⁻⁻ is r. Owlready2's Inverse does not fold this, so an unfolded double
        # inverse would reach the store as a nested construct that no reader —
        # including this one — puts back as the plain property.
        if isinstance(prop, Inverse):
            return prop.property
        inverse = Inverse(prop)
        if isinstance(inverse, Construct) and inverse.storid is None:
            inverse.storid = self.onto.world.new_blank_node()
            # The storid alone is an empty node. Without the owl:inverseOf triple
            # describing it, anything that reads the construct back — a key list,
            # for one — finds nothing there and yields None.
            inverse._create_triples(self.onto)
        return inverse

    def _class_expr(self, ctx):
        if ctx is None:
            return Thing
        if isinstance(ctx, P.UnionOfContext):
            return Or_of([self._class_expr(ctx.classExpr()),
                          self._class_expr(ctx.intersectionExpr())])
        if isinstance(ctx, P.IntersectionWrapContext):
            return self._class_expr(ctx.intersectionExpr())
        if isinstance(ctx, P.IntersectionOfContext):
            return And_of([self._class_expr(ctx.intersectionExpr()),
                           self._class_expr(ctx.primary())])
        if isinstance(ctx, P.PrimaryWrapContext):
            return self._class_expr(ctx.primary())
        return self._primary(ctx)

    def _class_expr_or_range(self, ctx):
        """Like :meth:`_class_expr` but tolerates a bare data range."""
        return self._class_expr(ctx)

    def _primary(self, ctx):
        if isinstance(ctx, P.ComplementContext):
            return Not(self._primary(ctx.primary()))

        if isinstance(ctx, (P.MultiRoleSomeValuesFromContext,
                            P.MultiRoleAllValuesFromContext)):
            return self._multi_role(ctx)

        if isinstance(ctx, (P.SomeValuesFromContext, P.ImplicitSomeValuesFromContext)):
            filler = ctx.primary()
            predicate = self._predicate_filler(ctx.propertyExpr(), filler)
            if predicate is not None:
                return self._predicate_class("∃", [ctx.propertyExpr()], predicate)
            prop = self._property_expr(ctx.propertyExpr())
            if isinstance(_unwrap_atom_of(filler), P.SelfAtomContext):
                return Restriction(prop, HAS_SELF, None, True)
            if _is_top_primary(filler):
                return self._exists_top(prop, ctx.propertyExpr())
            return Restriction(prop, SOME, None, self._primary(filler))

        if isinstance(ctx, P.AllValuesFromContext):
            filler = ctx.primary()
            predicate = self._predicate_filler(ctx.propertyExpr(), filler)
            if predicate is not None:
                return self._predicate_class("∀", [ctx.propertyExpr()], predicate)
            prop = self._property_expr(ctx.propertyExpr())
            return Restriction(prop, ONLY, None, self._primary(filler))

        if isinstance(ctx, P.CardinalityRestrictionContext):
            return self._restriction(
                ctx.cardSymbol().getText(),
                int(ctx.NUMBER().getText()),
                self._property_expr(ctx.propertyExpr()),
                self._filler_or_none(ctx.primary()),
            )

        if isinstance(ctx, P.UnqualifiedCardinalityRestrictionContext):
            return self._restriction(
                ctx.cardSymbol().getText(),
                int(ctx.NUMBER().getText()),
                self._property_expr(ctx.propertyExpr()),
                None,
            )

        if isinstance(ctx, P.AtomWrapContext):
            return self._atom(ctx.atom())

        return self._atom(ctx)

    def _exists_top(self, prop, property_expr_ctx):
        """``∃p.⊤``: a min-1 bound, which needs no filler for either kind."""
        name = scanner._property_name(property_expr_ctx)
        if self.kinds.is_data_property(name):
            # There is no Owlready2 spelling for the top data range, and
            # `≥1 p` is exactly equivalent.
            return Restriction(prop, MIN, 1, None)
        return Restriction(prop, SOME, None, Thing)

    def _restriction(self, symbol, number, prop, filler):
        """A cardinality restriction. ``filler`` is already built, or None for ⊤."""
        kind = {"≥": MIN, "≤": MAX, "=": EXACTLY}[symbol]
        return Restriction(prop, kind, number, filler)

    def _filler_or_none(self, ctx):
        """A built filler, or None when the filler is ⊤.

        Owlready2 spells an unqualified cardinality restriction with a filler of
        None, which is how ``≥n p.⊤`` is represented.
        """
        if ctx is None or _is_top(ctx):
            return None
        return self._class_expr(ctx)

    def _multi_role(self, ctx):
        quantifier = "∃" if isinstance(ctx, P.MultiRoleSomeValuesFromContext) else "∀"
        return self._predicate_class(
            quantifier, ctx.propertyExpr(), _predicate_ref_name(ctx.predicateRef()))

    def _predicate_filler(self, property_expr_ctx, filler):
        """The predicate name if this restriction's filler is a predicate.

        Mirrors ``isPredicateName`` in the Java implementation: a declared
        predicate always wins; a data property's filler is otherwise a data
        range; and an unrecognised lowercase-initial bare name is taken to be a
        predicate by convention.
        """
        atom = _unwrap_atom_of(filler)
        if not isinstance(atom, P.NameAtomContext):
            return None
        name = atom.getText()
        if name in self.kinds.predicates:
            return name

        role = scanner._property_name(property_expr_ctx)
        if self.kinds.is_data_property(role):
            return None
        if self.kinds.is_property(name) or is_datatype_name(name) or ":" in name:
            return None
        if name in self.kinds.class_names:
            return None
        return name if name[:1].islower() else None

    def _predicate_class(self, quantifier, role_ctxs, predicate):
        """A predicate restriction, encoded as a synthetic class.

        OWL has no vocabulary for ``∃r₁,r₂.pred``, so DLe represents one as a
        named class in the ``dle:`` namespace whose ``rdfs:label`` is the
        original expression. The IRI embeds a hash computed exactly as the Java
        implementation computes it, so both mint the *same* class for the same
        expression and the encoding survives a round-trip through either.
        """
        roles = [e.getText() for e in role_ctxs]
        expr = "%s%s.%s" % (quantifier, ",".join(roles), predicate)
        iri = synthetic_class_iri(quantifier, expr, predicate)

        existing = self.world[iri]
        if existing is not None and isinstance(existing, type):
            return existing

        cls = self._new_entity(iri, Thing)
        self._add_data_triple(iri, LABEL_IRI, expr)
        for ctx in role_ctxs:
            self.entity_for(scanner._property_name(ctx))
        return cls

    def _atom(self, ctx):
        if isinstance(ctx, P.TopAtomContext):
            return Thing
        if isinstance(ctx, P.BottomAtomContext):
            return Nothing
        if isinstance(ctx, P.EmptyAtomContext):
            return Nothing
        if isinstance(ctx, P.SelfAtomContext):
            raise DleSemanticError("Self is only valid as a restriction filler")
        if isinstance(ctx, P.NameAtomContext):
            return self._name_atom(ctx.getText())
        if isinstance(ctx, P.InversePropertyAtomContext):
            return self._inverse(self._property_expr(ctx.propertyExpr()))
        if isinstance(ctx, P.ParenAtomContext):
            return self._class_expr(ctx.classExpr())
        if isinstance(ctx, P.OneOfAtomContext):
            return self._one_of(ctx.oneOfList())
        if isinstance(ctx, P.RestrictedDatatypeAtomContext):
            return self._restricted_datatype(ctx)
        if isinstance(ctx, P.DataRangeAtomContext):
            return self._datatype_restriction(ctx.datatypeRestriction())
        raise DleSemanticError("unsupported atom: %s" % type(ctx).__name__)

    def _name_atom(self, name):
        if is_datatype_name(name):
            return self.datatype_for(name)
        iri = self.expand(name)
        if iri == OWL_NS + "Thing":
            return Thing
        if iri == OWL_NS + "Nothing":
            return Nothing
        return self.entity_for(name, want="class")

    def _annotation_string(self, ctx):
        """An ``annotationString`` as a Python value: ``"x"``, ``"x"@en``, ``"x"^^t``."""
        return self._string_value(ctx.STRING().getText(), ctx.name())

    def _string_value(self, token_text, type_ctx=None):
        """A STRING token as a Python value, honouring ``@lang`` and ``^^type``.

        A language tag becomes Owlready2's ``locstr``, which is a ``str`` carrying
        ``.lang`` and serialises back with the tag intact. A datatype is applied
        when Owlready2 has a Python type for it; when it does not, the text is
        kept and a warning raised, because a silently dropped datatype turns
        ``"3"^^xsd:token`` into an ordinary string with nothing to show for it.

        A tag and a datatype cannot both apply: RDF gives a tagged literal the
        type rdf:langString, so the grammar's ``^^`` is redundant there and the
        tag wins.
        """
        quoted, lang = _split_tagged(token_text)
        value = _unquote(quoted)
        if lang is not None:
            return locstr(value, lang)
        if type_ctx is None:
            return value
        name = type_ctx.getText()
        iri = self.expand(name)
        # Owlready2's own parser, the one its RDF reader uses, so that the value
        # built here is the value Owlready2 would build from the same literal in
        # OWL/XML. A table of our own was wrong in both directions: it had no
        # entry for xsd:int, which Owlready2 reads as int, and it would have
        # invented conversions Owlready2 does not make.
        abbrev = owlready2.base._universal_iri_2_abbrev.get(iri)
        parser = owlready2.base._universal_abbrev_2_datatype_parser.get(abbrev)
        # The table's values are (python_type, parser) pairs for some datatypes
        # and a bare callable for others. It is the parser that is wanted, not
        # the type: for xsd:boolean the pair is (bool, _bool_parser), and calling
        # bool on the lexical form reads "false" as True.
        if isinstance(parser, tuple):
            parser = parser[1]
        if parser is None:
            self.warnings.append(
                "Owlready2 has no parser for datatype %s; %r kept as a string"
                % (name, value))
            return value
        try:
            return parser(value)
        except (TypeError, ValueError) as exc:
            self.warnings.append(
                "%r is not a valid %s (%s); kept as a string" % (value, name, exc))
            return value

    def _literal_value(self, ctx):
        if isinstance(ctx, P.StringLiteralContext):
            return self._string_value(ctx.STRING().getText(), ctx.name())
        if isinstance(ctx, P.NumberLiteralContext):
            return _number(ctx.NUMBER().getText())
        if isinstance(ctx, P.BoolLiteralContext):
            return ctx.BOOL().getText() == "true"
        raise DleSemanticError("unsupported literal: %s" % type(ctx).__name__)

    def _one_of(self, ctx):
        elements = []
        for elem in ctx.oneOfElem():
            if isinstance(elem, P.IndividualElemContext):
                elements.append(self.individual_for(elem.name().getText()))
            else:
                elements.append(self._literal_value(elem.literal()))
        return OneOf(elements)

    def _restricted_datatype(self, ctx):
        """``xsd:integer[≥0 ⊓ <10]``, ``xsd:string[minLength 3]``, or both at once.

        One bracket carries every facet, and the two spellings may be mixed inside
        it: a comparison facet is written with its symbol, anything else with its
        keyword. They used to be separate shapes with separate brackets, which is
        why the legacy ``[datatypeRestriction]`` form is still read below.
        """
        base = self.datatype_for(ctx.name().getText())
        kwargs = {}
        for item in ctx.facetItem():
            if isinstance(item, P.ComparisonFacetContext):
                symbol = item.getChild(0).getText()
                kwargs[_COMPACT_FACET_KWARG[symbol]] = _number(item.NUMBER().getText())
                continue
            keyword = item.name().getText()
            kwarg = FACET_KEYWORDS.get(keyword)
            if kwarg is None:
                self.warnings.append("unknown datatype facet %r; ignored" % keyword)
                continue
            kwargs[kwarg] = self._literal_value(item.literal())
        return ConstrainedDatatype(base, **kwargs)

    def _datatype_restriction(self, ctx):
        """``[xsd:string ⊓ [matches "…"]]`` — keyword facets."""
        base = self.datatype_for(ctx.name().getText())
        kwargs = {}
        for facet in ctx.facet():
            keyword = facet.name().getText()
            kwarg = FACET_KEYWORDS.get(keyword)
            if kwarg is None:
                self.warnings.append("unknown datatype facet %r; ignored" % keyword)
                continue
            kwargs[kwarg] = self._literal_value(facet.literal())
        return ConstrainedDatatype(base, **kwargs)

    # ── deferred axioms ──────────────────────────────────────────────────────

    # ── assertions ───────────────────────────────────────────────────────────

    def _require_bare_separator(self, separator):
        """The ``:`` of an assertion must be bare, not a prefix.

        ``a ex: C`` is not an assertion with an odd separator; the colon here
        separates the parts of the statement and is no part of a name.
        """
        text = separator.getText()
        if text != ":":
            raise DleSemanticError(
                "%r is not the separator of an assertion; write a bare ':'. The colon "
                "here separates the parts of the statement and is not part of a name."
                % text)

    def _class_assertion(self, ctx):
        """``a : C`` — but two readings exist when it was written without spaces.

        ``ex:a:C`` is either the individual ``ex:a`` of class ``C``, or the
        individual ``ex`` of class ``a:C``. Which one depends on the prefixes the
        document declares, and they are all known by now: the grammar puts every
        prefix declaration before every statement. The second reading only exists
        when the class side is a single bare name — there is nothing to move the
        first name's local part onto otherwise.
        """
        self._require_bare_separator(ctx.PNAME_NS())
        first = ctx.name().getText()
        lone_class = scanner._single_bare_name(ctx.classExpr())
        second = lone_class if lone_class is not None else ctx.classExpr().getText()
        spaced = not (_adjacent(ctx.name().stop, ctx.PNAME_NS().symbol)
                      and _adjacent(ctx.PNAME_NS().symbol, ctx.classExpr().start))
        colon = first.find(":")
        reading_b = (not spaced and colon > 0 and ":" not in second
                     and lone_class is not None)
        if reading_b:
            a_valid = self._is_known_prefix(first[:colon])
            b_prefix = first[colon + 1:]
            b_valid = self._is_known_prefix(b_prefix)
            if a_valid and b_valid:
                raise DleSemanticError(
                    "%r is ambiguous: both %r and %r are declared prefixes, so this is "
                    "either the individual %s of class %s, or the individual %s of class "
                    "%s. Put a space around the colon to say which."
                    % (first + ":" + second, first[:colon] + ":", b_prefix + ":",
                       first, second, first[:colon], b_prefix + ":" + second))
            if b_valid:
                # The individual is the part before the colon, in the default namespace.
                self._assert_named_class(first[:colon], b_prefix + ":" + second)
                return
        if lone_class is not None:
            # `T : rdfs:Datatype` and its kin say what the name *is*, not what it
            # belongs to. `_triple_type` already draws that line for the
            # `(T, rdfs:Datatype) : rdf:type` spelling, and this is the same
            # statement written compactly, so it goes to the same place.
            self._triple_type(first, second)
            return
        # A complex class expression on the right: the individual belongs to it.
        individual = self.individual_for(first)
        if not isinstance(individual, owlready2.Thing):
            self.warnings.append(
                "%s is already not an individual, so the class assertion on it "
                "cannot be represented and is dropped" % first)
            return
        individual.is_a.append(self._class_expr(ctx.classExpr()))

    def _promote_triple(self, predicate_ctx, subject_ctx, object_ctx):
        """Build the axiom a recognised predicate names, rather than a triple.

        Shared by the two spellings, ``(a, b) : p`` and ``p(a, b)``, which mean
        the same thing and must not come apart. Returns False for a predicate
        that is not one of these, leaving it an ordinary assertion.
        """
        predicate = TRIPLE_PREDICATES_BY_IRI.get(
            scanner._triple_predicate_iri(predicate_ctx.getText(), self._expand_or_none))
        if predicate is None:
            return False
        subject, obj = subject_ctx.getText(), object_ctx.getText()
        getattr(self, "_triple_" + predicate)(subject, obj)
        return True

    # Each of these is the one line DLe already has for the axiom, reached
    # through the triple spelling instead. Named for the predicate so the table
    # in vocab.py and the code here cannot drift apart unnoticed.

    def _triple_subClassOf(self, subject, obj):
        cls = self.entity_for(subject)
        parent = self.entity_for(obj)
        if parent not in cls.is_a:
            cls.is_a.append(parent)
        if Thing in cls.is_a and len(cls.is_a) > 1:
            cls.is_a.remove(Thing)

    _triple_subPropertyOf = _triple_subClassOf

    def _triple_domain(self, subject, obj):
        self.entity_for(subject).domain.append(self.entity_for(obj))

    def _triple_range(self, subject, obj):
        prop = self.entity_for(subject)
        if isinstance(prop, owlready2.DataPropertyClass):
            prop.range.append(self.datatype_for(obj))
        else:
            prop.range.append(self.entity_for(obj))

    def _triple_type(self, subject, obj):
        if self.expand(obj) == OWL_NS + "NamedIndividual":
            # The one metaclass whose kind is not a class or a property.
            self.individual_for(subject)
            return
        if self.expand(obj) in TRIPLE_METACLASSES:
            # `(X, owl:Class) : rdf:type` says what X is, not that it belongs to
            # something. Declaring it is what the scan already decided; naming
            # the entity is enough to create it.
            self.entity_for(subject)
            return
        self._assert_named_class(subject, obj)

    def _triple_equivalentClass(self, subject, obj):
        self.entity_for(subject).equivalent_to.append(self.entity_for(obj))

    _triple_equivalentProperty = _triple_equivalentClass

    def _triple_inverseOf(self, subject, obj):
        self.entity_for(subject).inverse_property = self.entity_for(obj)

    def _triple_disjointWith(self, subject, obj):
        AllDisjoint([self.entity_for(subject), self.entity_for(obj)], ontology=self.onto)

    def _triple_sameAs(self, subject, obj):
        first = self.individual_for(subject)
        other = self.individual_for(obj)
        if other not in first.equivalent_to:
            first.equivalent_to.append(other)

    def _triple_differentFrom(self, subject, obj):
        AllDifferent([self.individual_for(subject), self.individual_for(obj)])

    def _assert_named_class(self, individual_name, class_name):
        """``C(a)`` where C is named rather than an expression."""
        if is_datatype_name(class_name):
            raise DleSemanticError(
                "expected a class expression here, but found the datatype %s"
                % class_name)
        individual = self.individual_for(individual_name)
        if not isinstance(individual, owlready2.Thing):
            # The name is already a class or a property here. Appending to its
            # `is_a` would make this a subsumption — `Person ⊑ ComponentType`
            # where the document said `ComponentType(Person)` — which is a
            # different axiom, not a lossy version of the right one. The
            # assertion is dropped and said to be dropped.
            self.warnings.append(
                "%s is already not an individual, so the assertion %s(%s) cannot be "
                "represented and is dropped" % (individual_name, class_name,
                                                individual_name))
            return
        cls = self.entity_for(class_name)
        if cls not in individual.is_a:
            individual.is_a.append(cls)

    def _assert_property(self, prop_ctx, subject_ctx, value):
        """``(a,b) : r`` and ``(a,"x") : d``.

        Through Owlready2's own attribute machinery rather than by writing
        triples, so that the assertion is visible to ``a.r`` as well as to the
        quadstore. A raw triple would be invisible until the world was reloaded.
        """
        prop = self.entity_for(prop_ctx.getText())
        subject = self.individual_for(subject_ctx.getText())
        if not isinstance(subject, owlready2.Thing):
            # The subject name is already a class or a property. Owlready2 maps
            # one IRI to one entity, so there is no individual to assert about,
            # and setting an attribute on the class would say something else.
            self.warnings.append(
                "%s is already not an individual, so the assertion about it "
                "cannot be represented and is dropped" % subject_ctx.getText())
            return
        if isinstance(value, P.NameContext):
            value = self.individual_for(value.getText())
        name = getattr(prop, "python_name", None) or prop.name
        current = getattr(subject, name, None)
        if isinstance(current, list):
            current.append(value)
        else:
            # A functional property holds one value rather than a list, so there
            # is nothing to append to — Owlready2 returns the value itself, or
            # None when there is not one yet. A second assertion therefore
            # replaces the first, where OWL would keep both and let a reasoner
            # conclude the two values are equal. Say so rather than lose one
            # quietly.
            if current is not None and current != value:
                self.warnings.append(
                    "%s is functional and already has the value %r, so %r replaces "
                    "it; Owlready2 holds one value where OWL would keep both"
                    % (prop.name, current, value))
            setattr(subject, name, value)

    def _negative_assertion(self, prop_ctx, subject_ctx, target, is_object):
        """``¬(a,b) : r`` — OWL's reified negative assertion, written as raw RDF.

        Owlready2 has no model for these, so they go in as triples, which is the
        same course addle already takes for ``owl:hasKey``: the quadstore keeps
        them, every other serialiser sees them, and no Owlready2 accessor
        exposes them.
        """
        subject = self.individual_for(subject_ctx.getText())
        prop = self.entity_for(prop_ctx.getText())
        bnode = self.world.new_blank_node()
        self.onto._add_obj_triple_spo(
            bnode, self._storid(RDF_NS + "type"),
            self._storid(OWL_NS + "NegativePropertyAssertion"))
        self.onto._add_obj_triple_spo(
            bnode, self._storid(OWL_NS + "sourceIndividual"), subject.storid)
        self.onto._add_obj_triple_spo(
            bnode, self._storid(OWL_NS + "assertionProperty"), prop.storid)
        if is_object:
            self.onto._add_obj_triple_spo(
                bnode, self._storid(OWL_NS + "targetIndividual"),
                self.individual_for(target.getText()).storid)
        else:
            obj, datatype = self.onto._to_rdf(target)
            self.onto._add_data_triple_spod(
                bnode, self._storid(OWL_NS + "targetValue"), obj, datatype)

    def _ofn_has_key(self, ctx):
        """``HasKey(C (r) (d))`` — a key in OWL functional syntax.

        Object properties first, then data properties, either group possibly
        empty. Unlike ``C ⊑ key(...)``, which carries one flat list and leaves
        the kinds to be inferred, this form states the split itself, so it is
        taken at its word.
        """
        name = scanner._single_bare_name(ctx.classExpr())
        if name is None:
            self.warnings.append("HasKey on a complex class expression is not supported")
            return
        keys = [self._property_expr(expr) for expr in ctx.propertyExpr()]
        self._key_axioms.append((self.entity_for(name), keys))

    def _apply_key_axioms(self):
        """Write ``owl:hasKey`` triples directly.

        Owlready2 has no model for key axioms, so they are written as raw RDF.
        That keeps them in the quadstore — reasoners and other serialisers see
        them — even though no Owlready2 accessor exposes them.
        """
        if not self._key_axioms:
            return
        has_key = self._storid(OWL_NS + "hasKey")
        for cls, keys in self._key_axioms:
            bnode = self.world.new_blank_node()
            self.onto._set_list(bnode, keys)
            self.onto._add_obj_triple_spo(cls.storid, has_key, bnode)


# ── helpers ──────────────────────────────────────────────────────────────────

_COMPACT_FACET_KWARG = {
    "≥": "min_inclusive",
    "≤": "max_inclusive",
    ">": "min_exclusive",
    "<": "max_exclusive",
}


def Or_of(parts):
    """``Or`` that flattens nested unions, so ``a ⊔ b ⊔ c`` is one construct."""
    flat = []
    for part in parts:
        if isinstance(part, owlready2.Or):
            flat.extend(part.Classes)
        else:
            flat.append(part)
    return owlready2.Or(flat)


def And_of(parts):
    """``And`` that flattens nested intersections."""
    flat = []
    for part in parts:
        if isinstance(part, owlready2.And):
            flat.extend(part.Classes)
        else:
            flat.append(part)
    return owlready2.And(flat)


def _strip_angle(text):
    return text[1:-1] if text.startswith("<") else text


def _adjacent(left, right):
    """Whether two tokens touch, with no space between them."""
    return left.stop + 1 == right.start


def _predicate_ref_name(ctx):
    """The name inside a ``predicateRef``, which may be parenthesised to any depth.

    ``∃r₁,r₂.(pred)`` and ``∃r₁,r₂.pred`` name the same predicate; the parentheses
    exist because generators emit them, not because they mean anything.
    """
    while ctx.name() is None:
        ctx = ctx.predicateRef()
    return ctx.name().getText()


def _split_tagged(token_text):
    """Separate a STRING token into its quoted part and its language tag.

    The tag is part of the token — ``"Hanzi"@zh-Hant`` lexes as one STRING — so
    it has to come off before the escapes are undone, or the ``@`` would be read
    as content. The closing quote is the last one in the token, which is exact
    rather than approximate: the token rule admits no unescaped quote inside.
    """
    end = token_text.rindex('"')
    tail = token_text[end + 1:]
    return token_text[:end + 1], (tail[1:] if tail.startswith("@") else None)


def _unquote(text):
    """Undo the grammar's STRING token quoting and escapes."""
    body = text[1:-1]
    out = []
    i = 0
    while i < len(body):
        ch = body[i]
        if ch == "\\" and i + 1 < len(body):
            nxt = body[i + 1]
            out.append({"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\"}.get(nxt, nxt))
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _definition_body(text):
    """The part of a ``≝`` line after the operator."""
    return text[1:].strip()


def _number(text):
    return float(text) if "." in text else int(text)




def _unwrap_primary(ctx):
    """The single ``primary`` inside a class expression, or None."""
    if not isinstance(ctx, P.IntersectionWrapContext):
        return None
    inter = ctx.intersectionExpr()
    if not isinstance(inter, P.PrimaryWrapContext):
        return None
    return inter.primary()


def _unwrap_atom_of(primary):
    return primary.atom() if isinstance(primary, P.AtomWrapContext) else None


def _is_top(ctx):
    return isinstance(_unwrap_atom_of(_unwrap_primary(ctx) or ctx), P.TopAtomContext)


def _is_bottom(ctx):
    return isinstance(_unwrap_atom_of(_unwrap_primary(ctx) or ctx), P.BottomAtomContext)


def _is_top_primary(primary):
    return isinstance(_unwrap_atom_of(primary), P.TopAtomContext)


def _intersection_bare_names(ctx):
    """Bare names of an intersection, or None if any operand is compound."""
    names = []
    while isinstance(ctx, P.IntersectionOfContext):
        atom = _unwrap_atom_of(ctx.primary())
        if not isinstance(atom, P.NameAtomContext):
            return None
        names.insert(0, atom.getText())
        ctx = ctx.intersectionExpr()
    if isinstance(ctx, P.PrimaryWrapContext):
        atom = _unwrap_atom_of(ctx.primary())
        if not isinstance(atom, P.NameAtomContext):
            return None
        names.insert(0, atom.getText())
        return names if len(names) > 1 else None
    return None


class _CommentIndex:
    """Locates ``#`` comment tokens relative to statements.

    DLe comments are on ANTLR's hidden channel, so they never appear in the
    tree. They are recovered here and attached to whatever the following
    statement is about, which is what lets the writer put them back.
    """

    def __init__(self, tokens):
        self.tokens = tokens
        self._consumed = set()
        self._header_end = self._find_header_end()

    def _find_header_end(self):
        """Index just past the leading comment block, which is the file header."""
        tokens = self.tokens.tokens
        end = 0
        for i, token in enumerate(tokens):
            if token.channel == DLESyntaxLexer.HIDDEN:
                end = i + 1
            elif token.type != Token.EOF and token.text.strip():
                break
        return end

    def leading(self, statement):
        start = statement.start.tokenIndex
        hidden = self.tokens.getHiddenTokensToLeft(start, DLESyntaxLexer.HIDDEN) or []
        out = []
        for token in hidden:
            if token.tokenIndex < self._header_end or token.tokenIndex in self._consumed:
                continue
            self._consumed.add(token.tokenIndex)
            out.append(_comment_body(token.text))
        return out

    def trailing(self, statement):
        stop = statement.stop.tokenIndex
        hidden = self.tokens.getHiddenTokensToRight(stop, DLESyntaxLexer.HIDDEN) or []
        for token in hidden:
            if token.line != statement.stop.line or token.tokenIndex in self._consumed:
                continue
            self._consumed.add(token.tokenIndex)
            return _comment_body(token.text)
        return None


def _comment_body(text):
    """A comment's text with only its leading ``#`` removed.

    Only one ``#`` comes off, so rule-off lines like ``########`` survive the
    round-trip instead of collapsing to an empty comment.
    """
    return text[1:].rstrip() if text.startswith("#") else text.rstrip()
