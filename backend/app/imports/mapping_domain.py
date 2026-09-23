def mapping_name_candidates(
    supplier_attribute_id,
    supplier_attribute_value_id,
    value,
    alias_ids=(),
):
    """Ordered deduplicated candidate keys for one mapping row's source names.

    Used by API endpoints (``app.api.admin.mappings``) that match a saved
    ``supplier_attribute_values`` row against dictionary state keyed by
    either row-ID alias or string ID.  Never used by the import pipeline.
    """
    seen = []
    for raw in (
        supplier_attribute_value_id,
        supplier_attribute_id,
        *tuple(alias_ids),
    ):
        if raw is None:
            continue
        s = str(raw)
        if s and s not in seen:
            seen.append(s)
    if value is not None:
        v = str(value)
        if v and v not in seen:
            seen.append(v)
    return tuple(seen)