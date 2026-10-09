"""The edit cascade (INTERFACES.md section 21): exact, normalised and fuzzy
matching for the `Edit` tool, an atomic write that keeps the file's line
endings and byte-order mark, and a post-write syntax check with rollback.

    from forge.edit import EditResult, apply
    result = apply(ctx.root, "src/app.py", old_string, new_string, ctx=ctx)

Standard library only; the external checkers run through the context's
`Runner`, so nothing here imports `subprocess`.
"""

from __future__ import annotations

from forge.edit.cascade import FUZZY_MARGIN, FUZZY_MIN, EditResult, Stage, apply

__all__ = ["EditResult", "FUZZY_MARGIN", "FUZZY_MIN", "Stage", "apply"]
