"""Shared mapping-context compatibility helpers for API endpoints.

``mapping_name_candidates`` resolves supplier dictionary names for UI/API
matching regardless of the ID alias a caller used (numeric ``supplier_attribute_values.id``,
string ``supplier_attribute_ids.id``, or ``NULL``).  ``supplier_name_candidates``
does the same for ``source_id`` strings in attribute/value lookups.

Not imported into ``app.imports.attribute_processor`` (enforced by
``tests/test_mapping_attr_compat.py``): the import-time attribute pipeline
must keep its strict supplier-scoped, ID-only resolver semantics.
"""

from app.imports.mapping_domain import mapping_name_candidates as mapping_name_candidates  # noqa: F401


def supplier_name_candidates(source_id):
    """Candidate lookup keys for a mapping ``source_id`` of either type."""
    if source_id is None:
        return (None,)
    out = [str(source_id)]
    s = str(source_id)
    if s.isdigit():
        n = str(int(s))
        if n not in out:
            out.append(n)
    return tuple(out)