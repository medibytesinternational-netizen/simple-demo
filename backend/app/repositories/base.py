from __future__ import annotations

from ..db import current_tenant_id


def in_this_hospital(model) -> list:
    """The explicit hospital filter for an ORM model: ``[Model.tenant_id == this hospital]``, or nothing on SQLite,
    which has one hospital and no tenant column. Add it to every query with ``.where(*in_this_hospital(Model))``."""
    return [model.tenant_id == current_tenant_id()] if hasattr(model, "tenant_id") else []
