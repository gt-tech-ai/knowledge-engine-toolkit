"""AI-band decorators: span enrichment, audit, accounting, quota gate, usage taps, eval.

The semantic cache's read-through proxy lives with its family, in
``clients.semantic_cache``.
"""

from techai_webutils.clients.decorators.ai_enricher import (
    GEN_AI_OPERATION_CHAT,
    GEN_AI_PROVIDER_BY_CLASS,
    GEN_AI_PROVIDER_UNKNOWN,
    AiSpanEnricher,
)
from techai_webutils.clients.decorators.audit_proxy import AuditEnforcement, AuditProxy
from techai_webutils.clients.decorators.eval_sampling import (
    EvalSamplingOptions,
    EvalSamplingProxy,
    fixed_sample_rate,
)
from techai_webutils.clients.decorators.quota_gate import admit_or_raise
from techai_webutils.clients.decorators.token_accounting import (
    TokenAccountingProxy,
    usage_from_llm,
)
from techai_webutils.clients.decorators.usage_tap import UsageTapProvider, tap_usage

__all__ = [
    "GEN_AI_OPERATION_CHAT",
    "GEN_AI_PROVIDER_BY_CLASS",
    "GEN_AI_PROVIDER_UNKNOWN",
    "AiSpanEnricher",
    "AuditEnforcement",
    "AuditProxy",
    "EvalSamplingOptions",
    "EvalSamplingProxy",
    "TokenAccountingProxy",
    "UsageTapProvider",
    "admit_or_raise",
    "fixed_sample_rate",
    "tap_usage",
    "usage_from_llm",
]
