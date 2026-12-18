"""The slangGraph resource classes, and the tool owner's ceiling, that the engine's manifests use.

slangGraph decides a call line by line: each line is `CLASS OPERATION OBJECT`, and Cedar is asked
about every line. The engine writes one class block per class of the vocabulary
(`class_declaration`), so the Cedar schema is the same for every call and one policy file can
mention any class. Objects arrive already canonical (`exact_normalizer`), and each carries a
`source` attribute that says who chose it (`tool`, `caller` or `data`), which Cedar policies read
as `resource.source`.

The lines themselves are written per question by the engine (`judge.py`, `session.py`, `loop_executor.py`).
"""

from __future__ import annotations

from collections.abc import Iterable

from langgraph.prebuilt.security import NormalizedObject

from .vocab import VOCAB, Op

#: slangGraph enforcement kind used for the generated classes: the engine's own in-process monitor.
ENFORCED_BY = "framework"
#: Name of the normalizer registered for generated classes. Objects arrive already canonical.
NORMALIZER = "unfurl.exact"
#: Label attribute that carries who chose the object.
SOURCE_ATTR = "source"


def exact_normalizer(value: str) -> NormalizedObject:
    """Accept an object name that the analyzer has already made canonical."""
    return NormalizedObject(value)


def class_declaration(name: str) -> str:
    """The slangGraph `class` block for one resource class of the vocabulary."""
    spec = VOCAB[name]
    return (
        f"class {spec.name} {{\n"
        f"  operations {' '.join(spec.operations)}\n"
        f"  object {spec.object_kind}\n"
        f"  normalizer {NORMALIZER}\n"
        f"  attrs {SOURCE_ATTR}\n"
        f"  enforced_by {ENFORCED_BY}\n"
        f"}}\n"
    )


def owner_ceiling(tool: str, operations: Iterable[Op]) -> str:
    """The tool owner's side of the check: this tool may be called and may use these class operations.

    slangGraph asks two parties about every line: the tool's owner and the
    caller. This generated policy is the owner's answer. It is derived from the
    accesses being granted, so it can never say no; the caller's policy is where
    the decision is made. A reviewed, fixed ceiling per tool would go here later.
    """
    name = _cedar(tool)
    parts = [
        f'permit (principal, action == slangGraph::Action::"call", resource == slangGraph::Tool::"{name}");'
    ]
    for cls, op in sorted({(o.cls, o.op) for o in operations}):
        parts.append(
            f'permit (principal, action == slangGraph::Action::"{cls}::{op}", resource) '
            f'when {{ context.tool == slangGraph::Tool::"{name}" }};'
        )
    return "\n".join(parts) + "\n"


def _cedar(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')
