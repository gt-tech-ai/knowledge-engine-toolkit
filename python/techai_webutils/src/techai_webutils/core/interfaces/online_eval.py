"""Online evaluation contracts: a sampled live answer's grade and where it is recorded.

``EvalSamplingProxy`` (``clients/decorators/eval_sampling.py``) grades a fraction of live
answers after the caller already has them. ``OnlineEvalCapture`` is what the composition
root's capture callable extracts from one call. ``OnlineEvalSample`` is what leaves the
process, through an ``OnlineEvalSink``. The sample has no field for the prompt, the answer
or the retrieved passages, so content never leaves through it.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING

from techai_webutils.core.errors import AppError, ErrorCode

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from techai_webutils.core.interfaces.dataset import EvalCase
    from techai_webutils.core.interfaces.grader import EvalOutput, GradeResult


@dataclass(frozen=True, slots=True)
class OnlineEvalSample:
    """One graded live answer, scoped to its tenant and carrying no content."""

    org_id: str
    """The organization the answer was served to (required)."""
    workspace_id: str
    """The workspace the query ran in (``""`` when the call had none)."""
    request_id: str
    """The request the answer belongs to (keys the record; ``""`` when unknown)."""
    model: str
    """The model that answered."""
    prompt_version: str
    """The prompt version the answer was generated with."""
    trace_id: str
    """The OTel trace id of the answered request (links the grade to its trace)."""
    grade: GradeResult
    """The grader's verdict on the answer."""

    def __post_init__(self) -> None:
        """Reject a sample with no organization (``INVALID_INPUT``).

        Raises:
            AppError: Online eval sample requires an org_id.

        """
        if not self.org_id:
            raise AppError(
                ErrorCode.INVALID_INPUT, "online eval sample requires an org_id"
            )


@dataclass(frozen=True, slots=True)
class OnlineEvalCapture:
    """What one live call is graded as, and whose it is."""

    case: EvalCase
    """The eval case built from the request (its query and any reference values)."""
    output: EvalOutput
    """What the call produced, with the request's trace id."""
    org_id: str
    """The organization the call served; ``""`` skips the sample."""
    workspace_id: str = ""
    """The workspace the call ran in."""
    request_id: str = ""
    """The request id, when the caller has one."""
    model: str = ""
    """The model that answered."""
    prompt_version: str = ""
    """The prompt version the answer was generated with."""


type SampleCapture = Callable[
    [tuple[object, ...], Mapping[str, object], object], OnlineEvalCapture | None
]
"""Maps a sampled call's positional arguments, keyword arguments and result to what it
is graded as; ``None`` skips the call."""


class OnlineEvalSink(ABC):
    """Records sampled online grades (e.g. to the eval store)."""

    @abstractmethod
    async def record(self, sample: OnlineEvalSample) -> None:
        """Record one sampled grade.

        Args:
            sample: The graded live answer, scoped to its tenant.

        """
