"""The ``EvalSamplingProxy`` under test, with its collaborators mocked at the boundary.

Shared by the proxy's unit tests (``clients_decorators_eval_sampling_test`` and
``clients_decorators_eval_sampling_rate_test``). ``Rig`` builds the proxy around a
workflow, grader, sink, fact publisher and metrics provider, each a ``create_autospec`` of
its real interface, and reads back what the proxy did with them.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar, cast, final
from unittest.mock import AsyncMock, MagicMock, call, create_autospec

from techai_webutils.clients.decorators.eval_sampling import (
    EvalSamplingOptions,
    EvalSamplingProxy,
)
from techai_webutils.core.interfaces.dataset import EvalCase
from techai_webutils.core.interfaces.fact_publisher import FactPublisher
from techai_webutils.core.interfaces.grader import EvalOutput, Grader, GradeResult
from techai_webutils.core.interfaces.metrics import MetricCounter, MetricsProvider
from techai_webutils.core.interfaces.online_eval import (
    OnlineEvalCapture,
    OnlineEvalSample,
    OnlineEvalSink,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from techai_webutils.core.interfaces.online_eval import SampleRateProvider

ANSWER = "New hires get 15 days."
"""What the wrapped workflow answers."""


@final
class Workflow:
    """The shape the proxy wraps: an async ``answer`` and a plain attribute."""

    name: ClassVar[str] = "query"
    """A non-callable attribute the proxy passes through."""

    async def answer(self, query: str) -> str:
        """Answer ``query``.

        Args:
            query: The question.

        Returns:
            The answer.

        Raises:
            NotImplementedError: Always; the proxy under test never calls it.

        """
        raise NotImplementedError(query)


def capture_call(
    args: tuple[object, ...], _kwargs: Mapping[str, object], result: object
) -> OnlineEvalCapture | None:
    """Grade the call's query and answer under an org chosen by the query.

    Query ``skip`` returns ``None``; ``other?`` is org ``o-2``; ``no-org`` has an empty
    org (so the proxy skips it); every other query is org ``o-1``.

    Args:
        args: The proxied call's positional arguments; the first is the query.
        _kwargs: The proxied call's keyword arguments (unused).
        result: The proxied call's answer.

    Returns:
        The capture, or ``None`` to skip.

    """
    query = cast("str", args[0])
    if query == "skip":
        return None
    org = {"other?": "o-2", "no-org": ""}.get(query, "o-1")
    return OnlineEvalCapture(
        case=EvalCase(id="r-1", inputs={"query": query}, expected={}, metadata={}),
        output=EvalOutput(answer=cast("str", result), citations=(), trace_id="t-1"),
        org_id=org,
        workspace_id="w-1",
        request_id="r-1",
        model="m",
        prompt_version="v1",
    )


def make_grade(*, passed: bool) -> GradeResult:
    """Return a grade that passes or fails.

    Args:
        passed: Whether the grade passes.

    Returns:
        The grade.

    """
    return GradeResult("judge", 1.0 if passed else 0.0, passed=passed, rationale="r")


@final
class Rig:
    """The proxy under test with its mocked collaborators."""

    def __init__(
        self,
        *,
        rate: float = 1.0,
        max_inflight: int = 4,
        grade: GradeResult | Exception | None = None,
        rate_provider: SampleRateProvider | None = None,
        draw: float = 0.5,
    ) -> None:
        """Build the proxy over mocked boundaries.

        Args:
            rate: The fixed sample rate (ignored when ``rate_provider`` is set).
            max_inflight: The in-flight cap.
            grade: What the grader returns or raises (a passing grade by default).
            rate_provider: The per-call rate; ``None`` keeps the fixed ``rate``.
            draw: What the injected ``rng`` returns.

        """
        self.inner: MagicMock = cast(
            "MagicMock", create_autospec(Workflow, instance=True)
        )
        self.answer_call: AsyncMock = cast("AsyncMock", self.inner.answer)
        self.answer_call.return_value = ANSWER
        self.inner.name = "query"
        self.grader: MagicMock = cast("MagicMock", create_autospec(Grader, instance=True))
        self.grade_call: AsyncMock = cast("AsyncMock", self.grader.grade)
        outcome = grade if grade is not None else make_grade(passed=True)
        if isinstance(outcome, Exception):
            self.grade_call.side_effect = outcome
        else:
            self.grade_call.return_value = outcome
        self.sink: MagicMock = cast(
            "MagicMock", create_autospec(OnlineEvalSink, instance=True)
        )
        self.facts: MagicMock = cast(
            "MagicMock", create_autospec(FactPublisher, instance=True)
        )
        self.metrics: MagicMock = cast(
            "MagicMock", create_autospec(MetricsProvider, instance=True)
        )
        self.counters: dict[str, MagicMock] = {}
        cast("MagicMock", self.metrics.counter).side_effect = self._counter
        self.proxy: EvalSamplingProxy = EvalSamplingProxy(
            self.inner,
            EvalSamplingOptions(
                grader=cast("Grader", self.grader),
                sink=cast("OnlineEvalSink", self.sink),
                capture=capture_call,
                sample_rate=rate if rate_provider is None else 0.0,
                max_inflight=max_inflight,
                rng=lambda: draw,
                metrics=cast("MetricsProvider", self.metrics),
                facts=cast("FactPublisher", self.facts),
                rate=rate_provider,
            ),
        )

    def _counter(
        self, name: str, _help_text: str, _labels: list[str] | None = None
    ) -> MagicMock:
        """Return one counter mock per metric name, so each series is read apart.

        Args:
            name: The counter's metric name.
            _help_text: The counter's help text (unused).
            _labels: The counter's label names (unused).

        Returns:
            The counter mock registered under ``name``.

        """
        return self.counters.setdefault(
            name, cast("MagicMock", create_autospec(MetricCounter, instance=True))
        )

    @property
    def workflow(self) -> Workflow:
        """The proxy, seen as the workflow it wraps."""
        return cast("Workflow", cast("object", self.proxy))

    async def answer(self, query: str = "pto?") -> str:
        """Call ``answer`` through the proxy.

        Args:
            query: The question to ask.

        Returns:
            The answer.

        """
        return await self.workflow.answer(query)

    def counted(self, outcome: str) -> int:
        """Return how many samples were counted under ``outcome``.

        Args:
            outcome: The sample outcome label to read.

        Returns:
            The number of ``eval_online_samples_total`` increments for ``outcome``.

        """
        counter = self.counters["eval_online_samples_total"]
        calls = cast("list[object]", cast("MagicMock", counter.inc).call_args_list)
        return calls.count(call(outcome=outcome))

    def grades(self) -> list[object]:
        """Return the increments of the per-org grade counter.

        Returns:
            The ``eval_online_grades_total`` ``inc`` calls, in order; ``[]`` when the
            counter was never registered.

        """
        counter = self.counters.get("eval_online_grades_total")
        if counter is None:
            return []
        return cast("list[object]", cast("MagicMock", counter.inc).call_args_list)

    def recorded(self) -> list[OnlineEvalSample]:
        """Return the samples the sink received.

        Returns:
            The recorded samples, in order.

        """
        record = cast("AsyncMock", self.sink.record)
        calls = cast(
            "list[tuple[tuple[OnlineEvalSample], object]]", record.await_args_list
        )
        return [args[0] for args, _ in calls]
