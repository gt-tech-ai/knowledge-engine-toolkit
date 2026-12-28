"""The settings combine half: the four constraint operators over pre-resolved entries.

This is not configuration (``techai_webutils.foundation.config.settings`` is). Readers
on the hot path receive entries a resolver already gathered and fold them here exactly
as the Go settings engine (``go/foundation/settings``) does; resolve with provenance and
the edit check are Go-only. Sets fold over strings or numbers alike, in Go's order. A
tighten-only key folds from a ``CombineFloor`` (its registry default, unless a scope
root sets the key), as Go ``CombineFloored`` does.
"""

from techai_webutils.foundation.settings.combine import (
    Combined,
    CombineEntry,
    CombineFloor,
    CombineSpec,
    combine,
)

__all__ = ["CombineEntry", "CombineFloor", "CombineSpec", "Combined", "combine"]
