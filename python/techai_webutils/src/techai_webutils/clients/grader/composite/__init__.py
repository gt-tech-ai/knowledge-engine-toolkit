"""The ``composite`` grader: one verdict from several child graders.

Each child is labelled by its config ``aspect``; the score is their weighted mean and the
pass is the AND of the required children.
"""

from techai_webutils.clients.grader.composite.grader import NAME, CompositeGrader

__all__ = ["NAME", "CompositeGrader"]
