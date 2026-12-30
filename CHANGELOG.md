# Changelog

All notable changes to this project are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow
[SemVer](https://semver.org/). Go and Python (`techai-webutils`) ship together from one tag.

## [Unreleased]

### Removed

- Pending, and due before this section is released: Python stops reading the previous
  conversation baggage members (`LEGACY_BAGGAGE_*`). Until that change lands they are still
  read.

## [0.0.123] - 2026-12-30

### Added

- Python: `EmailSender.send(..., text_body="")`. The SMTP backend sends a non-empty
  `text_body` as the text/plain alternative, falling back to the fixed HTML-only line
  (`HTML_ONLY_FALLBACK`) only when it is empty; the SES backend adds `Body.Text` beside
  `Body.Html` when it is set; the noop backend accepts and ignores it. Existing callers are
  unchanged. An implementation of the protocol outside this package must accept the new
  keyword.
- Go: `wire.MessageLocale` ("en"), the locale of the `google.rpc.LocalizedMessage` an edge
  attaches to a user-facing error.

### Changed

- Go: `transport/rpc.ToConnectError` sends an error marked user-facing
  (`apperr.DetailUserFacing`, `apperr.UserFacing`) with its own message instead of its
  code's safe message, field or no field, and attaches a `google.rpc.LocalizedMessage`
  (locale "en") with the same text; an empty user-facing message still falls back to the
  safe one. Every other error is sent as before. `clients/rpc/wire.FromError` lifts that
  detail back, when the status carries no `BadRequest` violation, into an `AppError` whose
  message is the detail's and which is marked user-facing, so a proxying service re-sends
  it. `foundation/jsonapi.TransformError` renders it as the JSON:API `detail`.
- Python: each `tiered` classifier teacher job runs in the OpenTelemetry context of the
  request that submitted it, so its log lines carry that request's
  `trace_id` instead of the trace of whichever request started the worker. The timeout and
  failure lines also carry the job's `request_id`.

### Fixed

- Python: a `tiered` teacher reply that parses to no label is no longer counted silently: it
  logs `teacher job failed` at warning with `reason` "reply is not a label"
  (`REPLY_NOT_A_LABEL`), the trigger, the request id and the submitter's trace id, and
  still counts the job `failed`.

### Security

- Go: OpenTelemetry 1.47.0 → 1.48.0 (`otel`, `sdk`, `trace`, `metric`, `log`, the OTLP
  trace exporters) for GHSA-49pp-h3pg-v763, GHSA-fjhj-hvgg-j937 and GHSA-g3pw-h497-xqr9 in
  `otlptracegrpc`, which moves `google.golang.org/grpc` 1.83.2 → 1.85.0 and genproto with
  it. OSV still lists the parent `otlptrace` module for GHSA-fjhj-hvgg-j937
  (CVE-2026-162186) with no fixed version, so a root `osv-scanner.toml` and
  `.trivyignore.fs` exempt it until 2027-01-29.

## [0.0.122] - 2026-12-28

### Added

- Go: `settings.CombineFloored` and `settings.Floor`, and Python: `CombineFloor` and
  `combine(…, floor=…)`. A tighten-only fold starts from the key's registry default unless a
  scope root (per axis, the first node of the path at which the key may be set) stores a value;
  the floor is dropped from `Binding`, so an empty `Binding` with a value means the floor binds.
  A union or a resource-qualified intersection takes no floor (`INVALID_INPUT`).
- Python: `GradeResult.aspect`. A `composite` labels each of its `components` with the child's
  config aspect, on every path (a child that raises, one that leaves the case ungraded, a nested
  composite), so a caller can tell two children of one kind apart without re-reading the config.
  `grader` still names the kind; outside a composite's components `aspect` is empty.
- Python: `AiSpanEnricher` stamps `gen_ai.operation.name` (`chat`) and `gen_ai.provider.name` when
  a model call starts, so a call that raises still carries them, and `gen_ai.response.finish_reasons`
  (a one-item list) when it ends. `GEN_AI_PROVIDER_BY_CLASS`, `GEN_AI_PROVIDER_UNKNOWN` and
  `GEN_AI_OPERATION_CHAT` name the values.
- Go: every `clients/llm` kind stamps the OpenTelemetry GenAI attributes on the client tier's span
  (`gen_ai.operation.name`, `gen_ai.provider.name`, `gen_ai.request.model`, and on success
  `gen_ai.response.model` and `gen_ai.usage.{input,output}_tokens`); `llm.ProviderStub`,
  `ProviderOllama`, `ProviderBedrock` and `OperationChat` name the values. `tracer.Annotate` sets
  attributes on the span active in a context.
- Go: `jsonapi.CheckRoutes(cfg, services...)` compares a server's JSON:API route table with the
  service descriptors it serves and returns one `INTERNAL` error listing every missing, stale,
  extra and duplicate row, and every other service's row colliding with a wanted method and path;
  a composition root passes every service it registers, calls it before `Middleware` and refuses
  to start on it, since a table older than its descriptors passes the new routes' raw bodies
  through.
  `routes.Of(services...)` derives the rows the generator would emit from linked
  descriptors.
- Go: `foundation/openapi/routes`, the annotation reader, classifier and route walk the
  generator, its completeness gate and the route check share. It links only the protobuf
  runtime, so a server that checks its routes does not link the OpenAPI converter or
  `go/format`. `openapi.Role`, `Binding`, `Classify`, `RouteEntry` and `Violation` are now
  aliases of its types, and `BuildRouteTable` and `CheckCompleteness` call its `Build` and
  `CheckCompleteness`; their behavior is unchanged.
- Python: the `llm_judge` `grounded` rubric grades an answer with no reference against the
  sources its output carries: `JudgeRubric` (`reference`, `grounded`), `GROUNDED_RUBRIC`,
  `JudgePrompt.grounded()` (with `needs_sources`, `max_sources` 8 and `max_source_chars` 2000;
  below 1 is `INVALID_INPUT`; tag contents and source ids are HTML-escaped),
  `GraderConfig.rubric` (default `reference`; an unknown one is `INVALID_INPUT`), `EvalSource`
  and `EvalOutput.sources`. An output without sources, a failed judge call or an unparseable
  reply leaves the case ungraded under it (logged `llm judge could not grade`, the rationale
  naming the code only); the reference
  rubric still fails the case on a call or reply failure. An injected prompt wins over the
  configured rubric.
- Python: `EvalSamplingOptions.rate`, `SampleRateProvider` and `fixed_sample_rate`: the online
  eval proxy reads each call's sample rate from an injected synchronous provider, clamps it to
  `[0, 1]`, and fails closed to 0 when the provider raises or returns NaN or an infinity, counting
  `eval_online_rate_errors_total` and logging `online eval rate failed` once per run of
  failures. A fixed `sample_rate` stays the default; setting both is `INVALID_INPUT`. The
  background grade runs in a copy of the caller's context (now documented and tested).

### Changed

- Python: a `JudgePrompt` that does not need a reference renders no `Reference answer` line
  when the case has none (it rendered `Reference answer: (none)`).
- Go and Python: the conversation baggage members are `conversation.id`, `turn.index` and
  `turn.prev_traceparent` (the first two named as the span attributes they become).
  `InjectConversation` writes only these; `BaggageConversationID`, `BaggageTurnIndex`,
  `BaggagePrevTraceparent` (Go) and `BAGGAGE_*` (Python) carry the new values.
- Go: `Engine.CheckValue` judges a tighten-only write against the registry default unless a
  scope root sets the key, as `Engine.Resolve` reads it: a stale looser value at an ancestor
  below an unset root no longer lets a looser write through, and the refusal names the zero
  node (the default).
- Python: `foundation.tokens.policy.cap_enforcement` is `floor_enforcement`, and the Redis
  ledger's `capped` is `floored`; `effective_enforcement` takes the stricter of the level and the
  decision's ceiling. A failed-open decision that still carries a ceiling stricter than the
  policy's level takes that level's ledger-error default (a `hard` ceiling fails closed under a
  `soft` policy, whatever `on_ledger_error` says); the Redis ledger's failed-open decisions carry
  none, so the policy's own rule decides. An unreadable ceiling on the Redis ledger's `admit` is
  a ledger error (the failed-open decision), as on `check_budget`, not the refusal at its own
  level. `UsageScope.team_ids` now only tightens, so it must list every team of the caller.

### Deprecated

- Python: `extract_conversation` also reads the previous members `vv.conversation.id`,
  `vv.turn.index` and `vv.prev.traceparent` (`LEGACY_BAGGAGE_*`) when `conversation.id` is
  absent. They stop being read in the next release; writers must send the new members.

### Removed

- Python: `gen_ai.system` and `gen_ai.response.finish_reason` are no longer set on model spans
  (use `gen_ai.provider.name` and `gen_ai.response.finish_reasons`), and
  `GEN_AI_SYSTEM_BY_PROVIDER` is gone (use `GEN_AI_PROVIDER_BY_CLASS`).

### Fixed

- Go: a tighten-only constraint resolves from the registry default when no scope root sets it.
  A value looser than the default stored below an unset root used to bind on read although the
  edit check refuses such a write; `Engine.Resolve` now returns the default with an empty
  `Binding` and the zero `Source`.
- Python: the token ledger floors each decision at the strictest enforcement ceiling over the
  scope's nodes (`hard > soft > shadow`); a lower node can only tighten. The fold picked the
  loosest ceiling and capped the decision at it, so one node set to `shadow` served the
  exhausted budgets above it. The stored `ceiling` field and its values are unchanged.

## [0.0.121] - 2026-12-27

### Added

- Python: a routing refusal names its rule. `RoutingRefusedError` (`FORBIDDEN`) carries the
  `RefusalRule` that removed the last candidate model (`allow_list`, `deny_list`,
  `data_policy`, `stranded_pin`, `cost_cap`, `latency_cap`, `quality_floor`) as `reason`, the
  scope node that set it as `scope`, and for a cap the figures (`estimated_cost_usd` and
  `cap_usd`, or `latency_ms` and `cap_ms`). Over gRPC it rides an
  `ErrorInfo{domain="routing.knowledge-engine"}` (`ROUTING_ERROR_DOMAIN`) with those as
  metadata. `RoutingPolicy.sources` (field → scope node, `source_of`) is where a policy store
  records which node set each field; the `config` store records `tenant` or `workspace`.
- Python: `routed.expected_output_tokens` (`RoutedConfig`, `RoutedStagesSetting`, default 512)
  and `RouteRequirements.expected_output_tokens` / `priced_output_tokens`.
- Python: `foundation.tracer.current_trace_id()`, the current span's trace id as 32 hex
  digits (empty outside a span).
- Go: `foundation/csvfile` writes a table as a CSV file a spreadsheet opens as intended:
  a UTF-8 byte-order mark (Excel on Windows otherwise reads non-ASCII text in the system
  code page), CRLF line ends, RFC 4180 quoting, and formula neutralization that writes a
  cell such as `=HYPERLINK(…)` as text while a number, negative ones included, stays a
  number. `Render` returns the bytes, `Encode` streams them, `NeutralizeCell` and
  `NeutralizeRow` serve callers that build cells by hand, and `ContentType` is
  `text/csv; charset=utf-8`.

### Changed

- Python: a call's estimated cost, a policy's `max_cost_per_request` and a plan's cost cap
  price the prompt plus the expected completion (`routed.expected_output_tokens`, bounded by
  the call's `max_tokens`) instead of the whole `max_tokens` budget, which refused every call
  under a cap set above what answers really cost. `max_tokens` still decides whether a model's
  window fits. Set `expected_output_tokens: 0` to keep pricing the worst case.
- Python: an admin pin to a model the catalog lacks is a `stranded_pin` refusal (`FORBIDDEN`)
  instead of `INVALID_INPUT`; an end user's choice of an unknown model stays `INVALID_INPUT`.

### Fixed

- Python: the Redis token ledger no longer counts spend recorded before the per-basis fields
  (what `cost_micro_usd` holds beyond them) as `list`. That made a window served by
  self-hosted models read as billed, so its shadow spend went unmetered and a hard limit kept
  serving far past its cap. Such spend is now unattributed: it never decides the headline basis
  and is metered under whichever basis heads the window (`Counters.unattributed_micros`,
  `Counters.reported_micros`; `usage` reports it under that basis).
- Python: a `refusal` entry on the Redis token ledger's usage stream carries the trace id it
  was refused in, as a usage entry does.
- Python: a tenant policy's `check: overlord` turns the draft check on when the gateway was
  given a checker, even where the deployment's own `escalation.check` is off; it was dropped.
- Python: `get_logger` in a process that never ran `configure_logging` (a test, a script) no
  longer renders frame locals with a logged exception. structlog's development default
  printed every frame's locals, and one holding a gRPC channel made a single log line take
  minutes, so a failing test hung.

## [0.0.120] - 2026-12-25

### Changed

- Python: `ai_cost_usd_total` gains a `price_basis` label (`list`, `contract` or `shadow`),
  the basis the ledger counts the call's cost under (an empty or unknown basis is `list`,
  as `parse_basis` reads it), so a dashboard can show what a budget meters instead of
  adding notional shadow spend to money owed. The metric name and its other labels are
  unchanged and a query that sums the counter keeps its total; to show billed spend,
  filter on `price_basis=~"list|contract"`, and on `price_basis="shadow"` for notional
  self-hosted spend.

## [0.0.119] - 2026-12-25

### Changed

- Python: the Redis token ledger keeps its cost counters per price basis, and a cost limit
  meters the **headline basis** of its window: billed spend (`list` plus `contract`)
  whenever the window has any, else shadow spend, never the two summed. A scope served only
  by self-hosted (shadow-priced) models still has budgets that trip; a scope with any billed
  spend is no longer charged its notional shadow spend. The record script adds each call's
  cost to `cost_micro_usd:<basis>` (the record's `price_basis`; an empty or unknown one
  counts as `list`) in the same atomic step as the tokens and the stream entry.

### Added

- Python: `foundation/tokens/cost.metered_bases(spend)` (the headline-basis rule, for any
  reader that meters a budget), `BILLED_BASES` and `parse_basis`. `UsageSummary` gains
  `cost_by_basis`, `metered_bases` and the `metered_cost_usd` property; the Redis ledger's
  `usage` fills them (`cost_usd` stays every basis summed, for reconciliation). The Redis
  ledger's `decision.Counters` is one counter hash read with its cost per basis, and
  `decision.cost_field(basis)` names a basis's counter field.

### Deprecated

- Python: the all-basis `cost_micro_usd` counter field. It is still written beside the
  per-basis fields so a reader on an earlier release keeps working through a rollout, but no
  budget reads it; read `cost_micro_usd:<basis>` (or `UsageSummary.cost_by_basis`) instead.
  On read, what the total holds beyond the per-basis fields (spend recorded before they
  existed) counts as `list`, so budgets carry across the upgrade mid-window.

## [0.0.118] - 2026-12-25

### Added

- Python: routing samples carry their provenance. `RoutingSample` gains `source`
  (`SampleSource`: `teacher`, `replay`, `synthetic`), `request_id`, `created_at`,
  `contribute` (the tenant's opt-in, off by default), `text` (platform-authored samples
  only: a `teacher` sample with text is refused with `INVALID_INPUT`) and `outcome`
  (`SampleOutcome`: the model, judge score, success, cost and latency of a replayed row),
  plus `to_json` / `from_json`. `RouteContext` gains `request_id` and
  `training_contribute`, `RoutingPolicy` gains `training_contribute`, and the `tiered`
  classifier stamps both on every teacher sample it publishes.
- Python: the `object_store` training-sample store. `RoutingSampleSinkKind.OBJECT_STORE`
  batches samples as JSON lines under `<prefix>/samples/date=<UTC day>/source=<source>/`
  through the injected `StorageClient`; a `teacher` sample whose tenant did not opt in is
  dropped before it is buffered, a full buffer drops its oldest sample, and a failed upload
  (whatever the store raised, an S3 SDK error included) is logged and counted
  (`routed_sample_sink_total{result}`), never raised. The new core
  `RoutingSampleSource` reads the samples back by day and source
  (`routing_sample_source_from_config`; `noop` finds none), skipping and counting
  unreadable lines and raising `UNAVAILABLE` when the store fails.
  `routing_sample_sink_from_config` takes `storage=` and `metrics=`.
- Python: the `object_store` router artifact registry. `RouterArtifact` gains
  `to_json` / `from_json`. `RouterArtifactSourceKind.OBJECT_STORE` loads a head from
  `<prefix>/artifacts/<version>/artifact.json`, resolving `shadow` and `live` through
  `<prefix>/artifacts/aliases/<alias>`, and raises `UNAVAILABLE` when the store fails: a
  failed read is never taken for an absent object (only a coded `NOT_FOUND` or an S3
  `NoSuchKey` / 404 is, through the new `core/errors/missing.py`
  `is_missing_object`, which the S3 client's `exists` now shares). The
  new core `RouterArtifactRegistry` is the write side
  (`router_artifact_registry_from_config`): `publish` writes an immutable version
  directory with its side files (`CONFLICT` when it exists; the storage port has no
  conditional put, so run one writer at a time) and `move_alias` moves only `shadow`,
  only to a published version. `artifact_version(manifest, at)` names a version
  `<UTC timestamp>-<manifest hash>`. `router_artifact_source_from_config` takes
  `storage=`.
- Python: `routed/learning/trainer.py` fits classifier heads from labelled embeddings.
  `RouterTrainerKind`: `stub` fits the class prior, `distilled` fits the distilled
  student's class, complexity and needs heads (weighted logistic regression, full-batch
  gradient descent, seeded, so a fit is reproducible), `learned` is reserved and refused
  with `INVALID_INPUT`, as is a row whose class, complexity or need is not a listed
  value. `TrainingRow.weight` carries a sample source's weight.
- Python: `routed/learning/offpolicy.py` `snips_by_class` estimates a deterministic
  routing policy's value per task class from logged decisions (self-normalised inverse
  propensity), with the effective sample size; failover rows and rows without a positive
  propensity are excluded.

## [0.0.117] - 2026-12-24

### Fixed

- Go: `foundation/schemagen`'s config reference (`NewConfigDocs`) no longer drops a
  Python settings class or Kind enum that is present but cannot be introspected; the
  render fails naming it (`CodeInternal`), as `AuditContract` already did. A Python run
  that failed transiently (a loaded machine, a busy `uv` environment) used to drop those
  rows, so the drift check reported the committed reference stale and a regeneration
  wrote it short. A class or Kind whose service directory is absent is still left out,
  and `ExtractPythonKinds` keeps its lenient contract.

## [0.0.116] - 2026-12-23

### Added

- Go: `services/procedure` steps take `continue_on_error: true`
  (`types.ProcStep.ContinueOnError`). A failing step so marked does not stop the procedure:
  its failed rows stay failures, so the run still fails, but the steps after it run, and an
  `each` step runs its remaining items. A step error becomes the step's failed row unless
  the run was cancelled. A plain failing step still stops the sequence; `advisory` and
  `finally` are unchanged, and a step that sets both `advisory` and `continue_on_error` is
  refused at load with `INVALID_INPUT`.
- Go: `foundation/listquery` caps the operand count of an `in` / `not_in` clause. A longer
  array is `CodeInvalidInput` naming the cap, refused before any value is decoded; an empty
  array stays a matches-nothing clause. `Map.WithMaxInOperands(n)` sets the cap (`n <= 0`
  means `listquery.DefaultMaxInOperands`, 1000) and `Map.MaxInOperands()` reports it. The
  config key `listquery.filter.max_in_operands` (`FilterConfig.MaxInOperands`, default
  1000; negative is rejected) carries it for a consumer to pass to its `Map`.
- Python is unchanged: it has no procedure engine or list-query parser.

## [0.0.115] - 2026-12-22

### Changed

- Go: `foundation/settings` lets a lock on the bare entry (resource `""`) of a lockable
  resource-qualified default bind every resource of the key below the locking node.
  `Resolve` and `ResolveSet` walk each resource with the bare locks above it: the
  resource's deepest value at or above the lock wins (the locking node's own value
  included), `LockedBy` is the bare lock's node, and every entry below that node is
  `Shadowed`; a bare entry's value never applies to a resource. `CanEdit` refuses
  `LOCKED` for a write of any resource below a bare lock, `By` the locking node and
  `Resource` `""`; a write at the locking node is allowed. A lock on one resource, an
  unqualified key and every constraint behave as before.
- Go: for such a key, `Resolve` and `CanEdit` read the values store twice (the resource and
  the bare entry), never the whole key.
- Go: `ResolveSet` on a resource-qualified default lists a resource whose only value a
  lock shadows (an override kept but not applied), with that provenance; before, it was
  left out. A resource whose shadowed entries hold no value stays out.
- Go: `CheckValue` refuses a value on the bare entry of a resource-qualified default with
  `INVALID_INPUT`; a lock-only write or a clear of it passes. Python is unchanged: it has
  no default walk or edit check.

## [0.0.114] - 2026-12-22

### Added

- Python (`techai-webutils` 0.27.0): `EvalSamplingProxy` counts each graded online sample in
  `eval_online_grades_total{org, passed}` (`passed` is `"true"` or `"false"`; `org` is the
  capture's org). Ungraded, skipped, dropped and failed samples are not counted there; they
  stay in `eval_online_samples_total{outcome}`. A pass rate per org over any window is
  `increase(...{passed="true"}) / increase(...)`. `eval_online_pass_rate`,
  `eval_online_samples_total` and `eval_online_fact_errors_total` are unchanged. A failure
  to count is logged at warning and never skips the fact publish.

### Changed

- Python: `eval_score_drift` gains an `org` label from `DriftKey.org_id` (`""` when the run
  has none), so two organizations' runs on the same model, prompt version and grader no
  longer overwrite one series. An aggregation that names its `by` labels is unchanged; a
  reader of the raw series sees one series per org. `org=""` is a run with no org, a
  fleet-level series, never a tenant. `eval_score` and `eval_ungraded_total` keep their
  labels. A consumer that registers `eval_score_drift` itself must add `org` to its label
  list, or the gauge is not set (the provider rejects a label-set mismatch, and
  `report_eval_telemetry` logs "eval telemetry failed").
- Python: `EvalSamplingProxy` no longer lets a raising metrics provider escape: each
  emission (`eval_online_samples_total`, `eval_online_grades_total`, `eval_online_pass_rate`,
  `eval_online_fact_errors_total`) is logged at warning with its metric name and skipped, so
  an answer is never failed by the `dropped_overflow` count on the request path and a
  graded sample's fact is still published.
- Go: unchanged.

### Security

- Python lock: `transformers` 5.22.2 → 5.27.1 for GHSA-p9cj-vqc4-6qf6 (CVE-2026-145808),
  which moves `huggingface-hub` 1.33.0 → 2.8.0. Both arrive only through the docling parsing
  extras; no toolkit module imports either.
- Pillow 13.0.0's GHSA-rr9w-vmjp-9cg9 (CVE-2026-137940, an ImageMath divide or modulo trap)
  has no fixed release. Nothing outside Pillow calls ImageMath, so both scanners exempt it
  until 2027-01-22 (`python/techai_webutils/osv-scanner.toml`, `.trivyignore.fs`). Bump
  Pillow once a fixed release ships.

## [0.0.113] - 2026-12-21

### Fixed

- Go: `clients/rpc/wire` mapped a peer's `ABORTED` to `CodeUnknown`, so a lost
  compare-and-set (a write over a stale parent) was retried by the client tier and counted
  against the peer's breaker; a few conflicting writes opened it and every later call failed
  as unavailable. `ABORTED` now maps to `CodeConflict`, which is permanent: never retried,
  never counted, and the caller still reads the refusal's `ErrorInfo` details. Python is
  unchanged: its gRPC boundary already codes every status but `UNAVAILABLE`,
  `DEADLINE_EXCEEDED` and `RESOURCE_EXHAUSTED` as a terminal `INTERNAL`, so `ABORTED` was
  never retried there.

## [0.0.112] - 2026-12-19

### Added

- Go: `foundation/settings` codecs `IntegerSet(minimum, maximum)`, a set of whole numbers
  normalized to an ascending list without duplicates (default the empty set), and
  `OptionalBool()`, a boolean that may be unset (default null; null orders below false). Typed
  readers `IntsValue` (`[]int64`) and `OptionalBoolValue` (`*bool`, nil when unset).
- Python (`techai-webutils` 0.26.0): `foundation.settings.combine` folds sets of numbers as
  well as strings.

### Fixed

- Go and Python folded a `union` or `intersection` over numbers differently (Go read each
  number as an empty string, Python as its text). Both now order numbers by value and strings
  by text; string sets fold as before. New cases in `testdata/settings/combine_vectors.json`
  pin it.
- Go: a null entry value is no value. The default walk, the folds and `CheckValue` skip it
  (a null write is a clear), as Python already did, so it neither shadows an ancestor's value
  nor binds; a null under any codec is no longer refused as a stored value. A whole-number
  zero is stored and folded as `0`, never `-0`, matching Python.

## [0.0.111] - 2026-12-18

### Added

- Go: `foundation/settings` resolves scoped settings and answers whether a caller may edit one.
  A consumer declares its axes (`types.SettingsAxis`) and keys (`types.SettingsSpec`: a
  default on one axis, or a constraint folded by `strictest`, `union`, `intersection` or
  `all`, optionally qualified by a resource), and `NewRegistry` refuses a spec set that
  breaks a rule with `INVALID_INPUT`. `Engine.Resolve` returns the value with its provenance
  (source, lock, shadowed and applied entries, binding, commits); `ResolveSet` answers a
  resource-qualified key's members or the universe; `CanEdit` refuses in the fixed order
  `KEY_NOT_AT_NODE`, `NOT_NODE_ADMIN`, `LOCKED`, `BELOW_MIN_ROLE`; `CheckValue` refuses
  `LOOSER_THAN_ANCESTOR` for a tighten-only key. The node graph and stored values arrive as
  the new `core/interfaces` `SettingsGraph` and `SettingsEntries`, with mocks in
  `tests/mocks`. Codecs: `Integer`, `Number`, `Bool`, `Enum`, `Text`, `StringSet`.
- Python (`techai-webutils` 0.25.0): `foundation.settings.combine(spec, entries)` folds
  pre-resolved entries under a `CombineSpec` (operator, order, ranks, resource kind,
  lockability) exactly as Go `settings.Combine` does; `testdata/settings/combine_vectors.json` drives both
  suites.
- Python: the Redis token ledger caps a decision's `enforcement` at the strictest enforcement
  ceiling stored on the scope's nodes (`<prefix>:p:{org}:{level}:{id}`, field `ceiling`),
  on `check_budget` and on an `admit` refusal; `binding` is unchanged, a missing or unknown
  ceiling is none, and `hard` caps nothing. The decision carries the ceiling
  (`BudgetDecision.ceiling`), and `foundation.tokens.policy.decide` caps whatever level it
  applies at it (`effective_enforcement`): the policy's own, or the budget's under
  `per_budget`. `UsageScope.team_ids` names every team of the caller, and each one's
  ceiling applies (counters and limits stay on `team_id`); it only loosens, so derive it on
  the server from the caller's memberships, never from request input.
- Python: `TokenLedger.record_refusal` takes an optional `enforcement`, written to the usage
  stream as `enforcement` when set; both refusal decorators pass the level that refused,
  `soft` or `hard` (`foundation.tokens.policy.refusing_enforcement(policy, decision)`).

## [0.0.110] - 2026-12-18

### Added

- Go: a docstore kind can declare rollback refs (`Kind.RollbackRefs`, prefix patterns of the
  form `<prefix>*`, such as `pin/*`). `Store.MoveRollbackRef` moves one to any commit in the
  draft head's history, backward included, by compare-and-swap: a lost race is `CONFLICT`
  carrying the current head, a commit outside the history is `FAILED_PRECONDITION`, and
  `draft`, `published`, a forward ref or an undeclared name is `INVALID_INPUT`. A move onto
  the value the ref already holds writes nothing and succeeds. `Publish` refuses to move a
  rollback ref.
- Go: a docstore kind can set `Kind.ValidateSave`. Before a save writes anything, it gets a
  `SaveCheck`: the document being saved, the decoded published document and its commit (nil
  and zero when nothing is published), the scope and the request's new `SaveRequest.Facts`.
  A returned error is passed through as it is and nothing is written. The published read
  inside `Save` gets one node at a time, so a save inside a single-connection transaction
  never issues concurrent statements. A kind without the hook reads nothing extra. The
  published view is as of the read; a rule that must hold against a concurrent `Publish`
  needs the consumer to serialize the two.
- Go: `workflows/docimport` runs a document import pass. For each kind it has an importer
  for, it lists up to `Config.Batch` documents from a cross-tenant `DocumentBacklog`,
  imports each under its own tenant in its own transaction, and returns a
  `types.DocumentImportPass` (imported, skipped and remaining counts). `ImportOne` sets the
  document's tenant itself and refuses a document with no tenant. One failing
  document does not hold back the rest: every failure is returned combined, each with its
  own code. Its interfaces (`DocumentImporter`, `DocumentBacklog`,
  `DocumentImportWorkflow`) live in `core/interfaces` and its types in `core/types`
  (`DocumentRef`, `ImportOutcome`), with mocks in `tests/mocks`.
- Python (`techai-webutils` 0.24.0): `PolicySnapshot` holds the routing policies and the
  commit each tenant or workspace policy came from.
  `RefreshingPolicyStore.policy_with_commit` and the `CommittedPolicyStore` protocol return
  a policy with its commit. `RouteDecision.policy_commit` and `RouteRecord.policy_commit`
  carry the commit, a shadow decision copies it, and the usage stream writes it as
  `route_policy_commit` (left out when empty, as for a fallback policy).

### Changed

- Go: `docstore.Kind` gains `RollbackRefs` and `ValidateSave`, and `docstore.SaveRequest`
  gains `Facts`. A consumer linting with `exhaustruct` names the new fields in its
  literals; their zero values keep the old behavior.
- Python (`techai-webutils` 0.24.0): a `PolicyLoader` may return a `PolicySnapshot` as well
  as a plain mapping; a mapping still works and records no commit.

## [0.0.109] - 2026-12-17

### Fixed

- Python (`techai-webutils` 0.23.2): the `cost_aware` ranker ranks the route's own models
  (`default_model`, then `preferred`) ahead of the rest of the catalog, ordering each group
  by the objective. Before, it ranked every candidate the filter passed by the objective
  alone and never read the route's models. Under `cost` the catalog's cheapest model led
  every route, so a synthesis went to the fast tier. Under `quality` the strongest model led
  every route, so a quick rewrite paid for the dearest model. Models outside the route stay
  in the order as fallbacks. A distilled endpoint that meets the route's floor still ranks
  first. Budget pressure (the near-budget bias) still ranks the whole catalog by cost.
  `historical` reorders this order, so with enough reward evidence its draws can still put
  an out-of-tier model first.

## [0.0.108] - 2026-12-16

### Fixed

- Go: the outbox relay logs each retried row at warn (`outbox relay: delivery failed, retry
  scheduled`) and each parked row at error (`outbox relay: delivery failed, row parked`) once
  the row's finalize commits, with `lane`, `outbox_id`, `attempt`, `max_attempts` and
  `error_code` (plus `next_attempt_at` or `reason`). A line never carries the payload or the
  error text; the row's `last_error` keeps it. Before, a failed delivery wrote no log line.
  Go-only; the gap is recorded in `ARCHITECTURE.md`.
- Go: a fractional, non-finite or out-of-range number for an `int` or `duration` flag of a
  map input is refused with `CodeInvalidInput` naming the flag, at `ops.Decode` (so an MCP
  tool call or a cron job never starts) and at `Run`, instead of being truncated toward zero.
  An `int` flag's default goes through the same check: the CLI reads a YAML `3.0` default as
  3 (it read 0), and a `1.5` default fails the tree build. A JSON integer above 2^53 is
  already rounded by the `float64` decode, which the check cannot detect.
- Go: the config reference (`schemagen.NewConfigDocs`) lists a field mapstructure squashes
  (`mapstructure:",squash"`, named, unnamed or embedded, or `yaml:",inline"`) as its type's
  own keys under its parent, named by dotted Go path, instead of one row under a key no YAML
  file has. `SchemaDir` and `GoDirs` are read as one set, so a squashed type declared in
  another documented directory (one whose path ends the import path) resolves. A flattened
  row's default comes from the parent's constructor literal; only a squashed field the
  parent does not set by literal takes the type's own constructor value. A type outside
  those directories, or a squash cycle, is one `(inline)` row. An embedded field with a
  mapstructure name, and a tag written as an interpreted string literal, now render too.

### Added

- Go: `ops.WholeInt(value) (int, bool)`, the whole-number check every front-end's `int`
  input goes through.
- Go: `schemagen.Field.Inline` marks a squashed field whose type the config reference could
  not read; it renders with the key cell `(inline)` and `AuditContract` does not report it.

### Changed

- Go: `ops.FillInput` returns an error (`CodeInvalidInput` for a number its flag cannot hold
  exactly), which a caller must check; on error the partly filled map is discarded.

## [0.0.107] - 2026-12-15

### Added

- Go: `interfaces.DeadLetterRedriver` moves a dead-letter queue's messages back to a named
  queue and reports a `RedriveReport` (`State`: completed, running, failed or canceled;
  `Moved`; `Remaining`). `messaging.NewRedriverFromConfig` builds it by `Kind`, decorated
  through the client tier (`DecorateRedriver`):
  - `sqs` (`sqs.NewRedriver`) runs an SQS message move task with an explicit destination, so
    messages a worker sent to the DLQ return too, attaches to a task already running instead
    of starting a second, and waits for it; an empty DLQ starts nothing. A missing queue is
    `CodeNotFound`, a denied call `CodeForbidden`, a failed task `CodeUpstream` with SQS's
    reason. `sqs.RedriveAPI` is its SDK seam (mock `MockRedriveAPI`).
  - `memory` (`memory.NewRedriver`) moves one topic's buffered messages onto another.
  - Config `messaging.redrive`: `max_per_second` (0 lets SQS choose), `poll_interval` (2s)
    and `timeout` (10m). Its collaborators are `messaging.RedriverDeps` (the messaging `Deps`
    plus `RedriveAPI`, which injects the SDK client), passed by pointer.
- Go: `client.MinTimeout(d)` raises a tier's per-operation timeout to at least `d`, for an
  operation that waits longer than the tier's default.
- Go-only; the gap is recorded in `ARCHITECTURE.md`.

### Fixed

- Go: an operation's input schema types a duration flag as a string (`"2m"`), not an
  integer. An MCP client read the integer as a count with no unit, and the decoder takes
  a number as nanoseconds, so `120` meant 120ns. A number is still decoded as nanoseconds.

## [0.0.106] - 2026-12-14

### Fixed

- Go: the Cassandra analytics store re-creates its cube tables when the cluster lost them.
  With `EnsureSchema`, `Readiness` now runs the schema step `Start` runs (`CREATE TABLE IF
  NOT EXISTS` per declared table, and on Amazon Keyspaces the wait for `ACTIVE`) on any
  session that has not ensured it: one a readiness redial opened, or one whose `Write` the
  server rejected with `CodeInvalidInput` (the store builds every `INSERT` from its own
  tables, so a rejection means a table is gone; this also covers a cluster that kept its
  address, which never redials). Until the tables exist the store is not ready
  (`CodeUnavailable`), and the next probe tries again. Before, a Cassandra recreated with
  empty storage answered the probe after the redial and the store reported ready while
  every write failed `table … does not exist` until the pods restarted. `Stop` also forgets
  the ensured schema, so a later `Start` ensures it on the new session. A store without
  `EnsureSchema` is unchanged.

## [0.0.105] - 2026-12-13

### Fixed

- Go: the `ratio` trace sampler follows a span's parent at every rate. At `sample_rate` 1.0
  it was a bare `AlwaysSample`, so a service recorded spans under a gateway's not-sampled
  `traceparent`; the gateway never exported its own span and those traces had no root. At
  rate 0 a caller's sampled `traceparent` now forces its trace, as it did at a fractional
  rate. Python's `build_sampler` already behaved this way.

## [0.0.104] - 2026-12-13

### Fixed

- Python: a request-quota refusal (`admit_or_raise`) now carries its `binding` and
  `resets_at`, as a budget refusal already did, so the caller can name the scope that
  refused (organization, team or user) instead of treating every quota refusal as the
  workspace's rate limit. `format_resets_at` (`core/interfaces/token_ledger`) is the one
  RFC 3339 rendering both refusals use.
- Go and Python: a failed gRPC call's access line is logged at its failure's level, the
  rule the Connect access log already followed: an expected refusal (`ResourceExhausted`,
  `NotFound`, `FailedPrecondition`, …) at info, an authentication or authorization refusal
  at warn, a fault at error. Before, every failure logged at error, so a spent quota paged
  like an outage. Python adds `log_level_of_status` (`controllers/grpc/errors`).
- Go: the Cassandra analytics store recovers when its cluster comes back at a new address.
  When a lazy store's readiness probe finds the session unavailable ("no hosts available in
  the pool"), it redials, closes the stale session and probes again; a failed redial keeps
  the old session for the next probe. Before, the store stayed unready until its pod
  restarted.

## [0.0.103] - 2026-12-12

### Fixed

- Go: the console failure block (`foundation/report`, line and table kinds) no longer cuts
  a step's output silently. Past its ten actionable lines it prints a muted
  `… N more lines (the JSON report has them all)`, so a linter that reported fifty files
  no longer reads as one that reported ten. `ActionableLines` is unchanged.

## [0.0.102] - 2026-12-12

### Added

- Go: per-input operation timeouts. `types.OperationDescriptor.TimeoutWhen`
  (`timeout_when: [{when: <bool input>, timeout: <duration>}]`) bounds a run whose named
  boolean input is true by the override instead of `timeout`, so one operation can serve a
  bounded start and a long foreground session. Overrides are positive, name an input, and
  name it once (`Validate`); `TimeoutFor(input)` and `Timeouts()` expose the choice, and the
  registry builds one decorator chain per bound. A typed (non-map) input runs under
  `timeout`. No Python mirror.

## [0.0.101] - 2026-12-12

### Added

- Go and Python: the error taxonomy's `log_level` column (`info`, `warn`; absent is error),
  rendered as Go `apperr.LogLevel` / `apperr.LogsStack` (`apperr.Severity`) and Python
  `LOG_LEVEL`.
- Go: field errors. `apperr.DetailField`, `apperr.DetailUserFacing` and `apperr.UserFacing`;
  `ToConnectError` attaches a `google.rpc.BadRequest` violation and `wire.FromError` lifts it;
  `jsonapi.TransformError(status, body, opts...)` with `WithBodyField` answers one JSON:API error
  per violation with `source.pointer`; `RouteEntry.BodyField` comes from the route-table
  builder; the OpenAPI error schema gains `source`. `transport/jsonapi.Middleware` takes
  `WithLogger` and `WithMetrics` (`jsonapi_binding_failures_total`).
- Go: `foundation/docstore`, a versioned document layer over the content-addressed stores: a
  `Kind` per document type (`NewProtoKind` for any protobuf message, `ChartSpecKind` over the
  existing ChartSpec hashes), `Save` (a `commit/v1` commit and a compare-and-swap draft ref;
  a lost race is `CONFLICT` with the head), forward-only `Publish`, `Get`, `VerifyChain`,
  `Diff` and paged `History` / `PathHistory`. No Python mirror.
- Python (`techai-webutils` 0.23.0): a price carries a `basis` (`list`, `contract`,
  `shadow`; default `list`), read with `price_basis_of`. A `UsageRecord` and its Redis
  usage-stream entry carry `price_basis` of the price that costed the call (omitted when
  the model is unpriced).
- Python: routed capability tiers. `routed.tiers` maps a tier to its ordered ids
  (`priced_only: true` for models that are priced but never routed, such as embedders); a
  route names a `tier`. `ModelGatewayDependencies.withheld_ids` drops ids a consumer
  withheld from every tier.
- Python: the served-model rule. A catalog entry whose endpoint serves another model, or
  whose id cannot be read, fails the settings load and the gateway boot with
  `INVALID_INPUT`. `stub` endpoints are exempt.
- Python: the routed decision fact carries `endpoint_model`, `price_basis` and, from the
  sink's new `environment` key, `environment`.

- Python: graders can leave a case ungraded. `GradeResult.graded` / `EvalResult.graded` and
  `GradeResult.abstain`; `exact_match`, `citation_precision` and `citation_recall` on a case
  without their `expected` key, and the built-in `llm_judge` reference rubric on a case
  without `reference_answer` (the model is never called), abstain instead of raising or
  scoring. `JudgePrompt.needs_reference` marks a rubric that needs the reference.
  `EvalReport.graded` counts the graded cases; `eval_ungraded_total` counts ungraded grades.

- Python: a budget refusal names its budget. `QuotaExceededError` takes `binding` and
  `resets_at`; `BudgetDecision.resets_at` and `scopes.next_reset` compute the reset (the next
  UTC midnight, or the next reset day; none for a rolling-30-day budget); the gRPC
  `status_trailers` add both to `ErrorInfo.metadata` and never the org id.

- Python: the stale-limits marker. The Redis hash `<prefix>:m:<org>` (for example
  `token_ledger:m:org1`) names each capped limit as a field `<level>:<id>:<period>` (for
  example `team:t1:monthly`; `-` for the org node) with its enforcement as the value. A
  marked limit whose limits hash is gone is stale: the decision's reason is `limits_stale`
  (`LIMITS_STALE_REASON`), and `ai_budget_limits_stale_total{org,outcome}` counts it. The
  decision keeps the readable limits' `remaining_tokens` / `remaining_cost_usd`.

- Python: step-bound routes. A route with `step_bound: true` (`Route.step_bound`,
  `RouteSetting.step_bound`) is planned for the step of the same name whatever the
  classifier would say: `route_classifier_from_config` wraps the chosen kind in
  `StepBoundClassifier`, which never calls the wrapped classifier for that step, and the
  `overlord` planner answers it from the local planner without asking the remote one. Absent,
  the flag is false and nothing changes.

### Changed

- Repository: a unit guard (`TestTools_SourceCitesNoRecordIDs`) keeps decision-record ids
  out of Go and Python source, and ticket and story ids out of their comments; the comments
  that cited records now state the rule.

- Go: client faults log lean. An error whose code logs at info or warn writes no stack (zap and
  slog), and the Connect access log logs each request at its code's level: `INVALID_ARGUMENT`,
  `OUT_OF_RANGE`, `CANCELED`, `UNIMPLEMENTED` at info, `UNAUTHENTICATED` /
  `PERMISSION_DENIED` at warn, server faults at error. `wire.FromError` now codes a downstream
  `OUT_OF_RANGE` as `INVALID_INPUT` (it was `UNKNOWN`). Dashboards keyed on warn-level request
  failures need their level widened.
- Go: a request body the JSON:API middleware cannot bind answers fixed text ("the request could
  not be read") instead of the decoder's message, which is logged only through `WithLogger`; a
  consumer that passes no logger sees only `jsonapi_binding_failures_total`.

- Python: client faults log lean under the v2 log schema too: an error line whose logged
  error's code logs below error (`LOG_LEVEL`, such as `INVALID_INPUT`) carries no `stacktrace`.
- Python: `configure_logging` pins the `opensearch` and `opensearchpy.trace` loggers at
  WARNING, so a DEBUG app no longer writes every OpenSearch request and request body (document
  text included). A tiered-classifier teacher call past its timeout logs one warning
  (`teacher job timed out`, with the timeout and trigger) and counts the outcome `timeout`,
  where it logged a traceback and counted `failed`.

- Python: `EvalReport.pass_rate` and `EvalReport.mean_score` are `float | None`, `None`
  meaning no case was graded (an empty dataset included). Readers that compare `pass_rate`
  must treat `None` as a failed gate or skip it, never use `>=`; the eval gate now fails
  with "offline parity: no graded cases". Graders return `graded=False` where they used to
  raise or score on a missing reference, so readers that average scores must skip ungraded
  results. Rates, means, per-grader means and regressions are over graded cases only.

- Python: a hard budget fails closed when its marked limits expire. A stale `hard` limit
  refuses the call with `QuotaExceededError` (reason `limits_stale`, the binding, no
  `resets_at`) whatever `on_ledger_error` is; a stale `soft` or `shadow` limit is served and
  counted. An org with no marker is unchanged.

### Deprecated

- Python: a route naming `default_model` without a `tier` works for this release and logs
  one warning per load; name a tier instead. It is removed in a later release.

## [0.0.100] - 2026-12-11

### Fixed

- Python (`techai-webutils` 0.22.2): `MessagingFactPublisher.aclose` counts the batch the
  sender had in flight when the drain timed out, not only the facts still buffered, and logs
  one warning (`facts dropped at shutdown`, with the queue and the count) whenever a shutdown
  loses facts. A short-lived process (a Job, a CLI) never exposes its
  `gen_ai_fact_dropped_total`, so the loss left no trace.

## [0.0.99] - 2026-12-10

### Security

- Go toolchain `go1.27.4` → `go1.27.5`: fixes the standard-library advisories `govulncheck`
  reports as reachable, among them GO-2026-7037 (excess allocations parsing media types in
  `net/http` and `mime/multipart`) and GO-2026-7038 (excess memory from unused JSON decode
  errors in `encoding/json`).

### Fixed

- Python (`techai-webutils` 0.22.1): a `QuotaExceededError` from `TokenAccountingProxy` or the
  request quota gate names the limit that refused, from `BudgetDecision.binding`
  (`AI budget exhausted for workspace w1 (monthly)`,
  `AI request quota exceeded for workspace w1 (per minute)`), not always the organization,
  which blamed the org's budget for a workspace's. A decision with no binding still names the
  organization. `core/interfaces/token_ledger.describe_binding` builds the phrase.

### Added

- Python: `clients/grader/abstention.AbstentionGrader` grades a case expecting abstention
  (`expected.abstain: "true"`) as one: nothing cited passes at 1.0, any citation fails at
  0.0, and every other case goes to the wrapped grader. A composite that requires a
  citation marker capped a correct abstention at 0.5.

## [0.0.98] - 2026-12-10

### Fixed

- Go: `foundation/openapi` documents a list response's collection `meta` as the runtime
  builds it since 0.0.96: the pagination's `totalCount` plus every response member other than
  the collection and the pagination (registered as the `<Response>Meta` component when there
  are any). Before, the spec gave `meta` only `totalCount`, so a generated client had no type
  for the other members. The resource's `pagination_key` keeps the pagination member out.

## [0.0.97] - 2026-12-09

### Added

- Python (`techai-webutils` 0.22.0): a `RoutingPolicy` may override the routed gateway's
  escalation per tenant: `escalate`, `confidence_threshold`, `max_escalations`, `check`
  (`none` turns the draft check off; `overlord` checks only where the gateway configures a
  check) and `stream_policy`. An absent field keeps the gateway's `routed.escalation`.
  `routing_policy_from_mapping` refuses an out-of-range or unknown value (`INVALID_INPUT`).
  `AdaptiveExecution` gains `settings_for`, `check_for` and `checks_streams_for`; its
  `check` attribute and `checks_streams` property are gone (the gateway asks per call).

### Security

- Python: `ray` 2.56.1 → 2.57.0 (GHSA-3pfc-79r8-p8r7), in the `ray` extra, the dev group and
  the integration tests' `rayproject/ray:2.57.0-py312` testcontainer.

## [0.0.96] - 2026-12-09

### Changed

- Go: `foundation/jsonapi.TransformCollection` copies every response member other than the
  collection and the pagination (a summary, a latest event, a count) into the document's `meta`,
  under its proto JSON name, as `TransformSingleResource` already did for a single resource.
  Before, only the pagination counts reached `meta` and a REST caller lost the rest. A
  pagination count keeps its value when a member shares its name.

## [0.0.95] - 2026-12-09

### Security

- Go: `golang.org/x/net` 0.62.0 → 0.64.0 (CVE-2026-97044, IDNA CPU use in `net/http`;
  CVE-2026-97047, `httputil.ReverseProxy` trailer CPU use), with `x/sync`, `x/sys`, `x/text`
  and `x/tools` following.

### Changed (breaking)

- `core/interfaces.SourceConfig` is `{Kind, Grant, Scope}`; its flat S3, S3 Inventory, GitHub and
  git fields are gone. Selection moved to each kind's own `Scope` (`clients/connector/s3.Scope`,
  `s3inventory.Scope`, `github.Scope`, `git.Scope`; `interfaces.Scope` is the open interface they
  implement; set it by value, `s3.Scope{…}`, not `&s3.Scope{…}`). Credentials moved to
  `Grant` (`core/types.Grant`): `AuthMethod`, `IAMRoleARN`,
  `ExternalID`, `AccessKeyID` and `SecretAccessKey` to `Grant.AWS` (`RoleARN`; the secret is now a
  `types.Secret`), and `GitHubAppID`, `InstallationID` and `AppPrivateKey` to `Grant.App`
  (`AppID`, `InstallationID`, `PrivateKey` as a `types.Secret`). Migrate: build the kind's
  `Scope` from the old selection fields and `Grant.AWS` / `Grant.App` from the old credential
  fields. The builder refuses a scope of another kind, no scope, or missing grant material with
  `INVALID_INPUT`.
- `clients/connector/s3.NewSource(ctx, grant, scope, sts, build)`,
  `s3.NewStorage(ctx, grant, region, sts, build)` and
  `s3inventory.NewSource(ctx, grant, scope, sts, build)` take the grant and the typed scope.
- `interfaces.ConnectorSource` embeds the new `ConnectionTester` role; its method set is unchanged.

### Changed

- **Breaking** — Python Redis token ledger (`techai-webutils` 0.21.0): every scope node and
  period is enforced, and a per-minute request quota is added. `record` increments one daily
  counter hash per node of the call's scope (org, team, workspace, user) at
  `<prefix>:c:{org}:{level}:{id}:{day}`; limits are one hash per node and period at
  `<prefix>:l:{org}:{level}:{id}:{period}` with `tokens`, `cost_usd`, `enforcement`,
  `reset_day` (monthly, 1–28) and `rpm`; a period is the sum of its days. `check_budget` reads
  them all, the most restrictive limit decides and `BudgetDecision.binding` names it.
  `usage(scope, period)` answers any period for the scope's deepest node.
  `TokenLedgerConfig.window` is removed and the old `<prefix>:{org}:{workspace}:{window}` and
  `<prefix>:limits:{org}:{workspace}` keys are no longer read or written, so counters start from
  zero and a limits writer must write the new keys before a budget binds.
- Python token ledger (`techai-webutils` 0.21.0): a usage's `operation` is now the call kind (`CallKind`:
  `llm_complete`, `llm_stream`, `embed`, `refusal`) and the pipeline step moves to a new
  `UsageRecord.step`; a cache hit is `cache_hit=True` on the plain step, no longer
  `<step>.cache_hit`. `UsageRecord` gains `step`, `latency_ms`, `route` (`RouteRecord`),
  `cache_hit`, `pricing_model`, `reason` and `binding`; `BudgetDecision` gains `binding`.
  `TokenAccountingProxy` times each call (`TokenAccountingOptions.timer`), records the gateway's
  route, and prices a routed call under the route's catalog id when the price table has one.
  The Redis usage stream entry gains `step`, `latency_ms`, `cache_hit` and, when set,
  `pricing_model`, `reason`, `binding` and `route_*`. A consumer that keys on the old
  step-valued `operation` must read `step`. `ai_budget_would_exceed_total` gains the labels
  `outcome` (`served` or `refused`) and `reason`.

### Fixed

- Python model gateway: `ModelGatewayDependencies` gains `checker` and `cache`, and
  `new_model_gateway_from_config` forwards them to the routed gateway (`techai-webutils`
  0.20.16). Without them an app building its gateways through the factory could not turn on
  `escalation.check: overlord` or a `redis` `plan_cache`: both refused to boot for want of
  the collaborator the factory dropped.

### Added

- Integration contracts in `core/interfaces`: `TokenSource`, `ContentSource` (`Changes`, `Fetch`,
  `Permissions`, `TestConnection`), `Directory`, `Sink`, `Seeder`, `PermissionGraph` and
  `InstallStore`, with their data in `core/types` (`Grant`, `Token`, `Principal`, `ACL`, `Tuple`,
  `Membership`, `Item`, `Cursor`, `Change`, `ChangePage`, `DirectoryPage`, `Action`, `Delivery`,
  `FixtureSet`). A nil ACL means "not known yet" and grants nothing.
- `clients/integration`: a factory per family (`NewTokenSource`, `NewContentSource`, …) from
  `Config{Kind}`, defaulting to the fail-closed `stub` kind (`clients/integration/stub`).
- `clients/connector.AsContentSource`: presents a listing-only `ConnectorSource` as a
  `ContentSource` (objects as upserts, the listing token as the cursor) until the existing kinds
  implement `Changes`.
- Generated mocks for every new interface and for `ConnectionTester`.

- Python gRPC server (`techai-webutils` 0.21.0): a `QuotaExceededError` that ends an RPC
  carries its machine reason (`budget_exhausted`, `quota_exceeded`, `rate_limited`, …) as a
  `google.rpc.ErrorInfo` with domain `quota.knowledge-engine` in the status details
  (`grpc-status-details-bin`), through both `server_interceptors` and `abort_with_error`
  (`controllers/grpc/errors.status_trailers`). A caller can tell a budget refusal from its
  own client tier's `RESOURCE_EXHAUSTED` (a bulkhead, a rate limit). Only the reason is sent.
  `googleapis-common-protos` becomes a direct dependency (already locked).
- Python token ledger (`techai-webutils` 0.21.0): `TokenLedger.admit(scope)` counts one
  request against each scope node's `rpm` (a new abstract method: a custom backend must
  implement it; the stub allows) and `clients/decorators/quota_gate.admit_or_raise` is the
  once-per-query gate that applies a `BudgetPolicy`, counts the outcome and records the
  refusal. `TokenLedger.record_refusal(scope, step, reason, binding)` (a new abstract method;
  the stub discards it) appends a zero-token `operation=refusal` entry to the
  usage stream and touches no counter. `TokenAccountingProxy` counts every refused call and
  records it before raising `QuotaExceededError`; a failure to record is logged, counted in
  `token_ledger_record_failed_total` and never replaces the error.

- Python model gateway: the `historical` ranker and complete route decisions
  (`techai-webutils` 0.20.16). Ranker kind `historical` reorders `cost_aware`'s candidates
  by Thompson sampling over per-(task class, model) reward priors from an injected
  `PriorSource` (`none` ships), falling back to `cost_aware`'s order under `min_samples`;
  `RankResult` carries a Monte Carlo `propensity` and the ranker `version`. `RouteDecision`
  gains `tokens_in`, `tokens_out`, `ttft_ms`, `latency_ms`, `outcome`
  (`ok|failed|escalated|cancelled`), `served_rank`, `selection_propensity`,
  `ranker_version`, `classifier_version`, the shadow classifier's class and version, and on
  a shadow decision `agreed` and `cost_delta`; the gateway fills them once the call ends
  (a failed call is recorded too), and the span and the `route_decisions` fact carry them.
  `Plan` and `RoutingPlan` carry the propensity and versions; `Classification` gains
  `version` and `reasoning_level()`. The `overlord` planner forwards the query embedding
  and reads back the shadow verdict. `ShadowRouter.submit` now takes the live decision.
- Python model gateway: learned route classifiers (`techai-webutils` 0.20.16). Three new
  classifier kinds: `distilled` (a trained head over the request's query embedding, loaded
  by version from a `RouterArtifactSource`, with a shadow artifact's verdict attached),
  `llm` (a teacher over the versioned prompt `teacher_v1`) and `tiered` (the student
  inline, the teacher on a bounded background queue for unsure and audited requests, its
  labels kept as conversation hints and published as `RoutingSample`s through a
  `RoutingSampleSink`). `classify` takes an optional `embedding`; `Classification` gains
  complexity, needs, margin, shadow, `teacher_pending` and the classifier name. The filter
  enforces the `json` and `vision` needs, the local planner applies the predicted needs and
  sets the reasoning level, and catalog models may carry per-class `scores` the
  `cost_aware` ranker reads. numpy is now a direct dependency.
- Python eval: the `EvalGate` promotion seam (`techai-webutils` 0.20.16).
  `eval_gate_from_config(EvalGateConfig(kind=..., threshold=..., canary_window_s=...),
  offline=..., online=...)` builds `stub` (the default: passes every candidate, reason "no
  baseline") or `threshold` (the offline parity run and the online canary pass rate, each at
  the threshold; the `GateDecision` names every failed check). A prompt pin and a model
  registry call `check(candidate)` identically; a gate that cannot evaluate raises a coded
  `UNAVAILABLE` or `TIMEOUT`, so the promotion is refused.
- Python eval: the `code` grader kind (`techai-webutils` 0.20.16).
  `grader_from_config(GraderConfig(kind="code", checks=(CheckSpec(...), ...)))` runs
  deterministic, hermetic checks of an answer, each against its own `pass_score`:
  `exact_match` (`expected["reference_answer"]`, case and whitespace folded), `regex`,
  `contains` (the share of substrings found), `json_schema` (the new `grader-code` extra,
  `jsonschema`, imported only when the check is built), `citation_precision` and
  `citation_recall` (against `expected["expected_document_ids"]`) and `rubric` (a keyword and
  length proxy). The grader scores the mean and passes only when every check passes. No
  checks, an unknown check or a bad parameter is `INVALID_INPUT` when the grader is built.
- Python eval: the `llm_judge` grader kind (`techai-webutils` 0.20.16).
  `grader_from_config(config, llm=<judge LLMProvider>, judge_prompt=JudgePrompt(...))` grades
  an answer with an injected judge model by a rubric prompt (an embedded default until a
  versioned one is injected), at temperature 0. The reply must be
  `{"score": <0..1>, "reason": "..."}` (a code fence is fine). A coded judge-call failure or
  an unparseable reply fails that grade (score 0, the code and the raw reply in the rationale)
  and never raises into the run. `GraderConfig.judge_llm` names the judge model the eval
  composition root builds and injects; the grader is never on the request path. No judge
  model is `INVALID_INPUT`.
- Python routing: distilled models are catalog entries (`techai-webutils` 0.20.16; ADR-0096
  A1). A catalog model sets `distilled: true` and `evaluation: <eval run id>` (the run that
  measured its `quality`); a distilled model with no evaluation is `INVALID_INPUT` at boot.
  `CatalogEndpointRef` carries both fields, and the `cost_aware` ranker puts a distilled
  endpoint that meets the route's quality floor ahead of every other kept candidate,
  whatever the objective; one kept below the floor by `degrade_on_budget` gets no preference.
- Python drift: the `DriftDetector` tier (`techai-webutils` 0.20.16).
  `new_drift_detector_from_config(DriftConfig(kind=..., threshold=0.2, min_samples=50,
  cube="quality_drift"), facts=<FactPublisher>)` builds `stub` (the default; statistic 0,
  never drifted) or `statistical` (PSI over two `ScoreDistribution`s of bucketed grader
  scores; `insufficient_samples` when either side has fewer than `min_samples` scores;
  differently bucketed distributions are `INVALID_INPUT`). The statistical kind publishes
  one fact per detection (dims `detector`, `dataset`, `grader`, `model`, `prompt_version`;
  measures `drift_score`, `eval_score`, `drifted`), fail-open.
  `services.eval_runner.report_eval_telemetry(report, EvalTelemetry(...))` records the
  `eval_score` histogram and the `eval_score_drift` gauge for a finished run; a metrics or
  detector error is logged, never raised.
- Python prompts: the `PromptStore` tier (`techai-webutils` 0.20.16).
  `new_prompt_store_from_config(PromptStoreConfig(kind="static"), templates={name:
  [LLMMessage, ...]}, backends={"registry": factory})` builds `static` (the default; serves
  the consumer's packaged templates unchanged, one content-hash version each; `put` and
  `pin` are `FORBIDDEN`) or a consumer-supplied kind; `registry` with no backend, or an
  unknown kind, is `INVALID_INPUT`. `PromptTemplate.of(name, messages)` versions a template
  by the SHA-256 of its messages (12 hex digits); `render(**vars)` fills `$name` / `${name}`
  (`$$` is a literal dollar, any other `$` is left as written) and refuses a missing
  variable with `INVALID_INPUT`.
- Python LLM: the direct-provider kinds `anthropic`, `openai`, `google` and `openrouter`
  (`techai-webutils` 0.20.16). Each calls the provider's public API with `LlmConfig.api_key`
  (required; `INVALID_INPUT` when empty; never in a repr) and reports the requested model id,
  not the dated snapshot the API echoes, so a price table matches it. `openai`, `google`
  (Gemini's OpenAI-compatible endpoint) and `openrouter` are the `openai_compatible` provider
  at the provider's endpoint (`clients.llm.hosted.HOSTED`; `ChatWire` names the chat path and
  the model to report). `anthropic` speaks the Messages API over httpx; the official SDK was
  not adopted because its `docstring-parser` dependency overwrites the module pydoclint's
  `docstring_parser_fork` installs. A mid-stream `error` event is `UNAVAILABLE` when Anthropic
  names it transient. The stall-guarded server-sent-event reader is now shared
  (`clients.llm.sse.sse_payloads`). A routed catalog endpoint with a direct-provider kind must
  declare `leaves_cloud_boundary: true`, or the catalog refuses it (`INVALID_INPUT`).
- Python eval: the `composite` grader kind (`techai-webutils` 0.20.16).
  `GraderConfig(kind="composite", children=(...), weights={...}, required=frozenset(...))`
  grades an answer with every child concurrently. Each child is labelled by its `aspect`
  (unique among its siblings). The score is the weighted mean (equal weights when `weights`
  is empty; otherwise `weights` names every child, none negative, with a positive sum), and
  the answer passes when every `required` child passes (every child when none is marked).
  The rationale names each failing child; `GradeResult.components` (new, default `()`) keeps
  every child's verdict. A child that raises becomes a failing component scored 0
  (`grader error: <code>`) and is logged, so it never aborts its siblings. Composites nest at
  most `MAX_COMPOSITE_DEPTH` (3) deep; a malformed or deeper composite is `INVALID_INPUT`.
- Python eval: online sampled grading (`techai-webutils` 0.20.16).
  `EvalSamplingProxy(workflow, EvalSamplingOptions(grader=…, sink=…, capture=…,
  sample_rate=…, max_inflight=4, metrics=…, facts=…))` returns each `answer` first, then
  grades a `sample_rate` fraction in background tasks (at most `max_inflight`; more are
  dropped and counted). `capture` maps a call to an `OnlineEvalCapture` (case, output,
  tenant labels). Each grade is recorded as an `OnlineEvalSample` through an
  `OnlineEvalSink` (`core/interfaces/online_eval`; tenant labels, trace id and grade, never
  content; an empty `org_id` is `INVALID_INPUT`), moves the `eval_online_pass_rate` EWMA
  gauge and publishes one `eval_results` fact with `source=online`. A grader, sink or
  publisher failure is logged and counted, never raised into the call; 0.0 (the default)
  passes every attribute through unwrapped. A rate outside `[0, 1]` or a cap below 1 is
  `INVALID_INPUT`. Metrics: `eval_online_samples_total{outcome}`,
  `eval_online_fact_errors_total`, `eval_online_pass_rate`.
- Python routing: adaptive execution, escalation and sticky plans (`techai-webutils`
  0.20.16). A `Plan`'s directives are applied per call: the context strategy trims the
  history, the reasoning level reaches an endpoint whose new `Capabilities.reasoning` is set
  (new `LLMConfig.reasoning_level`), and the plan's cost and latency caps only tighten the
  policy's. `routed.escalation` (`EscalationSettings`; off by default) starts a flagged or
  unsure plan at the next-stronger endpoint, and with `check: overlord` runs the injected
  `RouteChecker` on the draft (bounded, fail-open, never logged), re-running a rejected one
  once one step up. `routed.plan_cache` (`PlanCacheSettings`: `noop` or `redis` over the KE
  `Cache`) keeps a conversation on its plan, keyed by class, needs and policy version
  (`RoutingPolicy.version`, new), and invalidated per org by generation. `RouteContext`
  gains `conversation_id` (sent on the Overlord `PlanRequest`); `RouteDecision` gains
  `escalation_reason`, `check_verdict` and `sticky`. Breaking: `ChainExecutor.complete` /
  `stream` call `call(provider, ref)`, and `RoutedGatewayDependencies` /
  `RoutedGatewayConfigDependencies` moved to `routed.dependencies`.
- Python gRPC: scoped service tokens (`techai-webutils` 0.20.16).
  `service_auth(token, scoped=(ScopedToken(token=..., methods=("/pkg.Service/Method",)),))`
  admits a second calling service only to the RPC methods it names; the same token on any
  other method aborts `PERMISSION_DENIED` (an unknown token stays `UNAUTHENTICATED`). Each
  scoped token takes a `current,previous` rotation pair and is compared in constant time; a
  scoped token with no token or no method is `AppValueError` at build time.

## [0.0.94] - 2026-12-08

Go only; `techai-webutils` is unchanged.

### Added

- `foundation/pins`: `Policy.MinimumReleaseAge` and `Policy.HostRules` (a new `HostRule` type
  with `matchHost`, `hostType` and `timeout`) render as `minimumReleaseAge` and `hostRules` in
  `renovate.json`. A release cooldown holds a version back until it has been published that
  long, and a host rule lengthens the request timeout for a registry whose package documents
  exceed Renovate's 60 s default. Both keys are omitted when unset, so a policy that sets
  neither renders byte-for-byte what it did before.

## [0.0.93] - 2026-12-08

Python: `techai-webutils` 0.20.17.

### Fixed

- `clients/parsing`: an OLE2 compound file (the legacy Office container) is `XLS` only when its
  declared type or file name says spreadsheet (`xls`, `xlsx`, `application/vnd.ms-excel`);
  otherwise it is `UNKNOWN`, so a legacy `.doc` or `.ppt` parses to `unsupported_format` instead
  of failing in the spreadsheet converter as `conversion_failed`. An OLE2 file with no telling
  name, which was taken for a spreadsheet, is now unsupported too.
- `clients/parsing`: `MarkItDownParser` converts HTML whole. It removes `<head>` blocks and
  `<html>`/`<body>` tags first, because MarkItDown converts only the first `<body>` it finds: a
  page that embeds each table as its own `<html><body>` block (Federal Register pages do) kept
  its first table and lost the rest, about 90% of its text. A normal page converts to the same
  text. The path lane reads an HTML file into memory, which MarkItDown's HTML converter already
  did.
- `clients/retrieval`: the vector engine cites a passage's page from its chunk's `page_start`
  when it has no `page_number`, as the Bedrock engine already did, so an OpenSearch or Qdrant
  citation names the page a sink stored. Both engines read it through the new
  `core.interfaces.retrieval.passage_page`.

## [0.0.92] - 2026-12-07

### Added

- `core.domain`: `page_index(spans, offset)` and `page_range_of(spans, start, end)`, and
  `core.interfaces.chunker.with_page_ranges(chunks, spans)`. They turn offsets in a parsed
  document's Markdown into the pages they sit on (the last page starting at or before an offset; a chunk's last page from
  `end - 1`; `None` with no spans or a negative offset) and stamp those pages onto the chunks a
  chunker left unranged, without mutating them. The `page_range` chunker now uses `page_index` and
  `page_range_of` in place of its private lookup, with unchanged output. Python only: Go has no
  document page spans.
- `core.interfaces.messaging`: `KeyedPublisher.publish_keyed(..., *, group=None)` and
  `publish_batch_keyed(..., *, groups=None)` (a list parallel to the items; a wrong length is
  `INVALID_INPUT`), and `MESSAGE_GROUP_METADATA`. `clients/messaging`: `SQSConfig.fair_queues`,
  the topics whose queue is an SQS fair queue; a keyed publish to one sends its group, else its
  key, as `MessageGroupId`, matching Go's outbox sink `FairQueues`. The memory backend records the
  group and the decorated publisher forwards it. Existing callers are unchanged: both arguments
  are keyword-only and default to grouping by key, and no group id is sent unless a topic is
  named in `fair_queues`.
- `core.domain`: `score_parse(doc, *, has_tables, chunk_pages=None, baseline_chars=None)` and
  `regressions(score, baseline, tolerance=DEFAULT_TOLERANCE)`, with `ParseQuality` and
  `MERGED_WORD_LETTERS`. They score a parse on `(cid:N)` placeholders, unreadable characters,
  run-together words, invented table rows, page coverage and length against a baseline, and name
  the signals worse than a pinned baseline (zero stays zero; others may worsen by 5%). Python
  only: the parsers it scores are Python.

### Changed

- Integration fixtures (Go `tests/fixtures/dbtest/elasticmq`, Python `tests/integration`) run
  `softwaremill/elasticmq:1.7.1`, up from 1.6.6, which rejects a `MessageGroupId` on a standard
  queue; 1.7.1 accepts it, as SQS fair queues do.

### Fixed

- `clients/parsing/isolated`: `MarkItDownParser` indexes every PDF from its pymupdf page text, one
  block per page, on the bytes (`parse`), path (`parse_path`) and page-range (`parse_pages`)
  lanes; markitdown converts a PDF only when pymupdf extracts no pages. markitdown's PDF output ran
  the words of tightly typeset text together and wrote `(cid:N)` placeholders, and the 0.0.82
  fallback (page text when the Markdown held under 80% of its words) missed it, because the
  run-together text kept nearly as many tokens; the fallback (`_prefer_page_text`) is removed. Page
  text is NFKC-normalized after the Private Use Area glyphs are spelled, so ligatures, full-width
  forms and superscripts index as the text a query types. Breaking for a consumer that relied on
  it: the Markdown tables pdfplumber recovered from a PDF no longer appear; parse a PDF whose
  tables matter with the layout parser.

### Security

- `python/techai_webutils/uv.lock`: `filelock` 4.2.4 → 4.3.3, which fixes the 30 advisories
  osv-scanner reports against 4.2.4 (5 Medium, 25 Low; e.g. GHSA-22wc-j8c9-7gxg).

`techai-webutils` 0.20.15.

## [0.0.91] - 2026-12-05

### Added

- `clients/outbox/sqs`: the sink sends a record's W3C trace context and enqueue time. The record
  attributes `types.OutboxTraceParentAttribute` (`traceparent`) and
  `types.OutboxTraceStateAttribute` (`tracestate`) ride as the same-named String message
  attributes when non-empty, so the SQS subscriber's `tracer.Extract` continues the trace of the
  request that wrote the record; a non-zero `CreatedAt` rides as `enqueued_at`
  (`interfaces.EnqueuedAtAttribute`), in UTC with `interfaces.EnqueuedAtLayout`
  (`time.RFC3339Nano`), which the subscriber hands the handler in `Message.Metadata` so a
  consumer measures lag from the write, not the relay's send. A message carries at most seven of
  SQS's ten attributes. The S3 sink is unchanged: its archive objects are not consumed by a
  handler.
- `foundation/logger`: context-scoped log attributes. `logger.WithAttrs(ctx, key, value, …)`
  (also `logctx.WithAttrs`) returns a child context whose attributes every line logged with it
  carries, through `Logger.WithContext` (both kinds) and the shared `logctx` handler for a
  `*slog.Logger` given the context; `logger.Attrs(ctx)` reads them back. Rebinding a key replaces
  its value, and at most `logger.MaxContextAttrs` (16) keys are kept.
- `client.Base.Lifetime`: opens a stream as one operation observed for the stream's whole life
  (span, metrics and log line end when the caller's `end(err)` runs or the context ends), with the
  open gated as `Open` gates it. `decorate.Subject.Gated()` runs an operation on its gates only
  (no retry, timeout or observability layers).

### Changed

- `clients/rpc/grpc/interceptors`: a gRPC stream's client span, `client_*` series and log line
  now cover the whole stream, ending when `RecvMsg` returns `io.EOF` or an error, when a
  non-server-streaming call's response arrives, or when the stream's context ends, and record the
  final status's code. Before, they covered only the open. The open keeps its semantics: never
  retried, the timeout bounds only the open, and the bulkhead, breaker and rate limit admit only
  the open. `client_operation_duration_seconds` for a stream method now measures the stream.

## [0.0.90] - 2026-12-01

### Added

- Chart engine: derived measures. `core/types.FieldRef` gains `Expr` (wire key `expr`),
  `IsDerived` and an `Expr`-based `Key`. `chartspec.ParseExpr` parses `+ - * /`, unary `+` and
  `-`, parentheses, decimal numbers (no digit separators or hex, octal or binary forms) and
  `agg(field)` calls (any aggregate but `count_distinct`, over a field name that is a Go
  identifier and not a keyword); `Expr.Refs` lists the inputs and `Expr.Eval` computes the value
  after the group-by, giving no value on a missing input, a zero divisor or a non-finite result.
  `Parse` checks each input against the cube, `Compile` adds the inputs to the query as measures
  and the parsed expressions to the new `Plan.Derived` (keyed by `FieldRef.Key`), a derived ref
  is quantitative for mark inference, and `Encode` carries `expr` as a scalar member, so a spec
  without one keeps its hash. A derived ref cannot be a sort key, a drill target, a detail field
  or a colour, size or shape encoding.
- `chartspec.Complement`: complementary suppression over a pane's cells. A row is the cells
  whose `Key` agrees on all but its last element; in a row with exactly one suppressed cell
  beside visible ones, the visible cell with the smallest `Count` is hidden too. The guarantee
  is per row: a column marginal published elsewhere can still back out a hidden cell.

### Changed

- `chartspec.ApplyMinCell`, and so `Plan.Shape`, now apply `Complement` after the floor: a row
  with one cell under `min_cell` also hides its next-smallest cell, so the hidden value
  cannot be recovered from the row total. Charts that showed
  that cell before now show it suppressed.

## [0.0.89] - 2026-11-28

### Added

- `foundation/schemagen`: `DocsConfig.GoDirs` names extra Go packages whose config structs are
  documented beside the `config/schema` ones. Each exported struct becomes a section keyed by
  its `mapstructure` tags, with the field and struct doc comments as descriptions, so an app's
  own config package reaches the generated configuration reference.

### Fixed

- `clients/codebase/fs`: a path that vanishes between the walk listing it and reading it (a
  generator deleting a temp directory beside the walk) is skipped instead of failing `List`. A
  missing root, and every other walk error, still fails.

## [0.0.88] - 2026-11-27

### Added

- Content-addressed store: `core/types` gains `Hash`, `Domain`, `Node`, `NodeKey`,
  `PutResult`, `RefKey` and `RefMove`; `core/interfaces` gains `NodeStore` (insert-only
  `Put`/`Get` of a node under its hash) and `RefStore` (a named pointer moved by
  compare-and-swap, where losing the race is `false` with no error). `foundation/cas` hashes
  any JSON value as SHA-256 over `domain ‖ 0x00 ‖ JCS (RFC 8785) canonical bytes`, so key order
  and whitespace never change a hash and two domains never collide. `stores/cas` is the
  `Kind` factory (`stub` default, `postgres`) with a `schema.sql` and configurable table
  names; a write joins the transaction `stores/sqltx` bound to the context. Conformance suites
  for both interfaces ship in `tests/fixtures/castest`, and mocks in `tests/mocks`.
- Outbox relay sets: `core/interfaces` gains `OutboxRelay` (one pass, `RunOnce`), which
  `workflows/outbox.Relay` satisfies, with a generated mock. `workflows/outbox` gains
  `RelaySetConfig` (a list of `LaneConfig` rows: lane, sink, poll interval and per-field
  `RelayConfig` overrides of the defaults), `NewRelaySet` (one relay per lane partition,
  named `<lane>-<partition>`, over shared `RelaySetDeps`) and `RelaySet.Group`, which runs
  every relay on a `workflows/loop` ticker. A bad row is `CodeInvalidInput` naming
  `lanes[i]`. `dario.cat/mergo` (BSD-3, already in `go.sum`) is now a direct dependency.
- Chart engine: `core/types` gains the `cell` mark, `Stack` (`zero`, `normalize`, `diverging`)
  and `Reduce` (`percent_of_total`, `min_cell`) on `ChartSpec`, encoded as scalar members of the
  spec node so existing roots keep their hashes. `listquery.Field` gains `WithPolarity` and
  `Polarity`, and `chartspec.Compile` checks a cell mark's shelves and a diverging stack's colour
  dimension. `chartspec` gains `Cell`, `ApplyMinCell`, `PercentOfTotal`, `StackCells`/`Segment`
  and `(*Plan).Shape`, which apply the privacy floor, the share and the stack in that order.
  `core/interfaces` gains `CountSource` (the population the floor is checked against), with a
  generated mock.
- Error taxonomy: the `FAILED_PRECONDITION` code (HTTP 400, gRPC 9, never retried) in Go and
  Python, with `FailedPreconditionError`, and its mapping in the connect principal interceptor,
  the rpc wire boundary and the console report. The retry layer treats it as non-retryable.

`techai-webutils` 0.20.14 (adds `FAILED_PRECONDITION` and `FailedPreconditionError`).

### Changed

- `foundation/chartspec` computes `Node.Hash` through `cas.Sum`; every hash is unchanged.

## [0.0.87] - 2026-11-25

### Added

- gRPC client periodic DNS re-resolution: the Go `clients/rpc/grpc` `ClientConfig` gains
  `ResolveInterval`. With `round_robin` and a positive interval, the client dials through a
  `dnspoll` target scheme served by a polling resolver (`NewDNSPollingResolver`) that re-runs
  the DNS lookup every interval and pushes the address set to gRPC, so it picks up pods added
  by a scale-up without waiting for a connection to break — gRPC's built-in dns resolver
  re-resolves only on a connection failure. The zero value (the default) is off and leaves the
  target untouched; the knob has no effect with `pick_first`.
- Connect server connection-age limiter: the Go `transport/connect` package gains
  `NewConnAgeLimiter(maxAge, grace)`, an `http.Server` `ConnState` hook that closes a
  connection once it is older than `maxAge` the next time it goes idle (no in-flight request is
  cut), or force-closes it `maxAge+grace` after it was accepted, with per-connection jitter so
  reconnections stagger. A Connect server runs over net/http, which cannot send the HTTP/2
  GOAWAY the `transport/grpc` `MaxConnectionAge` uses, so bounding a connection's life this way
  is how its clients — in any language, including Python — are made to re-resolve DNS and pick
  up scaled-up pods. A non-positive `maxAge` returns nil, leaving `http.Server.ConnState` unset
  (today's behaviour: a connection lives until the pod dies).

`techai-webutils` 0.20.13 (unchanged; this release is Go-only).

## [0.0.86] - 2026-11-25

### Fixed

- JSON:API custom-verb routes: a google.api.http custom-verb path (`/v1/campaigns/{campaign_id}:launch`)
  now matches in both route lookups. Before, the middleware's runtime matcher
  (`foundation/jsonapi` `Config.MatchRoute`) and the OpenAPI converter's operation lookup
  (`foundation/openapi`) took only a whole `{param}` segment as a parameter. A `{param}:verb`
  segment matched neither, so the gateway passed the handler's raw body through while the
  converter fell back to the by-property resource envelope, and the generated client expected a
  `data` member that never arrived. A `{param}:verb` template segment now matches a non-empty
  value followed by the same `:verb`, and counts as a literal, so it beats the plain `{param}`
  instance route.

## [0.0.85] - 2026-11-24

### Added

- gRPC client-side load balancing: the Go `clients/rpc/grpc` `ClientConfig` and the Python
  `clients/rpc/grpc` `ChannelConfig` gain a `load_balancing` knob (`pick_first`, the default
  and gRPC's own behaviour, or `round_robin`). `round_robin` installs the round-robin service
  config so a client dialing a multi-address target (a headless Kubernetes Service) spreads
  calls across every resolved backend instead of pinning to one. An unrecognised value fails
  loudly with a coded `InvalidInput` error.
- gRPC server connection-age recycling: the Go `transport/grpc` `ServerConfig` gains
  `MaxConnectionAge` + `MaxConnectionAgeGrace`, and the Python `controllers/grpc` `ServerConfig`
  gains `max_connection_age_ms` + `max_connection_age_grace_ms` (0, the default, keeps a
  connection until the pod dies). A non-zero age makes the server send GOAWAY, so a round-robin
  client re-resolves DNS and picks up pods added after it first connected.

`techai-webutils` 0.20.13.

## [0.0.84] - 2026-11-24

### Added

- Config loader: a `secrets.d/` credential-tree layer, in both the Go viper loader and the
  Python loader. After `secrets.yaml` and below the environment bindings, each regular file
  under `<config dir>/secrets.d/` is merged as one config value whose key is the file's path
  below `secrets.d/` (`secrets.d/database/password` sets `database.password`); the value is the
  file's contents with one trailing newline trimmed. A missing `secrets.d/` adds no layer; an
  unreadable file fails startup with a coded internal error. A Kubernetes projected Secret
  volume's `secrets.d` entry is a symlink into kubelet's `..data` directory, so the loader
  resolves it before walking. Environment variables still take precedence, so Compose and local
  runs are unchanged. This lets a workload read its credentials from files rather than
  environment variables.

`techai-webutils` 0.20.12.

## [0.0.83] - 2026-11-23

### Added

- Python LLM: `LlmConfig.sampling` and `LlmConfig.thinking` (`core.types.llm.LlmThinking`) for
  Bedrock models that reject sampling parameters and think by default (the Claude 5.5 family).
  `sampling=False` omits `temperature` from every Converse request; `thinking=disabled` sends
  `additionalModelRequestFields` `thinking: {type: disabled}`. Both apply to `model` and
  `fallback_model` alike, so a fallback must be of the same family. The defaults (`True`,
  `default`) send what they sent before.
- Python parsing: PDF text at Private Use Area code points is spelled. A typeset book's `c_t`
  and `T_h` ligatures, small caps and oldstyle figures used to index as PUA characters ("fact"
  became "fa" plus U+E053). `clients.parsing.isolated.glyphs.glyph_table` maps each to the text
  its glyph name spells, through the embedded font's cmap (fontTools, now in the `parsing`
  extra) or the Adobe legacy glyph list, and `MarkItDownParser.parse`, `parse_path` and
  `parse_pages` apply it to the Markdown and every page. With OCR on, `PageOcr.read_glyphs`
  reads the glyphs no name spells from their rendered images (`MarkItDownParser.render_glyphs`,
  in the bounded child at `PageOcr.glyph_dpi`), at most 64 per document, keeping a one-to-four
  character answer and never failing the document. A consumer that installs markitdown and
  pymupdf without the `parsing` extra must add `fonttools`; without it the text is left as
  parsed, with a warning. The `layout` parser does not map glyphs.
  Documents already indexed keep their PUA text until they are re-parsed.

### Fixed

- `CHANGELOG.md`: a stray merge-conflict marker above the 0.0.79 entry is removed.

`techai-webutils` 0.20.11.

## [0.0.82] - 2026-11-23

### Fixed

- Python parsing: a PDF whose markitdown Markdown lost its word spacing now indexes its pymupdf
  page text instead. markitdown switches a whole PDF to pdfplumber when one page looks like a
  form or a table, and pdfplumber ran the words of tightly typeset text together (a 468-page
  typeset book kept 96,506 of its 191,015 words). `MarkItDownParser.parse` and `parse_path`
  replace Markdown holding under 80% of the page text's words with the page text, and log a
  warning with both counts. `techai-webutils` 0.20.10.

## [0.0.81] - 2026-11-23

### Fixed

- Go JSON:API errors: `jsonapi.TransformError` carries a `google.rpc.ErrorInfo` from the
  Connect error body's `details` into the error object's `meta.errorInfo` (`reason`,
  `domain`, `metadata`; `foundation/jsonapi.MetaErrorInfo`), so a REST caller can tell a
  refusal by its reason as a Connect caller can. Other detail types are not carried, and an
  error with no ErrorInfo has no `meta`. The generated OpenAPI `JsonApiError` schema
  documents the optional `meta` member.

## [0.0.80] - 2026-11-22

### Fixed

- Go report: a failed step's failure block keeps Terraform `Error:` diagnostics (bare, inside
  the `│` box, or behind a terragrunt log prefix). Terraform prints them to stderr after the
  plan's stdout, so the first ten stdout lines used to fill the block and hide the error.

## [0.0.79] - 2026-11-22

### Fixed

- Go procedures: a step skipped by its `when` guard now reports its interpolated name, as a
  run step does (`kube context "{env}"` reads `kube context "staging"`). A name that names an
  `each` item keeps its template, since the items are not resolved for a skipped step.

## [0.0.78] - 2026-11-21

### Added

- Trace sampler kinds: `tracing.sampler` (Go; Python `TelemetrySettings.trace_sampler`, env
  `TRACE_SAMPLER`) is `ratio` (the default, unchanged) or `link_aware`, which also samples a
  root span holding a link to a sampled span, so a batch span is never dropped while a trace it
  links to is kept. Go `oteltracer.NewSampler`, `tracer.WithSampler`; Python
  `foundation/tracer.build_sampler`, `LinkAwareSampler`, `TracerConfig.sampler`. An unknown
  kind fails the build. `setup_observability` (the v1 keyword bootstrap) stays `ratio`; use
  `start_observability` for another kind. `techai-webutils` 0.20.9.
- Outbox wake on commit: the postgres outbox store's `NotifyChannel` makes `Enqueue` run
  `pg_notify` inside the enqueuing transaction (payload `<lane>` or `<lane>:<partition>`),
  so the notification is delivered on commit only. New `core/interfaces.OutboxWaker` and
  `core/types.OutboxWake`, and `clients/outboxwake` (`none` stub default, `pg_notify`): a
  dedicated `LISTEN` connection with non-blocking sends, a wake-all after every reconnect
  (backoff with full jitter), and `outbox_wake_total{source}` / `outbox_wake_connected`.

## [0.0.77] - 2026-11-21

### Fixed

- Python isolated parsing: a service can now stop every parse child from re-importing
  its own main module. CPython starts a forkserver child by re-running the parent's main
  module as `__mp_main__`, so a child of a service's console script imported the whole
  service (seconds) before parsing. `ParserConfig.preload_modules` names extra modules
  the forkserver imports once (pass the service's `<package>.__main__`), and the
  default preload now includes the isolated module itself, so a child unpickles its
  target without importing anything. `techai-webutils` 0.20.8.

### Added

- Python isolated parsing: `configure_forkserver_preload(modules)` and
  `warm_forkserver()` (starts the server and its preload imports at boot, off the first
  parse); `run_isolated(..., on_start=)` reports each child's start time; and
  `parser_from_config(..., metrics=)` records it as the `parse_child_start_seconds`
  histogram, labelled by `operation`. `LayoutParser` keeps `spawn` (Docling is not
  fork-safe); its docstring now says its children always pay the main-module import.
- Go outbox relay: the `outbox_delivery_seconds{lane}` histogram records each sent
  record's time from its write (`CreatedAt`) to its delivery. `outbox_lag_seconds` is
  sampled after a run drains the lane, so it read about 0 and never showed the poll wait.

## [0.0.76] - 2026-11-21

### Fixed

- Python Bedrock sink: a `kb_units` write no longer deletes the document's other
  versions. It deletes only stale files inside its own version directory, so the
  superseded version's units stay until the caller's reconciler has deleted their
  Knowledge Base entries (which outlive the files) and then removes them. Deleting them
  at once left the reconciler nothing to find, and the old version's text stayed in the
  Knowledge Base and kept being cited. `chunk_files` writes are unchanged: they still keep
  only what they write. `techai-webutils` 0.20.7.

## [0.0.75] - 2026-11-20

### Fixed

- Python Bedrock sink: a `kb_units` sidecar now carries the chunk's own metadata, as a
  `chunk_files` sidecar does; it used to keep only the page range, so a chunk field a
  retriever filters or cites on never reached Bedrock. In both layouts the organization
  field, `document_id` and `content_hash` are written last, so a chunk or document
  metadata field of the same name can no longer replace them (a `chunk_files` chunk
  field used to).

### Added

- Python retrieval: the `FilteringRetrievalEngine` "retrieval passages filtered" log
  gains `top_score` (the best retrieved score, `None` when nothing was retrieved), and
  each dropped passage logs "retrieval passage dropped" at debug with its `document_id`,
  `score` and the rejecting `policy`. `techai-webutils` 0.20.6.

## [0.0.74] - 2026-11-20

### Fixed

- Python parsing: `MarkItDownParser.parse` and `parse_path` fail a document that resolves to
  PDF from its declared type or extension but has no `%PDF-` header in its first KiB, with
  `conversion_failed: not a readable PDF (no %PDF- header)`, before conversion. MarkItDown
  used to read such bytes as plain text, so a non-PDF uploaded as `application/pdf` indexed
  as if it were the PDF. New `detect.has_pdf_header`. `techai-webutils` 0.20.5.

## [0.0.73] - 2026-11-20

### Fixed

- Python Bedrock sink: `BedrockSink.write` refuses an empty chunk list with `AppValueError`
  (`INVALID_INPUT`) before any storage call. A zero-chunk write kept no files, so it deleted
  the document's previous version and, under `kb_units`, wrote a manifest of zero units,
  leaving a document indexed with no text. `techai-webutils` 0.20.4.

## [0.0.72] - 2026-11-19

### Fixed

- Python retrieval: duplicate collapsing (`RetrievalConfig.collapse_duplicates`) keeps the
  best-scored member that carries a document name, falling back to the best-scored member,
  so an older copy indexed without a name no longer wins the group and leaves the citation
  untitled. `also_in` names the displaced copy first; the kept passages stay in score order.
  `techai-webutils` 0.20.3.

## [0.0.71] - 2026-11-18

### Fixed

- Python chunking: the `page_range` chunker no longer loops forever when the page spans
  leave a gap (text no page claims, such as a page `page_spans` could not locate); that text
  becomes its own chunk and the chunker moves on.
- Python page OCR: `PageOcr` always returns the page join as the markdown (each non-blank
  page's text, separated by a blank line), so a whole-document parse and a page-range parse
  come back in the same shape. `OcrConfig` rejects a `dpi` below 1 at construction, and the
  render's temp file is made off the event loop.
- Python vision and embedding: the lazy Bedrock runtime clients open their SDK client once,
  under a lock, so concurrent first calls no longer open (and leak) one client each.
- Python vision: `clients.vision.decorated.decorate` passes `async with` through to a managed
  inner client, so the decorated Bedrock client closes its SDK client on exit.
- Python parsing: `IsolatedParser.page_count` reads the file's first bytes, so a PDF saved
  without a `.pdf` extension counts its pages instead of 0.
- Tests: the isolated parser's paging and OCR tests fork the parse child, so they run in the
  integration suite now. `techai-webutils` 0.20.2.

## [0.0.70] - 2026-11-18

### Added

- Go Bedrock Agent client: `clients/aws/bedrockagent.API` gains
  `ListKnowledgeBaseDocuments` (one page of a data source's documents and their ingestion
  status) and `DeleteKnowledgeBaseDocuments` (a batch of a data source's documents), so a
  consumer can sweep a data source and delete the documents it no longer wants. Both run
  through the client tier as `list_knowledge_base_documents` and
  `delete_knowledge_base_documents` and retry, since a replayed delete removes nothing more.
  The stub lists no documents and deletes nothing. The generated mock is regenerated. Go
  only; `techai-webutils` is unchanged.

## [0.0.69] - 2026-11-17

### Fixed

- Python S3 storage: `S3StorageClient.list_objects` now follows every truncated
  `ListObjectsV2` page through its continuation token. It used to read only the first page, so
  any prefix holding more than 1,000 objects came back short, and callers that dedupe or clean
  up from the listing (the Bedrock sink among them) missed every key past the first page.
  `techai-webutils` 0.20.1.

## [0.0.68] - 2026-11-17

### Added

- Python vision: `clients.vision` builds the `VisionClient` that page OCR reads scans through.
  `VisionKind` has `stub` (the default; it returns empty text) and `bedrock`. `bedrock` sends one
  bedrock-runtime `Converse` call per page, with the PNG and an instruction, at temperature 0, and
  works with any image-capable model. `VisionConfig` sets `region`, `timeout_seconds`,
  `max_tokens` and `instruction`. A reply that stops at `max_tokens` fails with `INTERNAL`
  instead of returning part of a page. `clients.vision.decorated.decorate` runs each page
  through the client tier. `techai-webutils` 0.20.0.

### Fixed

- Python Bedrock embedding: `LazyBedrockRuntime` now opens bedrock-runtime with its
  `timeout_seconds` as the connect and read timeout. It used to build that config and never
  pass it to the SDK, so every call ran on botocore's 60 s default.

## [0.0.67] - 2026-11-17

### Added

- Python parsing: `IsolatedParser` is a `PagedParser` (`page_count`, `parse_pages`; pymupdf in the
  bounded child), so large PDFs parse in page ranges with the default `isolated` kind too.
- Python parsing: page OCR for scans. `IsolatedParser(ocr=…)` and `parser_from_config(config,
  ocr=…)` read the pages of a PDF that have no text layer through a vision model: `PageOcr`,
  `OcrConfig`, `OcrKind` (`none`, the default, and `bedrock`) and `ocr_from_config`
  (`clients.parsing.isolated.ocr`), and the `VisionClient` contract (`core.interfaces.vision`).
  One call per blank page, in page order; a failed page fails the document naming it. Without
  `ocr`, parsing is unchanged.
- Python chunking: `ChunkerKind.page_range` (`clients.chunking.page_range.PageRangeChunker`)
  cuts a paged document into runs of up to `ChunkerConfig.unit_pages` pages, at a heading, else a
  paragraph break, else the page end, repeating `overlap_pages` pages into the next chunk.
  `StructuredChunk` gains `page_start` / `page_end`; `core.domain.page_spans(document)` gives the
  page offsets it reads. The factory refuses `unit_pages < 1` and an out-of-range overlap.
- Python Bedrock sink: under `kb_units` each unit's sidecar carries `chunk_index` and the chunk's
  `page_start` / `page_end` as integers, and the write uploads `manifest.json` (content hash and
  unit count) into the version directory last. `unit_prefix(prefix, org, document_id,
  content_hash)` names that directory.
- Python Bedrock retrieval: a passage with no `page_number` takes its page from `page_start`
  (`"7"` or `"7.0"`).

### Breaking

- Python Bedrock sink: `layout: kb_units` writes one unit per chunk instead of packing contiguous
  chunks up to `max_unit_bytes`; a chunk over `max_unit_bytes` now fails the write with
  `INVALID_INPUT` before anything is uploaded. A consumer relying on packed units re-chunks to
  sizes under the limit (the `page_range` chunker is built for this).

### Changed

- `techai-webutils` 0.19.0.

## [0.0.66] - 2026-11-17

### Changed

- Logging, schema v2 only: the legacy keys are renamed to the unified ones, in Go
  (`logctx` handler, both `zap` and `stdlib`) and Python (`configure_logging`'s v2 chain).
  `duration` and `elapsed_seconds` become `duration_seconds` (a Go `time.Duration`
  becomes float seconds, so the stdlib backend no longer logs nanoseconds), and
  `grpc_port` becomes `port`. Keys bound with `With` / `bind` are renamed too. v1 output
  is unchanged. A v2 consumer's query on the old keys moves to the new ones.
- Metrics: the shared duration histogram buckets now reach 5 min, adding 30, 60, 120 and
  300 s above 10 s (Go `core/types.DefaultDurationBuckets`; Python's new
  `core.types.histogram_buckets.DEFAULT_DURATION_BUCKETS`, which replaces the three
  private copies in `foundation/decorate`, `controllers/grpc/interceptors/observe` and
  `foundation/middleware/http_observability`). Operations slower than 10 s no longer all
  land in `+Inf`. Each `*_duration_seconds` series gains four `le` buckets; quantiles
  over those histograms shift for observations above 10 s.
- `techai-webutils` 0.18.0.

## [0.0.65] - 2026-11-16

### Fixed

- `tests/fixtures/dbtest/minio`: `NewTestMinIO` now returns only once MinIO accepts
  writes. It waited on `/minio/health/ready`, which answers 200 before the object layer
  initializes, so on a loaded host the first CreateBucket could fail with 503
  `XMinioServerNotInitialized`. It now waits on the new exported `WriteQuorumPath`
  (`/minio/health/cluster`), which answers 503 until write quorum. A consumer that retried
  its first write around the fixture can drop the retry. An image passed to `WithImage`
  must serve that path.

## [0.0.64] - 2026-11-15

### Fixed

- `clients/toolchain`: an Installer can now leave its caller's process environment alone.
  Its PATH, GOBIN/GOPATH, LOCALAPPDATA and GOTOOLCHAIN reads and writes go
  through an injected `toolchain.Environment` (`Getenv`/`Setenv`), set with the new
  `WithEnvironment` option; the default is still the process environment, so behaviour is
  unchanged for a caller that sets nothing. A test that runs `Provision` or `InstallSet` in
  parallel injects its own environment, so it no longer races another test reading PATH.
  `AddToPathIfMissing` keeps its signature and still extends the process PATH; the
  `PathResolver` still reads the process PATH. The generated mocks gain `MockEnvironment`.

## [0.0.63] - 2026-11-15

Python: `techai-webutils` 0.17.0 (0.16.0 published `run_eval` alone).

### Added

- Log schema v2, opt-in in both languages (ARCHITECTURE.md#logging): an RFC 3339 UTC
  millisecond `timestamp`, a `dir/file:line` `caller`, `service` and `env` on every line, a
  logged error flattened to its message string beside its `error_code` (`UNKNOWN` when
  uncoded), and a `stacktrace` at error level. Go: `logger.SchemaV2` with `WithSchema`,
  `WithService`, `WithEnv` and the `logging.schema` config key; both `zap` and `stdlib` emit
  it. Python: `foundation.logger.schema.LogSchema`, passed to `configure_logging(schema=...)`
  or `start_observability(schema=...)`, and the `logging_schema` setting; under v2 a warning
  is `warn`, an `exc_info` exception folds into `error`/`error_code`/`stacktrace`, and stdlib
  library lines share the schema. v1 stays the default; an unknown schema fails boot with
  `INVALID_INPUT`.
- Python `services/eval_runner.run_eval(dataset, system, graders, evaluator, *, baseline=None)`
  runs every case of a `Dataset` through the system under test, grades it with the `Evaluator`,
  and returns the `EvalReport`: pass rate, mean score, each grader's mean score, and the cases
  that passed in the baseline and fail now. Cases run one at a time in dataset order. A baseline
  from another dataset version fails `INVALID_INPUT` before any case runs.
- `EvalReport.results`: every case's `EvalResult` in dataset order (defaults to `()`), so a report
  can serve as the next run's baseline.

### Changed

- **Breaking (Go):** `logger.NewFromConfig`, `zap.New` / `zap.NewSlog` and `stdlib.New` /
  `stdlib.NewSlog` take `*Config`, and `logger.Config.ToOptions` has a pointer receiver.
  Pass `&cfg` where a value was passed.

### Fixed

- Go `foundation/logger/stdlib`: the `caller` source now points at the code that called the
  logger, not the logger's own wrapper.
- Python `clients/kb_ingestion/bedrock`: `get_ingestion_job` codes its failures. A
  `ResourceNotFoundException` (Bedrock no longer knows the job) raises `NotFoundError`, so a
  caller can end its record of the job; any other failure goes through
  `botocore_error_to_app_error` instead of escaping as a raw `ClientError`. The
  `KnowledgeBaseIngestor.get_ingestion_job` contract documents the `NotFoundError`.

## [0.0.62] - 2026-11-14

### Added

- `go/transport/connect/peek`: `Unary(spec, stream)` lets a connect-go v2 server interceptor read
  a unary request before the handler does. It decodes the request as the method descriptor's
  input type and returns a stream whose first `Receive` replays it, including any rewrite the
  interceptor made. A procedure with no protobuf schema fails `CodeInternal`.

## [0.0.61] - 2026-11-14

Python: `techai-webutils` 0.15.0.

### Added

- Resilience metrics in both languages (`ARCHITECTURE.md#resilience-metrics`). Eleven
  `resilience_*` series labelled `{tier, name, …}`: `retries_total`, `retry_exhausted_total`,
  `breaker_state`, `breaker_transitions_total`, `rejections_total{reason}`, `timeouts_total`,
  `bulkhead_limit`, `throttle_rejection_ratio`, `hedges_total{outcome}`,
  `dead_letters_total{outcome}` and `duplicates_total`. `taxonomy/resilience-metrics.yaml` is the
  one source: `go generate ./go/foundation/resilience/series/...` (`go/tools/resmetrics`) renders
  the Go `series.Recorder` and the Python `foundation/resilience/series.py`, and the Go unit suite
  fails on drift or on a series missing from `ARCHITECTURE.md`.
- The retry, circuit-breaker, bulkhead, rate-limit and timeout layers record their events per
  operation when the component's metrics layer is on, and write one Warn when a breaker opens and
  when retries are exhausted when its logging layer is on. Go reports through
  `series.Observer{Recorder, Logger, Tier, Name}` (`decorate.Observer` is an alias); Python through
  `foundation.resilience.observer.Observer`.
- Standalone primitives record under tier `standalone` when handed a recorder. Go:
  `retry.WithRecorder`, `ratelimiter.WithRecorder`, `bulkhead.WithRecorder`,
  `channel.Config.Recorder`,
  `keyed.Config.Recorder`, `adaptivethrottle.Config.Recorder`, `hedge.WithRecorder`,
  `reswire.WithMetrics(metrics, name)` for `reswire.NewHedge` / `NewAdaptiveThrottle`,
  `deadletter.Queue.WithRecorder` and `dedup.Memory.WithRecorder`. Python: a `recorder` keyword on
  `ExponentialRetrier`, `retry_transient`, `retry_transient_async`,
  `per_key_rate_limiter_from_config` and `hedger_from_config`; `with_recorder` on
  `TokenBucketRateLimiter`, `InMemoryRateLimiter`, `RedisPerKeyRateLimiter`, `SemaphoreBulkhead`,
  `AdaptiveBulkhead`, `AdaptiveThrottler`, `DeadLetterQueue` and `MemoryDeduplicator`; and
  `with_observer` on `CircuitBreaker` and `AsyncCircuitBreaker`.
- Go `circuitbreaker.IsOpen(err)` (and `gobreaker.IsOpen`) reports a breaker rejection.

### Changed

- Go: **breaking.** `decorate.Build(tier, name, layers, collaborators)` takes the tier's name
  first. `NewRetry`, `NewTimeout`, `NewCircuitBreaker`, `NewBulkhead`, `NewSheddingBulkhead` and
  `NewRateLimit` take an `Observer` as their last argument (pass the zero value, `var obs
  decorate.Observer`, to report nothing). `circuitbreaker.Config` and `gobreaker.Config` gain
  `Observer *series.Observer`; the retrier, limiter, bulkhead, hedge and throttle `Config`s gain
  `Recorder *series.Recorder`. Every new field is wired in code (`yaml:"-" mapstructure:"-"
  json:"-"`).
- A component whose metrics layer is on and that has a resilience layer now asks its metrics
  provider for the `resilience_*` series (Go and Python). A consumer test with a strict metrics
  mock on such a component must accept them; a component with no resilience layer asks for none.
- Python: **breaking.** `foundation.decorate.decorations.build(tier, name, layers, collab)` takes
  the tier's name first. The resilience layers (`new_retry`, `new_timeout`,
  `new_circuit_breaker`, `new_bulkhead`, `new_rate_limit`) move from `decorate/middleware.py` to
  `decorate/resilience_layers.py` (still exported from `foundation.decorate`) and take
  `observer=`.
- Python: the delay hedger names its winner by task identity, so a backup that wins is counted
  even when both attempts finish in the same loop step.
- Resilience series follow the component's metrics layer, in both languages. The Python breaker's
  `circuit_breaker_*` export, which was ungated before, now follows it too.

### Deprecated

- Python `circuit_breaker_state{dependency}` and `circuit_breaker_transitions_total{dependency,to}`
  are emitted beside `resilience_breaker_state` and `resilience_breaker_transitions_total` for this
  release and removed in the next one.

## [0.0.60] - 2026-11-14

Go only: the published Python package is unchanged.

### Fixed

- Go: `clients/secrets/file` `Put` runs its `git check-ignore` write guard on the
  symlink-resolved path, so a credential directory symlinked into another checkout (a git
  worktree sharing the main checkout's `.secrets/`) is checked against the repository that
  holds it instead of being refused as "outside repository".

## [0.0.59] - 2026-11-14

Go only: the published Python package is unchanged.

### Changed

- Go: **breaking.** The Connect transport moves to connect-go v2 (`connectrpc.com/connect/v2`
  v2.0.2) and `connectrpc.com/validate` v0.9.0; no file imports connect v1, and a depguard rule
  (`connect-v2-only`) keeps it out. A consumer regenerates its Connect code with the v2
  `protoc-gen-connect-go` and runs `connect-go-v2-migrate` before bumping to this version.
  - `transport/connect/interceptors.ServerOptions` is now `ServerInterceptors(name, deps, edge)
    []connect.ServerInterceptor`, passed to `connect.NewServer`; `Edge.Authn` and `Edge.Inner` are
    `[]connect.ServerInterceptor`.
  - Every server interceptor constructor returns a `connect.ServerInterceptor`, which wraps every
    RPC shape the same way: `NewAuthInterceptor`, `NewServiceAuthInterceptor`,
    `NewPrincipalInterceptor`, `NewTenantScopeInterceptor`, `TracingInterceptor`,
    `MetricsInterceptor`, `NewLoggingInterceptor`, `BudgetInterceptor` (still unary only) and
    `ValidateInterceptor` (`validate.NewServerInterceptor` with response validation).
  - `clients/rpc/connect/interceptors.ClientOptions` is now `ClientInterceptors(base)
    []connect.ClientInterceptor`, passed to `connect.NewClient`. A unary call still runs as one
    client-tier operation (retried only when the schema declares it idempotent); v2 opens a unary
    stream before sending, so the interceptor runs the open, send and receive inside the tier, one
    fresh stream per attempt.
  - `TracingInterceptor` sets `traceresponse` before the handler runs on every RPC shape: v2 flushes
    a unary response's headers when the handler sends it, so a failed unary RPC now carries the
    header too.
  - The generated `tests/mocks.MockStreamingHandlerConn` is replaced by `MockServerStream`
    (`connect.ServerStream`).

### Added

- Go `clients/rpc/wire.HeaderCarrier`: an OpenTelemetry `TextMapCarrier` over a connect-go v2
  `*connect.Header`, so trace context is read from and written to `connect.CallInfo` metadata.

### Fixed

- `ARCHITECTURE.md` no longer says `rpc.NewFromConfig` installs the Connect client interceptor; it
  builds the gRPC client only.

## [0.0.58] - 2026-11-14

Python: `techai-webutils` 0.14.0. The Go module is unchanged.

### Added

- Python direct knowledge-base ingestion (`core/interfaces/kb_ingestion.py`):
  `KnowledgeBaseIngestor.ingest_documents(*, knowledge_base_id, data_source_id, documents)`
  takes `S3Document(uri, metadata_uri=None)` values and
  `delete_documents(*, knowledge_base_id, data_source_id, uris)` takes S3 URIs; both return one
  `DocumentIngestResult(uri, status, status_reason)` per document, with Bedrock's status
  verbatim. A call takes at most `MAX_DIRECT_DOCUMENTS` (25) items and every backend refuses more
  with `InvalidInputError` before any I/O (`check_direct_batch`). The `bedrock` kind calls
  `IngestKnowledgeBaseDocuments` (content `dataSourceType: S3` with `s3.s3Location.uri`, the
  sidecar as metadata `type: S3_LOCATION`) and `DeleteKnowledgeBaseDocuments`, ten documents per
  call (the service model's maximum), and codes SDK errors through the botocore boundary, so a
  throttle is transient. The `stub` kind answers `INDEXED` / `DELETING` and records the calls
  (`ingested`, `deleted`). `RetryingIngestor` retries both calls on a transient error;
  `PollingIngestor` passes them through.
- Python `IngestionJob.documents_failed` (default 0), mapped from
  `statistics.numberOfDocumentsFailed`; a poll timeout keeps it.

### Changed

- Python: **breaking for implementers.** `ingest_documents` and `delete_documents` are abstract
  on `KnowledgeBaseIngestor`, so a consumer's own subclass or wrapper must implement them (a
  wrapper delegates them, as `PollingIngestor` does).

## [0.0.57] - 2026-11-13

Python: `techai-webutils` 0.13.0.

### Added

- Python `SourceReader` tier (`core/interfaces/source_reader.py`, `core/types/source_item.py`,
  `clients/source_reader`): reads one document body from a `SourceItem`. Kinds: `stub` (the
  default, empty bytes), `s3` (`bucket` + `key` through the injected `StorageClient`) and
  `github` (`path` at `commit` in `owner`/`repo` as App installation `installation_id`, raw
  media type). The `github` kind signs an RS256 App JWT, caches installation tokens until
  `token_refresh_margin_seconds` (default 300) before expiry, and codes failures like the Go
  connector: 404 `NOT_FOUND`, 401 `UNAUTHORIZED`, 5xx `UNAVAILABLE`, a 429 or rate-limited 403
  a `ThrottledError` carrying GitHub's `Retry-After` / `X-RateLimit-Reset` as
  `retry_after_ms`, a plain 403 `FORBIDDEN`, other statuses `UPSTREAM`. `decorate` runs `read`
  through the client tier. The new `github` extra pulls `cryptography`.
- Go `interfaces.StorageObject.Revision` (`json:"revision,omitempty"`): the source revision an
  object was listed at. The connector `github` kind sets it to the pinned commit, so a body
  reader fetches the file the listing saw; object stores leave it empty.
- Go connector kind `git` (`clients/connector/git`, `connector.KindGit`,
  `interfaces.ConnectorKindGit`): lists a mounted git work tree's tracked files and its
  untracked, non-ignored files through the injected `connector.Deps.Git` (`GitDeps.Client`, an
  `interfaces.GitClient`). `interfaces.SourceConfig.Root` names the work tree; the include and
  exclude globs apply before paging. `ETag` is the hex SHA-256 of the bytes, `Revision` HEAD's
  commit (`<commit>+worktree` when the bytes differ from HEAD's); files are read through an
  `os.Root`, symlinks and files gone since the listing are skipped. A root that is not a work
  tree, an empty `Root` and a missing GitClient are `INVALID_INPUT`.
- Python source reader kind `git` (`clients/source_reader/git`, `SourceReaderConfig.git_root`):
  reads an item's `path` under the work tree root; an empty or absolute path, or one that
  resolves outside the root (`..`, a symlink), is `INVALID_INPUT`, a missing file `NOT_FOUND`.
- Python `UnavailableError` and `ThrottledError` take an optional keyword `details`, so a
  throttle is raised with its `retry_after_ms` pushback in one expression.

## [0.0.56] - 2026-11-13

Go only: the published Python package is unchanged.

### Added

- A failed `system.Runner.Run` / `RunWithEnv` (and `system.BufferingRunner.Run`) carries the
  last 4 KiB of the command's stderr, trimmed to whole lines, as the `AppError` detail
  `interfaces.DetailStderrTail`. The stream still goes to the terminal as it ran; the error
  message is unchanged.
- A procedure's failed `stream: true` step shows that stderr tail as its row's detail, found
  through any wrapping a runner decorator adds. Before, the row had only the exit status and
  the command line, so the cause scrolled away with the stream.

## [0.0.55] - 2026-11-13

Go only: the published Python package is unchanged.

### Security

- The Python development lock (`python/techai_webutils/uv.lock`) moves `opentelemetry-api`
  and `opentelemetry-sdk` to 1.45.2 for GHSA-mf5v-w3w3-f6cg. The package's own
  `>=1.41.0` floors are unchanged.
- The Go module requires `go.opentelemetry.io/otel` (and `sdk`, `trace`, the OTLP trace
  exporter, `metric`) 1.47.0 for GHSA-q7gw-24fr-5p69; consumers' builds move to 1.47.0 with
  it.

### Changed

- `system.Runner.Run` / `RunWithEnv` and `system.BufferingRunner` failures now lead with the
  program and its exit status, then the command line: `go exited with status 2 (command: go
  build ./...)` instead of `go build ./... failed`. A CLI that truncates the error to one line
  still shows why the command failed. A command that never started, or was killed by a signal,
  reads `<program> failed (command: …)`. The wrapped cause is unchanged.
- `types.Version` gains `Patch`: `ParseVersion` keeps the patch (its leading digits, so
  `1.27.4-beta` reads as 1.27.4; none reads as 0), and `MeetsMinimum` compares it after major
  and minor. A tool entry's `min_version: "1.27.4"` now rejects Go 1.27.1, which used to pass
  and then failed the build. `String()` prints the patch when it is non-zero. A struct literal
  of `types.Version` must name `Patch` where `exhaustruct` applies.
- `toolchain.Installer.CheckPins` also fails a pinned binary that an older Go minor built
  than the local toolchain (`go env GOVERSION`), with the reinstall command. After a Go upgrade,
  a mockgen or golines at the pinned version but built by the old Go cannot load packages that
  need the new one ("package requires newer Go version"); the check used to pass it. When the
  toolchain version cannot be read, the pin match alone decides. `CheckPins` runs `go env
  GOVERSION` once per call, so a mocked `CommandRunner` must expect it.
- `toolchain.Installer.Provision` (setup) and `InstallSet` reinstall a go-install tool whose
  binary on PATH fails that pin check, logging why. The detector only checks presence and the
  minimum version, so a binary at the wrong pin, or built by an older Go, used to count as
  present and was never replaced. Under force every tool is reinstalled and the pin check is
  skipped. A mocked `CommandRunner` / `PathResolver` for an OK go-install tool must now expect
  `go env GOVERSION`, the `LookPath` and `go version -m <path>`.
- `toolchain.Installer.Provision` (setup) puts the go-install bin dir (GOBIN) first on the
  process PATH, moving it when it is already present further back; it used to add it only
  when missing. When GOBIN was not first, it warns about each binary there that an earlier
  PATH directory also holds (a Homebrew `golangci-lint`, an old `wire`), since the user's
  shell profile still has the old order.
- `toolchain.Installer.Install` runs an `npm install -g` method with `--prefix ~/.local` when
  npm's global prefix (`npm prefix -g`, its `lib/node_modules`) is not writable, as with the
  nodejs.org installer's root-owned `/usr/local`; it used to fail with EACCES. It puts
  `~/.local/bin` on the process PATH and warns when the shell PATH lacks it. A writable prefix,
  and Windows, keep the plain command. A mocked `CommandRunner` must now expect `npm prefix -g`
  before an npm global install.

## [0.0.54] - 2026-11-13

Go only: the Python package is unchanged.

### Added

- Go connector kind `github` (`clients/connector/github`, `connector.KindGitHub`): lists one
  branch of a repository as a GitHub App installation. The first page pins the head commit, so
  a resumed crawl stays on one tree; `Key` is the path, `ETag` the blob SHA, `Size` the size,
  `LastModified` the commit date. Include and exclude globs apply before paging; symlinks and
  submodules are skipped; a truncated tree is `INVALID_INPUT`. Installation tokens are cached
  until five minutes before expiry. `connector.Config.GitHubBaseURL` selects GitHub Enterprise
  Server; `connector.Deps.GitHub` injects the HTTP doer and clock.
- `interfaces.SourceConfig` gains `Owner`, `Repo`, `Branch`, `IncludeGlobs`, `ExcludeGlobs`,
  `GitHubAppID`, `InstallationID` and `AppPrivateKey`, and `interfaces.ConnectorKindGitHub`.
- `interfaces.Secret`: a string that formats (`%v`, `%+v`, `%s`, `%#v`) and marshals as
  `[REDACTED]`; `SourceConfig.AppPrivateKey` uses it.

## [0.0.53] - 2026-11-12

Python: `techai-webutils` 0.12.0. The Go module is unchanged.

### Added

- Python `SplitterKind.markdown`: one unit per `##` section outside code fences, each prefixed
  with `# <title>` (frontmatter `title`, else the first `#` heading); a leading YAML
  frontmatter mapping is stripped from the text and returned on every unit.
- Python `SplitterKind.code` and the `code` extra (`tree-sitter`, `tree-sitter-go`,
  `tree-sitter-python`, `tree-sitter-typescript`): one unit per top-level Go, Python or
  TypeScript declaration with its leading comments; a Go method carries its receiver type's
  line; a declaration over `SplitterConfig.symbol_max_bytes` (8192) splits at its body into
  `Parent.child` units; other extensions fall back to `kb_unit`. Without the extra the kind is
  a coded `INVALID_INPUT`.
- Python `ChunkPayload.symbol`, `line_start`, `line_end` and `frontmatter`, and
  `ParsedDocument.source_path` (kept by `parsed_to_json` / `parsed_from_json`; older payloads
  read it as empty), all optional.
- Python `where: FilterExpr | None` on `VectorStore.search` / `keyword_search` and
  `RetrievalEngine.retrieve`, ANDed with `filters` and pushed down to the store (Qdrant
  `must` conditions, OpenSearch filter clauses, the stub's in-process match, Bedrock
  `andAll` with the engine's `filter_builder` output); every retrieval decorator forwards it.
- Python list-valued metadata: `VectorEntry.metadata` and `KnowledgeBase` attributes take
  `MetadataValue` (`str | tuple[str, ...]`). A tuple is stored as a list in Qdrant and
  OpenSearch, an `eq` / `in` filter matches any element, and reads return it joined with
  `LIST_SEPARATOR` (`|`), so `VectorSearchResult.metadata` stays `dict[str, str]`;
  `flat_metadata()` gives that read form. `scalar_metadata(metadata, key)` refuses a list
  where one value is required (the OpenSearch org field, the multi-domain shard field) with a
  coded `INVALID_INPUT`.

### Changed

- Python `FilterBuilder` is defined in `clients.retrieval.bedrock.filters` (still re-exported
  from `clients.retrieval.bedrock`); importing it from `bedrock.engine` no longer works.
- Bedrock Retrieve matches an `in` filter against a scalar attribute only; a list attribute
  there would need `listContains`, which the translation does not emit.

### Security

- Python `soupsieve` (via `beautifulsoup4`) `2.9.2` → `4.0.1`, held by a uv
  `constraint-dependencies` floor: fixes GHSA-mmhr-3c5m-f64f (a polynomial-time denial of
  service in the descendant combinator) and GHSA-4j63-6c4x-wfg4 (a quadratic `:has()` match
  on untrusted HTML). The floor binds this package's lock only; a consumer pins its own.

## [0.0.52] - 2026-11-11

Python: `techai-webutils` 0.11.0. The Go module changes only its toolchain.

### Security

- Go toolchain `go1.27.3` → `go1.27.4`: fixes GO-2026-6859 (an HTTP/1 server crash from a
  `MaxBytesReader` header race in `net/http`), which `govulncheck` reports as reachable.

### Added

- `StorageClient.upload(..., *, tags=None)`: object tags stored with the object. The `s3` kind
  sends them URL-encoded as `Tagging` (the writer then needs `s3:PutObjectTagging`); `memory`
  ignores them. Keyword-only and optional, so existing callers and implementations are unchanged.
- `BedrockSinkConfig.object_tags`: tags the Bedrock sink puts on every file and sidecar it writes
  (empty by default: no `tags` argument is passed). S3 lifecycle filters take a prefix or tags,
  never a wildcard, so tags let one bucket rule select sink objects that sit under per-org
  prefixes (`<org>/kb/<org>/`).

## [0.0.51] - 2026-11-10

Go only; `techai-webutils` is unchanged at 0.10.0.

### Added

- Go `core/interfaces.LLMClient` (`Complete`) with `core/types.CompletionRequest`,
  `ChatMessage` and `Completion` (text, model, input and output token counts).
- Go `clients/llm`: the LLM client family, `NewFromConfig(ctx, *Config, Deps)` over the kinds
  `stub` (the default: a fixed reply, zero usage, no I/O), `ollama` (the chat API at
  `ollama.base_url`; `ollama.context_tokens` sets `num_ctx`, since Ollama silently truncates a
  prompt longer than its context window) and `bedrock` (the Converse API through an injected
  `Deps.Converse`, so the engine's Bedrock client and its tier carry the call). Run through the client tier as the
  operation `<name>.complete`; a transport failure, a throttle, 429 or 5xx is
  `CodeUnavailable`, a rejected request `CodeInvalidInput`.
- Go default decoration for the `llm` client: a 120 s timeout, a bulkhead, a circuit breaker and
  retry (transient codes only, backoff with jitter).
- Go `foundation/awserr.Classify` and `foundation/httperr.Transport`: the AWS SDK and HTTP
  send error coding every AWS or HTTP client family shares.
- Go test fixtures `tests/fixtures/dbtest/ollama` and `suite.OllamaIntegrationSuite` (Ollama
  0.35.0 with `qwen2.5:0.5b` pulled); mocks `MockLLMClient` and `MockLLMConverseAPI`.
- Go `foundation/paththeory`: `Compile(tokens, rules)` turns an ordered list of path rules (a kind
  and a whole-path template with `**` and `{token}`s; built-ins `slug`, `snake`, `pascal`,
  `camel`, `segment`, `date`, `nnnn`, `nn`, `n`, `any`, plus declared patterns or closed lists)
  into a `Theory`; `Claim(path)` returns the first matching rule and `Classify(paths)` the claims,
  the unclaimed paths and the rules that claimed nothing. A `forbid` rule names a violation (a
  misplaced file it claims first is `Forbidden` under its kind). Catch-all templates are refused.
- Go `core/types.OutputStep` and `StepResult.Output`: a step whose detail is the operation's
  answer. `transport/mcp`'s tool result returns those details under `output` (step name →
  text), so an MCP caller gets a passing operation's answer, not only its status.

### Changed

- Go `core/types.StepResult.Tests` is an `int32` (was `int`), so `Output` fits in the existing
  padding and the struct stays under the 128-byte range-copy limit.
- Go `clients/outbox` and `clients/prometheus/httpapi` code their errors through
  `foundation/awserr` and `foundation/httperr` instead of private copies; behavior is unchanged.

## [0.0.50] - 2026-11-10

Python: `techai-webutils` 0.10.0.

### Added

- Python per-block language. `TextBlock.language` carries the block's language code (empty when
  unknown); `StructuredChunker.chunk_spans(language=)` picks the sentence rules by it (`None`
  keeps the splitter's default). `OpenSearchConfig.language_analyzers` adds one analyzed
  `text.<code>` subfield per (code, analyzer) pair, and `mapping.text_match` searches the text
  field and those subfields together. Empty by default, so an index with none configured keeps
  its mapping and query.
- Python `foundation.errors.absorb`: `Absorb(*matches)` swallows and records only the errors a
  predicate matches; `OnError(callback)` and `AsyncOnError(callback)` observe every error and let it
  propagate; `OnFailure(callback)` observes only a failure (an `Exception`), never a cancellation.
  A caller that catches, acts, then re-raises or absorbs holds no `raise`, so its docstring passes
  both ruff DOC502 and pydoclint DOC501.
- Python `AsyncCircuitBreaker(counts=...)`: a predicate choosing which failures count toward
  opening; a failure it rejects is recorded as a success.
- Python gates `vulture src tests` (dead code), `deptry src` (imports match declared
  dependencies), `pydoclint src tests` (docstrings match signatures and bodies) and
  `interrogate src tests` (100% docstring coverage) in CI, pinned in the dev group at the
  product's versions. Every function in `src` and `tests` now documents its arguments, return
  value, yields and raised errors, and every class attribute carries a docstring.
- Python `ParsedDocument.attributes`: source facts a later stage reads, round-tripped in the parse
  artifact (the format version is unchanged; a payload without the key reads as empty).
- Python `PiiKind.PERSON`, for a consumer that adds names from an NER model; `find_pii` never
  returns it.
- Python `OpenSearchConfig.text_offsets`: keep each term's positions and offsets on the text field
  for highlighting keywords in context. Off by default, new indices only.
- Python `CheckpointConfig.compression` (`CheckpointCompression`: `gzip`, the default, or `zstd`):
  how the `s3db` store compresses new objects. Reads detect the format from the object's first
  bytes and object keys do not change, so a bucket can hold both while zstd is rolled out or
  rolled back. Adds the `zstandard` dependency.
- Python `clients.grader` kind `ranking` (`GraderConfig(kind="ranking", metric, k)`): scores a
  retrieval ranking against a case's relevance judgments (`expected["relevant"]`, a JSON list of
  ids) as `recall@k`, `ndcg@k` (binary gain, the ideal ranking `min(k, relevant)` deep) or `rr@k`
  (its run mean is MRR@k). A repeated id counts at its first rank; a case with no relevant
  document scores 1 only when nothing is retrieved. An unknown metric, a cutoff below 1 or
  unreadable judgments is `INVALID_INPUT`. `EvalOutput` gains `retrieved` (the ranked ids, best
  first; default empty).
- Python `foundation.logger.log_context(**fields)`: a context manager that binds correlation
  fields (a document's ids, its stage) to every line the structlog Logger kind writes inside the
  block, by any caller, beside the `trace_id`/`span_id` it already adds; the fields are context
  variables, so concurrent asyncio tasks keep their own and nothing leaks past the block.
- Python `foundation.logger.SampledLogger(inner, rate)`: a Logger decorator that keeps
  `rate` of the `debug` and `info` lines and every `warning`, `error` and `exception` line, so
  a log volume budget never hides a failure; rate 1.0 is a pass-through and `bind` keeps the
  rate. A rate outside 0.0-1.0 is `InvalidInputError`.
- Python `foundation.metrics.render_metrics(accept)`: renders the default registry as
  OpenMetrics when the scraper's `Accept` asks for it (Prometheus does), else as text.
  `controllers.health`'s `/metrics` uses it, so the histograms' trace exemplars, dropped by the
  text format, now reach Prometheus.
- Python `clients.vector.opensearch.index_probe`: `probe_index(clients, org_id, current,
  previous)` checks that an org's new index serves what its previous one did, before a
  reindex or sink flip is trusted. From seeded samples of the org's chunks it returns an
  `IndexProbe`: known-answer recall (a chunk's own text finds its document in the new index's
  top k), overlap (the share of the previous index's top-k documents the new index also
  returns) and self-recall (a new-index chunk's own vector finds its document). Every domain
  is searched and the hits merged by score; an org with no chunks scores 1.0 with zero
  samples. `ProbeSettings` sets the sample size, depth, query length and seed.
- Python `clients.token_source`: the `TokenSource` interface (`token()`, a bearer token that is
  not about to expire) and `new_token_source_from_config` with two kinds: `static` (the default,
  a configured token, no I/O) and `oauth` (posts the configured grant as a form to a token
  endpoint, caches the `access_token` for its `expires_in`, and mints a new one within
  `refresh_margin_seconds` of expiry, one mint shared by concurrent callers). One config covers
  the client-credentials, password and Auth0 `password-realm` grants; the secrets stay out of
  its repr. A refused grant is `UNAUTHORIZED`, a throttle or outage `UNAVAILABLE`, a timeout
  `TIMEOUT`.
- Python `controllers.health`: the HTTP health surface of a gRPC service (`build_health_app`,
  `start_health_server`): `/healthz` liveness, `/readyz` gated on a drain flag and a dependency
  probe (503 with the failed names), and `/metrics`, under the aiohttp observability middleware.
- Python `foundation.dtovalidate`: the DTO leaf rules (`uuid`, `min_max_len`, `max_bytes`,
  `max_items`, `int_range`) a generated Python validator composes, the mirror of Go's
  `foundation/dtovalidate`, with the same `INVALID_INPUT` errors and messages.
- Go connector: `SourceConfig.InventoryPrefix`. An `s3_inventory` source with no
  `InventoryManifestKey` reads the newest complete report (a written `manifest.checksum`) under
  that configuration folder, and names it in its tokens (`<stamp>/<file>:<row>`), so a crawl
  resumed after the next daily report still finishes the one it began. No complete report is
  `NOT_FOUND`.
- Python parsing: `TextLayerParser`, a capability beside `PagedParser`, which the `layout` parser
  implements. `text_layers(path)` reads each PDF page's text layer in the bounded child (pymupdf)
  and returns `PageText(page, chars, unreadable)`: its non-whitespace characters, and those no
  reader renders (U+FFFD, control, private-use, surrogate or unassigned code points), so a
  consumer can find scanned pages and garbled text layers. `ocr_pages(path, first_page=,
  last_page=)` converts a page range with Docling's full-page OCR (`LayoutOptions.force_ocr`),
  replacing a garbled text layer.
- Python eval: a config-selected grader. `grader_from_config(GraderConfig)` builds `stub` (the
  default) or `parse`, which scores one `ParseAspect` of a parse against an eval case's golden
  blocks (`expected["blocks"]` and the output's `answer`, both document-IR JSON):
  `table_structure` (row and column counts, header cells), `cell_text`, `reading_order` (blocks
  found, discounted by inversions) or `heading_path` (body blocks under the golden headings). An
  unknown kind or aspect, or a `pass_score` outside [0, 1], is `INVALID_INPUT`.
- Python sink: resumable vector-sink writes. `VectorStoreSink.write` probes the chunk ids
  (`SinkStore.stored_metadata`) and upserts only the entries not stored with exactly the metadata
  it would write, so a redelivery after a partial write sends the rest only; when the document
  holds more entries than the write (`count_by_document`), it deletes the others
  (`delete_by_document(..., keep=)`), so a shorter new version leaves no old chunks searchable.
  `ChunkPayload.ordinal` names a chunk's position in the whole document (the vector sink's id and
  `chunk_index`, the Bedrock `chunk_files` sidecar's `chunk_id`), for a caller writing only the
  chunks it embedded. Under a re-index's write targets, `OpenSearchVectorStore.stored_metadata`
  counts an id only when every target holds it with the same metadata, so a resumed write still
  fills the shadow index.
- Python sink: `core.interfaces.sink.chunk_id(document_id, n)` (`<document>:<n>`) and
  `CHUNK_ID_KEY`. The vector sink ids entries with it, and the Bedrock `chunk_files` layout stores
  it in each chunk's sidecar, so `PassageCitationExtractor` gives a Bedrock passage the same
  `Citation.chunk_id` an OpenSearch one gets (a `kb_units` file has none: Bedrock chunks it).
- Go AWS: `clients/aws/bedrockagent`, the Bedrock knowledge-base control plane (`GetDataSource`,
  a retried read) as one more `stub|sdk` SDK-seam family; the stub answers NOT_FOUND, so a caller
  comparing a data source never reads the stub as a match. Mock: `tests/mocks.MockAWSBedrockAgentAPI`.
  Adds the AWS SDK `bedrockagent` module (v1.68.2, on the pinned SDK core).
- Python OpenSearch: `index_admin.count_org_documents` (an org's exact distinct-document count
  in an index, summed over the domains) and `index_admin.delete_unaliased_index` (deletes an index
  on every domain, refusing one any alias names); `MultiDomainVectorStore.create_index` and
  `swap_alias` act on every domain. A per-org reindex compares its shadow with these and prunes
  the previous index.
- Python retrieval: `RetrievalConfig.collapse_duplicates` (off by default) and
  `collapse_cluster_key`: `wrap_retrieval_engine` collapses in-scope passages with the same text
  (up to case and whitespace) or the same near-duplicate cluster id into the best-scored one, which
  lists the others' document ids under `ALSO_IN_KEY` (`clients.retrieval.collapse`).
- Python retrieval: `AbstainerKind.TOP_SCORE` with `RetrievalConfig.abstain_threshold` (required
  above 0): the pool is kept whole when its best passage reaches the threshold and dropped
  otherwise (`clients.retrieval.abstain.TopScoreAbstainer`), so a threshold fitted on fused or
  reranked scores abstains without a per-passage floor on their scale.
- Python OpenSearch: `OpenSearchConfig.domain_deadline_seconds` (0, off, by default) bounds each
  domain's share of a multi-domain search; a late domain is left out and counted on
  `vector_domain_search_cut_total{domain}` through the new `metrics` argument of
  `opensearch_store_from_config` / `MultiDomainVectorStore`.
- Python sink: `clients.sink.decorate(sink, decorations, name)`, which runs a sink's `write`,
  `delete` and `update_metadata` through the client tier (timeout, retry, breaker, metrics), as
  `messaging.decorate` does for a publisher. Every sink call is idempotent, so each may retry.
- Python OpenSearch: `clients.vector.opensearch.connection` (`OpenSearchConnection`,
  `OpenSearchAuth`, `opensearch_clients_from_config`), which builds one `AsyncOpenSearch` client per
  configured domain with `none` or SigV4 auth over the ambient (IRSA) credentials, a per-request
  timeout and no client-side retry. It is not re-exported by the package, so only a deployable
  with the `opensearch` extra imports `opensearchpy`.
- Python OpenSearch: `clients.vector.builder.opensearch_store_from_config`, the single- or
  multi-domain store typed as its concrete class, so a composition root can hand it to the
  `opensearch` sink as a `SinkStore`. `MultiDomainVectorStore` now implements the rest of
  `SinkStore` (`configured_model`, `current_index`, `index_model`, `update_metadata`), so a cell
  spread over several domains can back the sink. `OpenSearchVectorStore.index_model` reads an
  index the domain does not hold as `("", "")` instead of raising, so the multi-domain store asks
  every domain in one round trip.
- Python sink: `clients.sink.SinkWriteGovernor` (+ `GovernorConfig`), a `Sink` decorator that caps
  concurrent sink calls and adjusts the cap from the readers' p99 (read through a
  `MetricsQuerier` at most once per `check_seconds`): halved over `max_query_p99_ms`, grown by one
  under it, held on a failed read (`sink_write_governor_read_failures_total`); the cap is the
  `sink_write_governor_concurrency` gauge.
- Python Prometheus: `clients.prometheus.decorate(querier, decorations, name)`, which runs a
  `MetricsQuerier`'s `query` and `query_range` through the client tier.
- Python OpenSearch: `OpenSearchConfig.dedicated_orgs`, the orgs that get their own alias and
  index under the `shared` layout (large orgs) while every other org stays in the shared,
  org-routed index. Moving an org in or out is a re-index, not a config flip.
- Python OpenSearch: `clients.vector.opensearch.snapshots.SnapshotAdmin` (+ `SnapshotRepository`,
  `SnapshotSchedule`, `SnapshotInfo`, `RepositoryKind`). `register` and `ensure_schedule` set up
  a manual (`s3` or `fs`) snapshot repository and a Snapshot Management policy idempotently, so
  a composition root may call them at every boot: the policy is created when missing and updated
  (with optimistic concurrency) only when its schedule, indices or retention changed. `latest`,
  `restore` (under a new name, no replicas or aliases, never over the source), `wait_restored`,
  `count`, `sample` and `delete_index` are the restore path onto another domain; the managed
  service's own `cs-*` snapshots restore only into the domain that took them.
- Python OpenSearch: `clients.vector.opensearch.tiers.TierAdmin` (+ `TierPolicy`, `TierMode`,
  `render_policy`). A `TierPolicy` renders to an ISM policy that moves an index from hot to warm
  to cold at configured ages, then deletes it at its retention; an empty age skips that tier.
  `managed` mode uses UltraWarm and cold storage; `self_managed` mode drops replicas, blocks
  writes, then closes the index. `ensure_policy` writes the policy only when its states changed
  (with optimistic concurrency). `attach` hands one index to the policy, switching it from any
  earlier policy, and is safe to repeat. The policy is never matched by index name, because a
  warm index is read-only, so a caller attaches it only to the indices it retires.
- Python OpenSearch: `clients.vector.opensearch.bulk.bulk_ingest(store, index)`, an async context
  manager that holds an index in bulk-ingest mode (refresh off, no replicas) for one backfill and
  restores and verifies the recorded settings on every exit, including a failed or cancelled
  backfill and a partly applied entry. `MultiDomainVectorStore` gains `begin_bulk_ingest` and
  `end_bulk_ingest`, which fan out to every domain. `end_bulk_ingest` tries every domain before
  it raises the first failure.
- Python errors: `core.errors.ThrottledError`, an `UNAVAILABLE` (so retried) that `is_throttled`
  recognizes, for a push-back read from a response body. The OpenSearch store's `bulk_error`
  raises it when any item is rejected with 429, so rejected bulk items count in the client tier's
  `client_throttled_total`.
- Go `clients/aws/account`: `Session.Principal`, the verified caller's ARN from the
  `sts:GetCallerIdentity` call the resolver already makes, so a tool can attribute an operator
  action to the identity it verified rather than to an unverified name.
- Python checkpoint: the `StageProgress` port (`heartbeat(org_id, document_id, upstream)`), so a
  long stage reports it is still working on a document between its stage records and a reaper
  does not resume it.
- Go `tests/mocks`: `MockKeyedPublisher`, so a product's unit test mocks a keyed publish
  (`interfaces.KeyedPublisher`) like any other engine interface.
- Guard `expr` rows can hash: `sha256(text)` returns the lowercase-hex SHA-256 of a
  string, so a row can hold files copied from another repository (shared golden fixtures)
  to the digests recorded for their source.
- Python messaging: `Message.delivery` says which delivery of a message a handler is on (1 =
  first). SQS sets it from `ApproximateReceiveCount` (read when `DeliveryConfig.retry_backoff`
  is set, as before); the memory Kind from its own redelivery count. `DeliveryConfig.jitter`
  (default off) draws each retry delay uniformly from `[0, delay]` (full jitter), so messages
  that failed together are not retried together.
- `inflight_claim_from_config(config, *, redis=None, metrics=None)`: with no client, the `redis`
  kind opens its own on `InflightClaimConfig.host` (with `port`, `password`, `db` and
  `timeout_seconds` bounding its socket), which the claim's new `aclose()` closes. With a metrics
  provider, every Redis error the claim absorbs (it still fails open) is counted in
  `inflight_claim_errors_total{op}`. `InflightClaim.aclose` is abstract: implementations outside
  the engine must add it.
- Python decorated circuit breakers are observable: a component's breaker exports
  `circuit_breaker_state{dependency}` (0 closed, 1 half-open, 2 open) and counts
  `circuit_breaker_transitions_total{dependency,to}` whenever a metrics provider is wired.
  `decoration.CircuitBreaker.max_requests` now applies in Python too: half-open admits that many
  trial calls at once and fails the rest fast (0, the default, admits every caller, as before).
  `CircuitBreaker` takes `half_open_max_calls` and `on_transition`.
- `clients.lock.postgres_dsn(config)`: the DSN the postgres lock connects with (TLS in
  `sslmode`, credentials percent-encoded), public so a pool opened beside the lock (the postgres
  `StartBudget`'s start-rate row) connects the same way.
- `interfaces.CQLQuery.ApplyCAS() (bool, error)`: runs a lightweight transaction (a statement
  with an `IF` clause) and reports whether it applied, reading the result as a map so a refusal's
  returned columns need no destinations. A Cassandra or Keyspaces store refuses a stale writer
  with it. Implementations of `CQLQuery` outside the engine must add the method.
- `core.domain.parsed_to_json` / `parsed_from_json`: a `ParsedDocument`'s JSON form (text, format,
  pages, error and its typed blocks via `blocks_to_json`), tagged with `PARSED_FORMAT_VERSION`; the
  reader accepts N and N-1 and raises `INVALID_INPUT` on any other version or a malformed payload.
  It is the parse stage's checkpoint artifact, so a resumed or duplicate document reuses its parse.
- `foundation.resilience.classify.is_throttled(err)`: whether an error, or one it was raised from,
  is a provider's rate-limit or quota push-back (an AWS throttle code such as S3 `SlowDown`,
  `ServiceQuotaExceededException`, gRPC `RESOURCE_EXHAUSTED`, HTTP 429). The Python metrics layer counts these under a new
  `<tier>_throttled_total{<tier>, operation}` series as well as `<tier>_errors_total`, so a quota
  alert reads throttles apart from other failures. The Go layer does not emit it yet.
- `types.OutboxStats.Stranded`: the pending rows at or above the store's partition count (left
  behind by a lowered `Partitions`), which no relay claims. The Postgres store's `Stats` counts
  them; an unpartitioned store reports 0.
- `workers.Config.RelayDrainBudget` (`relay_drain_budget`): the shared worker tier's bound on one
  relay run's drain, fed to `outbox.RelayConfig.DrainBudget`; `Validate` rejects a negative budget
  or one at or above a non-zero `RelayInterval`.
- Resource probes and lane sizing (`foundation.resources`). `ResourceProbe.limits()` returns
  `ResourceLimits(cpu, memory_bytes)`. Two kinds are selected by `ResourceProbeConfig.kind`:
  - `static` (the default) reports configured limits, unbounded unless set;
  - `cgroup` reads cgroup v2 `cpu.max` and `memory.max`. With `CgroupProbeConfig.required`, an
    unreadable file raises `UNAVAILABLE` instead of falling back to the host.

  `lane_concurrency(limits, *, per_item_bytes, cap, reserve_bytes)` derives a lane's in-flight
  limit from them.
- `ParseCost` and the `CostedParser` capability (`core.interfaces.parser`). `IsolatedParser.cost()`
  reports its per-parse memory cap and one CPU.
- The `PagedParser` capability (`core.interfaces.parser`: `page_count`, `parse_pages`), which
  `LayoutParser` implements (`page_count` runs in the bounded child; 0 for a non-PDF or unreadable
  file), and `core.domain.join_parsed`, which joins page-range parts into one document.
- `IsolatedParser(executor=…)` and `parser_from_config(config, executor=…)`: parses wait on the
  injected executor. Without one, the event loop's default pool is used, as before.
- `ExecutorConfig.ray_task_num_cpus`: each Ray task declares those CPUs. When it is set, a batch
  keeps at most `floor(cluster CPUs / ray_task_num_cpus)` tasks in flight (`RayExecutor.width`).
  `RayRuntime.cluster_cpus()` reports the cluster's CPUs.
- `ResilientRayRuntime.consecutive_connect_failures()`, the `ray_connect_failures_total{reason}`
  counter (when `executor_from_config` / `ray_runtime_from_config` get `metrics=`), and
  `head_reachable()`, a TCP probe of `ExecutorConfig.ray_head_probe_address` bounded by
  `ray_head_probe_timeout_seconds`.
- Go `outbox.RelayConfig.DrainBudget` (`drain_budget`): while a claim returns a full `BatchSize`,
  `RunOnce` claims again until the budget elapses, the context ends or a pass fails, so a burst
  drains in one run instead of one batch per tick. Zero, the default, claims once, as before.
  `outbox_relay_passes{lane}` records the claims per run.
- `SQSConfig.settle_batch` (default `False`): the SQS subscriber deletes a receive batch's handled
  messages with one `DeleteMessageBatch` call instead of one `DeleteMessage` each. An entry SQS
  rejects is retried once on its own and then only logged.
- `SQSConfig.publish_max_in_flight` (default 8): the most `SendMessageBatch` calls `publish_batch`
  keeps in flight. It replaces an unbounded fan-out.
- A config compatibility test: every `*Config` dataclass pickles, and none gains a required field
  (Ray ships configs to workers by pickle).
- `KeyedPublisher` (Go `interfaces`, Python `core.interfaces`): keyed publishes with
  `OrderedPerKey`.
  - The memory and SQS publishers implement it, and the decorators keep it.
  - The key rides as the `partition_key` attribute.
  - Redis Pub/Sub does not implement it, since it carries no attributes.
- Python `DeliveryConfig` (`MessagingConfig.delivery`): `max_deliveries`, `retry_backoff`,
  `dead_letter_topic` and `max_processing_seconds`, all unset by default.
  - SQS backs off a failed message with `ChangeMessageVisibility`.
  - When `max_deliveries`, `dead_letter_topic` or `max_processing_seconds` is set, SQS checks the
    queue's redrive policy and visibility timeout at subscribe time. This needs the
    **`sqs:GetQueueAttributes`** IAM action. The call's timeout is
    `SQSConfig.attributes_timeout_seconds` (default 5 s).
  - The memory Kind redelivers, then dead-letters.
- `LeaseExtender` (SQS: `ChangeMessageVisibility`), `SQSConfig.topic_queue_urls` (topic → queue URL;
  an unmapped topic is `INVALID_INPUT`), and `MessagingConfig.max_payload_bytes` (256 KiB, checked
  before send by both Kinds).
- `BacklogProbe` / `Backlog` (Go and Python) and Python `BacklogGauges`, which set
  `messaging_backlog_messages{topic}` and `messaging_oldest_age_seconds{topic}`. Both subscribers
  implement the probe. SQS needs **`sqs:GetQueueAttributes`** for it and reports no age.
- The messaging transport conformance suite (`tests/contract/messaging_conformance.py`), run on
  memory (unit) and SQS (integration).
- Go outbox partitions:
  - `types.OutboxPartition(key, partitions)` is `fnv32a(key) mod partitions`.
  - The postgres store gains `PartitionColumn` and `Partitions`, and `Enqueue` writes the partition.
  - `RelayConfig` gains `Partitions` and `Partition`; one relay per partition drains a lane in
    parallel.
  - The SQS outbox sink sends a record's `Key` as the `partition_key` attribute.
  - A consumer's table adds `partition_key text not null default ''` and
    `partition int not null default 0`.
- Resumable ingestion (Python):
  - `Stage`, `CheckpointKey`, `StageArtifact`, `StageState`, the `CheckpointStore` ABC and the
    `StageStateClient` protocol (`core.interfaces.checkpoint`).
  - `foundation.checkpoint.fingerprint` and `ResumePlanner`, with golden cases in
    `testdata/resume_planner/`.
  - `checkpoint_store_from_config` with `CheckpointConfig.kind` `noop` (the default) or `s3db`
    (content-addressed artifacts in the object store, shared by documents with the same bytes;
    segments over `max_artifact_bytes`, 64 MiB).
  - `InflightClaim` and `inflight_key` (`core.interfaces.inflight_claim`), and
    `inflight_claim_from_config` with `InflightClaimConfig.kind` `noop` (the default) or `redis`
    (`SET NX PX`, token-checked release, fails open).
  - A unit test that the `Client families are independent` import contract lists every
    `clients/` package; `checkpoint` and `inflight_claim` are added to it.
- Bedrock ingestion limits (Python):
  - `StartBudget` and `Slot` (`core.interfaces.start_budget`) and `start_budget_from_config` with
    `StartBudgetConfig.kind` `noop` (the default) or `postgres`: account-wide slots held for the
    life of a job (advisory locks through an injected `new_lock`) and a minimum start interval.
    The pacing database is an injected `pool`, or a `dsn` the postgres budget opens its own pool
    on at entry (no connection until a start is paced; statements bounded by the interval plus
    the acquire timeout) and closes at exit. The product's migration adds
    `bedrock_start_rate(account text primary key, last_start_at timestamptz not null)`.
  - `KnowledgeBaseIngestor.start_ingestion_job(..., round_id="")`: a non-empty round sends a
    derived `clientToken`, so a retried start is idempotent. Every decorator forwards it.
  - `KnowledgeBaseIngestor.iter_cohort(...)`: a round's documents by S3 URI. Bedrock uses
    `GetKnowledgeBaseDocuments` (ten URIs per call, five calls per second; needs the
    **`bedrock:GetKnowledgeBaseDocuments`** IAM action); the default filters `list_documents`.
    Both decorators forward it; `RetryingIngestor` does not retry it.
- OpenSearch (Python; the `opensearch` extra, `opensearch-py[async]>=3.2.0`):
  - The `opensearch` `VectorStoreKind`, `OpenSearchConfig` (`VectorStoreConfig.opensearch`) and
    `OpenSearchVectorStore`: org-isolated `shared` or `dedicated` layouts, versioned indices behind
    an alias (`create_index`, `current_index`, `index_model`, `swap_alias`, `set_write_targets`),
    `on_disk` indices above `disk_mode_threshold_docs`, `update_metadata`, and bulk-ingest mode
    (`begin_bulk_ingest` / `end_bulk_ingest`). The client is injected
    (`new_vector_store_from_config(..., opensearch_clients=…)`).
  - `MultiDomainVectorStore`: shards routed to domains by `OpenSearchConfig.shard_domains`, reads
    fanned out.
- `Sink`, `SinkDocument`, `ChunkPayload` and `SinkStore` (`core.interfaces.sink`), and
  `sink_from_config` with `SinkConfig.kind` `noop` (the default), `opensearch` or
  `bedrock` (`BedrockSink`, `BedrockSinkConfig`, `BedrockLayout`: chunk files and
  sidecars for a Bedrock data source; `sink_from_config(storage=…)`).
- `MetricsQuerier` and `MetricSample` (`core.interfaces.metrics_query`), and
  `new_metrics_querier_from_config` with `PrometheusConfig.kind` `stub` (the default) or `http`,
  the Python mirror of Go `clients/prometheus`.
- `KnowledgeBaseConfig.embed_concurrency` / `VectorKnowledgeBase(embed_concurrency=…)` (default 1).
- Hybrid retrieval (Python):
  - `VectorStore.supports_keyword` (default `False`) and `keyword_search`; the OpenSearch stores
    implement them (BM25 on the chunk text, org-filtered).
  - `clients.retrieval.fusion`: `reciprocal_rank_fusion`, `fuse` with `FusionConfig` (`rrf` or
    `convex` with `min_max` / `z_score`), and `merge_by_score` for shards of one index.
  - `RetrievalKind.opensearch` and `RetrievalConfig.fusion`: the vector engine fuses k-NN and BM25
    when the store supports keyword search.
  - `RetrievalConfig.abstainer` (`AbstainerKind`: `score_threshold`, the default and today's
    `MinScore(min_score)`, or `none`) and `RetrievalConfig.passage_order` (`PassageOrder`: `rank`,
    the default, or `edges`, via `OrderingRetrievalEngine`), plus `passage_header`.
- Off-Bedrock retrieval building blocks (Python):
  - `EmbeddingKind.openai_compatible` (`OpenAICompatibleEmbeddingProvider`) and
    `LlmKind.openai_compatible` (`OpenAICompatibleLlmProvider`, streaming with a stall timeout);
    `EmbeddingConfig.api_key` and `LlmConfig.api_key` / `stall_timeout_seconds`.
  - `EmbeddingProvider.embed` / `embed_batch` take `input_type` (`InputType`: `query` or
    `document`, the default); `EmbeddingConfig.query_prefix` / `document_prefix` and
    `PrefixedEmbedding`.
  - `core.interfaces.reranker` (`Reranker`, `RerankClient`), `clients.reranking`
    (`RerankerKind` `noop` / `cross_encoder`, `RerankerConfig`, `reranker_from_config`), and
    `RerankingKind.cross_encoder` with `RerankingRetrievalEngine`; the retrieval factory and
    `wrap_retrieval_engine` take `reranker=`.
  - `FilterExpr` (`FilterEq`, `FilterIn`, `FilterAnd`, `equals_all`), `bedrock_filter`,
    `expr_filter_builder` and the OpenSearch `filter_clauses`; `Citation.chunk_id` and
    `Citation.span`.
  - `foundation.resilience.http_boundary.httpx_error_to_app_error`.
- `ConnectorKindS3Inventory` (`"s3_inventory"`, Go): `clients/connector/s3inventory` reads a
  bucket's objects from its S3 Inventory report (CSV) with the `s3` kind's pages and auth;
  `SourceConfig.InventoryBucket` / `InventoryManifestKey`; `connector/s3.NewStorage` and
  `ClassifyListError` are exported for it.
- Entity annotation (Python): `core.interfaces.annotator` (`Annotator`, `Annotation`, `Entity`,
  `TextBlock`, `TaskResult`, `TaskRegistry`, `AnnotateClient`, `check_annotations`) and
  `clients.nlp` (`AnnotatorKind` `noop` / `spacy` / `gliner` / `grpc`, `AnnotatorConfig`,
  `OnUnavailable`, `annotator_from_config`, `DegradingAnnotator` and its `nlp_degraded_total`
  counter); the `nlp` extra installs spaCy.
- In-process sentences and language (Python): `core.interfaces.sentence_splitter`
  (`SentenceSplitter`, `TextSpan`) and `clients.sentences` (`SentenceSplitterKind.sentencizer`,
  `SentenceSplitterConfig`, `sentence_splitter_from_config`, the
  `sentence_splitter_fallback_total` counter); `core.interfaces.language_identifier`
  (`LanguageIdentifier`, `LanguageGuess`, `UNDETERMINED_GUESS`) and `clients.language`
  (`LanguageIdentifierKind` `langdetect` / `fasttext` / `glotlid`, `LanguageIdentifierConfig`,
  `language_identifier_from_config`); the `fasttext` extra installs `fasttext-predict`.
- `LanguageIdentifierKind.lingua` (the `lingua` extra, left out of CI's all-extras sync), and
  `LanguageIdentifierConfig.short_text_kind` / `short_text_chars` (`ShortTextRouter`) and
  `min_confidence` (`ConfidenceFloor`: a guess below it is `und`).
- Near-duplicate detection (Python): `core.interfaces.near_duplicate` (`NearDuplicateDetector`,
  `NearDuplicate`) and `clients.near_duplicate` (`NearDuplicateKind` `noop` / `minhash`,
  `NearDuplicateConfig`, `near_duplicate_detector_from_config(config, cache=)`): MinHash over word
  shingles with LSH band buckets in a `Cache`, each candidate verified on the whole signature.
- Token counting (Python): `core.interfaces.token_counter` (`TokenCounter`) and `clients.tokenizer`
  (`TokenCounterKind` `approx` / `huggingface`, `TokenCounterConfig`, `token_counter_from_config`;
  the `tokenizers` extra), the embedding model's count the sentence chunker sizes chunks by.
- Distinct counting (Python): `core.interfaces.distinct_counter` (`DistinctCounter`) and
  `clients.distinct_counter` (`DistinctCounterKind` `noop` / `redis`, `DistinctCounterConfig`,
  `distinct_counter_from_config(config, redis=, metrics=)`): a Redis HyperLogLog per key with a TTL,
  zeros (and `distinct_counter_errors_total`) when Redis is down.
- Embedding decorators (Python): `clients.embedding.coalesce.CoalescingEmbedding(inner,
  max_batch=, linger_seconds=)` packs concurrent callers' texts (per input type) into shared
  provider batches, a full batch at once and a partial one after the linger; a failed batch fails
  each caller in it. `clients.embedding.cached.CachedEmbedding(inner, cache, ttl_seconds=,
  version=, metrics=)` reuses a vector through a `Cache` keyed by model, version, input type and
  the text's SHA-256 (float32 values; each distinct miss embedded once; a hit's `token_count` is
  0), counted in `embedding_cache_requests_total{result}`.
- The sentence chunker (Python): `ChunkerKind.sentence` (`SentenceChunker`, `split_blocks`,
  `Block`, `BlockKind`); `ChunkerConfig.max_tokens` / `overlap_tokens` / `window_chars`;
  `chunker_from_config(..., splitter=, tokenizer=)`; `StructuredChunk` and `StructuredChunker`
  (`core.interfaces.chunker`). Chunk context: `core.interfaces.chunk_contextualizer`
  (`ChunkContextualizer`, `ContextDocument`) and `clients.chunking.context` (`ContextualizerKind`
  `none` / `header` / `llm`, `ContextualizerConfig`, `contextualizer_from_config`).
- Structured parse (Python): `core.domain.document_ir` (`DocumentBlock`, `BlockType`,
  `TableCell`, `blocks_to_json` / `blocks_from_json`, `FORMAT_VERSION`); `ParsedDocument.blocks`;
  `ChunkPayload.section_path` / `element_type` / `span`. `ParserKind.layout` (`LayoutParser`,
  `LayoutOptions`, `convert_with_docling`, `parsed_from_docling`; `parse_pages`) with
  `ParserConfig.artifacts_path` / `ocr` and `parser_from_config(..., convert=)` (a `LayoutConverter`,
  so the signature names no `docling_core` type); the `layout` extra
  installs Docling. `run_isolated(..., context=)`, `SPAWN_CONTEXT`, `IsolationMemoryError` and
  `isolation_error_tag`.
- Transcripts, rules and personal data (Python): `BlockType.turn` and `Turn`
  (`DocumentBlock.turn`); `StructuredChunk.turns` and `chunk_spans(..., turns=)`.
  `clients.nlp`: `EntityRulerAnnotator` and `RulerPattern`; `PiiAnnotator`, `PII`, `PiiSpan`,
  `PiiKind`, `PiiMode`, `find_pii` and `apply_pii`. `clients.sentences`: `RuledSplitter`,
  `TRANSCRIPT_JOIN_PATTERNS` and `SentenceSplitterConfig.join_patterns` (empty by default).
- Verified citations (Python): `PassageCitationExtractor(verify=, scorer=, min_confidence=,
  unsupported=)` with `CitationVerify` `off` (the default, today's output) / `lexical` / `nli`
  and `UnsupportedCitation` `flag` / `strip`; `keep_markers`; `Citation.marker` and
  `Citation.supported`; `core.interfaces.citation_scorer` (`CitationScorer`, `ClaimPassage`) and
  `pipelines.citation_scorers.LexicalCitationScorer`.

### Changed

- Python: **breaking.** Errors cross more client boundaries coded:
  - `hedger_from_config` raises `AppValueError` (`INVALID_INPUT`) for an unknown kind, not
    `ValueError`.
  - The s3db checkpoint envelope's `decode` raises `AppValueError` (no header line, a corrupt
    zstd frame) and `AppTypeError` (a header that is not an object); the store still reads a
    corrupt checkpoint as a miss.
  - `parsed_from_json` codes an `attributes` field that is not a mapping `INVALID_INPUT`, like
    every other malformed field.
  - `RedisCache` in `FailureMode.ERROR` raises `UnavailableError` (the Redis error as its cause)
    instead of the raw Redis or socket error.
  - `BedrockKnowledgeBaseIngestor` start and stop code an unmapped `ClientError` through
    `botocore_error_to_app_error` (a `ValidationException` is `INTERNAL`).
  - `AuditProxy` re-raises a coded sink or scan failure as an `AppError` with the same code; the
    original subclass is its cause.
  - Qdrant `create_collection` failures are coded `UNAVAILABLE` when transient, else `INTERNAL`.
  - OpenSearch `mapping.bulk_error` is replaced by `check_bulk(response)`, which raises
    `ThrottledError`, `UnavailableError` or `InternalError`;
    `MultiDomainVectorStore.end_bulk_ingest` raises one `AppError` naming how many domains failed.
- Python: **breaking.** `FallbackLlmProvider` falls back only on a coded `AppError`; an uncoded
  exception propagates untouched. The routed model gateway's `ChainExecutor` counts only
  transient errors against an endpoint's breaker and fails over only on them; an uncoded
  exception propagates without failover.
- Python: **breaking.** `RayExecutor` raises a fresh `RayUnavailableError`, chained to the first
  connect failure, for every item after the cluster is lost; `PooledExecutor` fails the items
  after an abort with `AppError` `CANCELED` (the abort is its cause) and still raises the abort
  from `run`.
- Python: **breaking.** `Settings` documents its fields as attribute docstrings
  (`use_attribute_docstrings`); the credential defaults (`database_password`, the S3 and SQS
  access keys) are now empty strings.
- Python `PipelineBase.fan_out` runs its stages as tasks and cancels the rest on the first
  failure, raising the failed stage's own error (the first by stage order).
- Python `fan_out` and `run_job_group(parallel=True)` wait on their tasks and cancel them when
  cancelled; `Job` retries log each failed attempt.
- Python S3 multipart copy aborts the upload on any exit without completion, cancellation
  included; `RealRayRuntime` resets its probe and connection state on every failed exit.
- Python tracing, metrics and logging layers and the gRPC observe interceptors record failures
  through `OnFailure`; behaviour is unchanged.
- The Python code-size budget test counts code lines only; docstring lines no longer count
  toward the 50-line function and 800-line module limits.

- Python: **breaking.** Constructors and functions with more than five parameters take one frozen
  options dataclass as `options=` (`JobOptions`, `AuditProxyOptions`, `TokenAccountingOptions`,
  `SemanticCacheProxyOptions`, `SemanticCacheReaderOptions`, `RoutedGatewayDependencies`,
  `ModelGatewayDependencies`, `RetrievalEngineDependencies`, `RoutePlannerDependencies`,
  `BedrockRetrievalOptions`, `LayoutParserOptions`, `RealRayRuntimeOptions`,
  `ResilientRayRuntimeOptions`, `MessagingFactPublisherOptions`, `AiSpanEnricherOptions`,
  `IndexBodyOptions`, `ProbeIndexOptions`, `UsageStamp`).
- Python: **breaking.** The unused `core.domain_types.ID` type is removed. `decoration.on` takes
  `switch=` by keyword, and a gRPC `Wrap` takes `streaming=` by keyword.
- Python: every fail-open handler logs its swallowed failure with a traceback at `ERROR`; some
  logged at `WARNING` or not at all. An S3 `exists` on a missing key stays silent.
- Python: **breaking.** `AppValueError`, `AppTypeError`, `AppRuntimeError` and
  `AppFileNotFoundError` are coded errors only and no longer subclass the builtin they are named
  after; catch them by their coded base (`InvalidInputError`, `InternalError`, `NotFoundError`).
- Python: **breaking.** `load_config` returns `dict[str, object]`, `@final` marks classes nothing
  subclasses, and the no-op `ServiceHooks` methods take positional-only arguments. Config files are
  read as UTF-8.
- Python production code passes basedpyright `all` mode with no `type: ignore`, `pyright: ignore`,
  `nosec` or `pragma: no cover`; SDK and dynamically imported responses are typed at the boundary.
- Python ruff runs every rule at default limits; only the formatter conflict, the copyright rule
  and the two mutually exclusive docstring rules are off, and no `noqa` or `nosec` remains.
- Python tests: `tests` is a package and meets the strict ruff rules; only `assert` is exempt.
- Python: every callable documents its returns, yields and raises; ruff enforces the `DOC` rules.
- Python: every source line, docstring and comment fits 90 columns; ruff enforces `line-too-long`.
- Go (breaking): `keyspaces.New` and `keyspaces.Cluster` take a `context.Context`; SigV4 credential
  refreshes keep its values and drop its cancellation.
- Go (breaking): `Reservation.Run` no longer accepts a nil context.
- Go (breaking): `outboxtest.RunRouting` takes the caller's `context.Context`.
- Go: `interfaces.OutboxRepository` is now an alias of `OutboxStore` (the method sets were
  identical).
- Go: `AggregateQuery` and the sort types it reaches carry snake_case `json` tags, so an analytics
  resume token issued before this change no longer matches its query.
- Go: `.golangci.yml` enables every linter (`default: all`); see ARCHITECTURE.md, Static analysis.
- Go flag parameters are gone. `decorate.NewBulkhead` no longer takes a shed flag (use
  `decorate.NewSheddingBulkhead`); `imagescan.ScanImage` takes no strict flag (use
  `imagescan.ScanImageStrict`); `scaffold.Apply` takes no dry-run flag (use `scaffold.Conflicts`);
  `toolchain.Installer.Provision` takes `*types.InstallToolsOptions`, which gains `CheckOnly`.
- Go `types.DefaultDurationBuckets` is the one set of duration histogram boundaries.
- Go `stdx.Zero[T]` returns the zero value of a type.
- Python: the s3db checkpoint store compresses new objects with zstd by default. Reads detect the
  frame, so gzip objects already stored stay readable.
- Go, breaking: parameters and receivers of 80 bytes and up go by pointer. This covers exported
  factories and constructors taking `Config` or `Deps` (`NewFromConfig` families take `*Config`
  where the backend needs it; `client.RefConfig` and `client.RefDeps` adapt a pointer backend to a
  `Kinds` table), interface methods carrying heavy values (for example
  `ExecutionObserver.OnStepComplete(*types.StepResult)`), and methods on `client.Base`, `job.Base`,
  `decorate.Subject`, `decorate.Deps`, `decorate.Tier`, `decorate.Outbox`, `listquery.Field` and
  `types.Suite`. A value of those types no longer satisfies an interface; pass its address.
  `types.ChartSpec` and `types.Fact` drop `MarshalJSON` for a `Wire()` encoder, the only way to get
  their wire form.
- Go, breaking, to satisfy the strict `revive` rules: `core/errors` is now `core/apperr` (package
  `apperr`), `helpers` is `stdx`, `stores/errors` is `stores/storeerr`, and
  `clients/prometheus/http` is `clients/prometheus/httpapi`. The role decorators (`decorate.Reader`,
  `Lister`, `Creator` and the rest, except `Outbox`) moved to `foundation/decorate/role`.
- Go, breaking: `Locker.Hold` returns `(held, release, err)` and reports a contended key as a
  `CONFLICT` error instead of a fourth `acquired` result.
- Go, breaking, renames that drop stutter: `rpc.RPCClient` to `rpc.Client`, `storage/s3.S3API` to
  `API` (with `Objects`, `Multipart`, `Buckets`), `connector/s3.S3ClientBuilder` to `ClientBuilder`,
  `httpapi.HTTPDoer` to `Doer`, `principal.PrincipalFrom` to `From`, `tenant.TenantFromContext` to
  `FromContext`, `gate.GateFactory` to `Factory`, `options.OptionsProvider` to `Provider`,
  `ent.EntPredicate` to `Predicate`; `ops.InputSchema` is `ReflectInputSchema`.
- Go, breaking: boolean options on exported functions take named types (`scaffold.DryRun`,
  `toolchain.AutoYes` and `CheckOnly`, `imagescan.Strict`, `decorate.Shed`); a literal `true` or
  `false` still compiles.
- Go: `outbox/sqs.NewFromCalls` builds the sink from `Calls`, the two SDK operations as functions.

- Go **breaking**: `decoration.Retry`, `CircuitBreaker`, `Bulkhead` and `RateLimit` hold their
  tuning in a named field (`RetryConfig`, `BreakerConfig`, `BulkheadConfig`, `RateLimitConfig`), so
  `r.MaxRetries` is `r.RetryConfig.MaxRetries`. The YAML keys do not change.
- Go **breaking**: the tier bases and entities embed by pointer (`*client.Base`,
  `*decorate.Subject`,
  `*decorate.Entity`, `*Base`); a `go/tests/fixtures/suite` embedder is built with `NewUnitSuite`, or
  its embedded suite set, before `suite.Run`.
- Go: `go/tests/fixtures` gains `Sequence`,
  `ReexecTest` and `InReexec`.

- Go **breaking**: `foundation/fsys` `OSFS` returns coded errors (`NOT_FOUND` for a missing path,
  `INTERNAL` otherwise) wrapping the `os` error, where it returned the `os` error verbatim.
  `errors.Is(err, fs.ErrNotExist)` and `fs.ErrExist` still match; `os.IsNotExist` and `os.IsExist`,
  which do not unwrap, no longer do.
- Go: `core/errors.Sentinel` returns a distinct pointer-typed error per call (identity as with
  `errors.New`), and `core/errors.Identical(a, b)` compares two errors by identity. The transport
  interceptors use it to pass a handler's own error through unchanged.
- Go: `transport/connect/interceptors.TraceResponseHeader` is `Traceresponse`, the canonical
  spelling of the same HTTP header; `foundation/tfplan.UnitPlan.HasChanges` has a pointer
  receiver; `foundation/config/schema/infra.LoggingConfig.GetKind` has a value receiver.
- Python OpenSearch: a multi-domain search returns the global top k of its domains' hits by score
  (it returned every domain's hits, up to k per domain).
- Python OpenSearch: `OpenSearchConfig.disk_compression_level` defaults to `16x` (was `32x`). On
  20k 768-d vectors with rescoring, recall@10 was 0.9395 at `32x` and 0.9545 at `16x`. An
  `on_disk` index of very small vectors (4 dimensions) fails to build at `8x` and `16x`.
- Python OpenSearch: `OpenSearchConfig.vector_mode` (`VectorMode.IN_MEMORY`, the default, or
  `ON_DISK`) creates every new index `on_disk` when set; `disk_mode_threshold_docs` still sends
  a large index to disk under `in_memory`. `oversample_factor` (default 0, the domain's per-level
  default) sets the k-NN query's `rescore.oversample_factor`. Rescoring is never turned off: on a
  binary-quantized index it is worth about 0.4 recall@10.
- Python OpenSearch: `OpenSearchConfig.truncated_dimension` (Matryoshka). New indices search the
  vector's first N components and keep the full vector in `_source` only (`embedding_full`, a
  `float` field with no index and no doc values), and a search rescores
  `ceil(k * oversample_factor)` candidates by a Painless cosine over it, on the k-NN search's own
  `(1 + cos) / 2` scale. It is not a `knn_vector` with `index: false`: OpenSearch 2.19 ignores
  that flag and builds a second graph. The store refuses a truncation not below its dimension
  and a negative oversample factor. `VectorMode` is exported from
  `clients.vector.opensearch`.
- Python OpenSearch: `MultiDomainVectorStore` sends an entry that names no shard to the shard a
  stable hash of its document id picks (it used to send it to shard 0), so a caller that assigns
  no shards — the sink assigns none — spreads documents over every domain, and a document's
  chunks stay on one domain. An explicit `shard_field` still wins.
- Python `CircuitBreaker`: a failed half-open trial reopens the breaker at once (it used to
  count toward the threshold again), as Go's gobreaker does.
- A parse whose child runs out of memory under its cap now fails with
  `parse_isolation_failed: memory_exceeded` instead of the child's traceback text (the prefix is
  unchanged).
- CI's unit job syncs every extra except `layout` (`uv sync --all-extras --no-extra layout --dev`).
- `EmbeddingProvider` implementations must accept the keyword `input_type`; the vector retrieval
  engine, the semantic cache and the embedding route classifier now embed as `query` (no change to
  the vectors unless a prefix is configured). `MemoizedEmbedding` keys on the input type.
- `RetrievalConfig` refuses an unknown `reranking_kind`, and `bedrock_rerank` on a kind other than
  `bedrock` (both silently meant no reranking before).
- Vector retrieval passages carry their chunk id as `chunk_id` metadata when the payload lacks one.
- `OllamaLlmProvider` maps errors through the shared `httpx_error_to_app_error` (same codes and
  messages).
- `QdrantVectorStore` no longer asks the server whether a collection it already ensured exists
  before a lookup or count, and no longer copies each vector on upsert.
- Bedrock `StartIngestionJob`'s `ServiceQuotaExceededException` and `ThrottlingException` are now
  `UnavailableError` (transient, retried by `RetryingIngestor`) instead of a raw `ClientError`.
- `IsolatedParser` returns each parsed document through a scratch file instead of the result queue,
  so a large document's text no longer crosses the pipe as a second copy.
- `S3StorageClient.download_to_path` writes on one dedicated thread, in writes of at least 8 MiB
  (`WRITE_BUFFER_BYTES`), instead of one default-pool hop per 1 MiB chunk.
- `ResilientRayRuntime` builds its retried connect once per runtime, not on every reconnect.

- Python client families no longer import each other, and `uv run lint-imports` (import-linter,
  run in CI) now enforces the layer order and family independence. The moves:
  - `clients.retrieval.new_retrieval_engine_from_config` takes `embedder=` and `store=` for the
    `qdrant` kind, and `clients.vector_kb.new_knowledge_base_from_config` takes them for the
    `vector` kind; the caller builds them with `clients.embedding` and `clients.vector`. Either
    factory raises `AppError(INVALID_INPUT)` when one is missing.
    `clients.vector.composition.build_embedder_and_store` is removed.
  - `clients.model_gateway.new_model_gateway_from_config` requires `provider_factory`
    (pass `clients.llm.new_llm_from_config` for the previous behaviour).
  - `LlmKind` and `LlmConfig` live in `core.types.llm`; `clients.llm.builder` re-exports them.
  - Token cost and budget policy live in `foundation.tokens.{cost,policy}`;
    `clients.token_ledger.{cost,policy}` re-export them.
  - `require_matching_dimension` lives in `foundation.vectors`; `clients.vector.composition`
    re-exports it.
  - `SemanticCacheProxy` and `SemanticCacheBinding` moved from
    `clients.decorators.semantic_cache_proxy` to `clients.semantic_cache.proxy` (exported from
    `clients.semantic_cache`); `clients.decorators` no longer exports them.
  - `foundation.resilience.sqs_dlq.SqsDeadLetterBackend` takes any `SqsQueueTarget` (a
    `queue_url` and `client_kwargs()`); `clients.messaging.SQSConfig` satisfies it unchanged.
  - Removed runtime dependencies nothing imports: `uvicorn` and `fastapi` (the FastAPI middleware
    adapter only types against `starlette`, now a dev dependency). A consumer serving FastAPI
    declares it itself. `botocore` and `protobuf`, imported directly, are now declared.
  - Removed config fields nothing reads: `RetrievalConfig` and `KnowledgeBaseConfig` lose
    `vector_url`, `embedding_host` and `embedding_dimension` (the caller injects the embedder and
    store), and `GatewayConfig` loses the reserved `allow_byo_endpoint` / `allow_byo_key`.
  - Import cycles between a factory and its backends are gone (basedpyright all-mode reports
    them). `SemanticCacheConfig` / `SemanticCacheKind` moved to `clients.semantic_cache.config`,
    `TokenLedgerConfig` / `TokenLedgerKind` to `clients.token_ledger.config`, and
    `RoutedConfig` to `clients.model_gateway.routed.config`; each package still exports them.
    `EvalOutput` moved from `core.interfaces.evaluator` to `core.interfaces.grader`.
- **Breaking (Go):** `OutboxStore.Claim(ctx, lane, partition, limit)` takes the partition to claim.
  Pass 0 for an unpartitioned lane. Mocks and custom stores must add the argument.
- Size ratchets: a Go and a Python unit test fail when a function in the trees the ingestion
  work touches exceeds 50 lines, a file 800 lines, or nesting 4 levels. The functions over
  that limit were split; behaviour is unchanged.

### Fixed

- Go: `clients/replaybuffer/redis` `Prune` works again; its Lua script had lost a closing `end`.
- Python `S3DbCheckpointStore` compresses and decompresses artifacts and parts on a worker thread
  instead of the event loop, so a large artifact no longer stalls other tasks in the process.
- Python `MinHashDetector.check` computes the shingles and signature on a worker thread instead
  of the event loop, so a large document no longer stalls other tasks in the process.
- Go connector: an `s3_inventory` report without the `ETag` or `Size` column is refused
  (`INVALID_INPUT`, naming the column). Without ETags every crawl read as changed and
  re-ingested the bucket; without sizes the oversized-object cap never fired.
- Python OpenSearch: `keyword_search` leaves a truncated index's full-precision vector
  (`embedding_full`) out of `_source`, as the k-NN search already did, so BM25 hits no longer carry
  the full embedding.
- Python `RedisCache` in `FailureMode.BYPASS` now absorbs the errors redis-py actually raises.
  It caught only the builtin `ConnectionError` and `OSError`, but redis-py's `ConnectionError`
  and `TimeoutError` subclass `RedisError`, so a Redis outage escaped to the caller instead of
  reading as a miss. It now catches `RedisError` as well (and still the builtins).
- `SQSPublisher.publish_batch` no longer drops the entries `SendMessageBatch` rejects. It ignored
  the
  response's `Failed` list, so a partly failed batch lost those messages silently. Rejected entries
  are now resent once, and entries rejected again raise `UnavailableError`.
- `RoutedConfig` (model gateway) pickles: its empty defaults were `MappingProxyType`s, which
  cannot be pickled, so a routed gateway config could not be shipped to a Ray worker.
- `RealRayRuntime` recovers from a Ray head replacement. It put its mapper into the object store
  once and reused the reference forever, so after a reconnect every task carried a reference from
  the dead session. The new head could not resolve it, each item failed as its own error, no reset
  ran again, and every batch failed until the process restarted. The cached reference is now tied
  to the Ray Client connection that created it, so any reconnect (by this runtime or another in the
  process) puts the mapper again.
- The Ray Client teardown after a lost connection disconnects every registered client context.
  Ray Client keeps reporting `is_connected()` True after its data channel dies, so the teardown,
  which disconnected only clients reporting a lost connection, left the dead registration in place.

## [0.0.49] - 2026-11-08

Python: `techai-webutils` 0.9.4. The Go module is unchanged.

### Added

- `PlanRequest.team_id` / `PlanRequest.user_id`: the team and end user a planned call is charged
  to. The `overlord` planner copies them from the `RouteContext`, so a remote planner can
  attribute its routing decisions below the tenant. Both default to empty.
- `PricedCandidateRanker` (`clients/model_gateway/routed/ranker`): a `CandidateRanker` with
  `rank_priced(ctx, route, candidates, route_input, prices)`, which costs from the price table
  passed with the call. `candidate_ranker_from_config` returns one for every kind
  (`static_order` ignores the table), so a caller whose prices arrive with each request builds
  one ranker at boot instead of one per request.

- `clients/model_gateway/routed/settings`: typed, frozen pydantic models of the routed gateway's
  config. `CatalogModelSetting` (with `CapabilitiesSetting`, `CatalogEndpointSetting` and the
  all-optional `EndpointLlmSetting`), `RouteSetting` and `RoutedStagesSetting` refuse unknown
  keys and out-of-range values, so a settings load fails naming the path.
  `RoutedStagesSetting.routed_config(catalog, routes)` assembles the `RoutedConfig`;
  `CatalogModelSetting.with_llm_defaults` fills each endpoint's unset `llm` fields from the
  consumer's LLM defaults, and `served_models` lists the endpoints' provider model ids.

- `controllers/grpc/serve.serve_until_signalled` (with `GrpcServing`): serves a `grpc.aio`
  server beside the `controllers/health` app (`/healthz`, `/readyz` with an injected dependency
  probe, `/metrics`; `build_health_app`, `start_health_server`) and, on SIGINT or SIGTERM, flips
  readiness to 503 before draining the server within its grace.
- `foundation/config/settings.TelemetrySettings`: the OTLP endpoint and trace sample rate, read
  under their standard OTel names whatever the settings class's prefix;
  `foundation/observability.start_observability(service, level=, telemetry=, redact_pii=)`
  configures logging and the trace export from it.
- `foundation/config/bridge.export_yaml_sections(loader, sections, env_prefix=)`: exports the
  structured YAML sections a settings field holds whole (lists, nested maps) as JSON
  `<PREFIX>_<FIELD>` env defaults; an env var already set wins.
- `clients/decorators/usage_tap.UsageTapProvider` (`tap_usage(inner, record)`): an `LLMProvider`
  decorator that hands each call's terminal `StreamUsage` to an injected callback (a stream's
  once it is exhausted; `stream` re-yields only the text), named by the route decision's catalog
  id when a gateway served the call.
- `aiohttp` is a declared dependency (it was already installed through `aiobotocore`).

### Changed

- `candidate_ranker_from_config` builds a `cost_aware` ranker without a price table; such a
  ranker ranks only through `rank_priced`, and its `rank` raises `INVALID_INPUT`. A routed
  gateway whose ranker is `cost_aware` still fails at boot without `prices`.

## [0.0.48] - 2026-11-06

Python: `techai-webutils` 0.9.3.

### Added

- `SemanticCacheReader.refuse(read)`: reports a hit the caller will not serve (its own check
  failed, or the entry did not decode) as a miss, with no hit and no saving.

### Changed

- `SemanticCacheReader` reports a hit only once its fate is known. `read` reports a miss at
  once but no longer reports a hit; `serve` reports the hit after the hook accepts it, and a
  coded refusal from the hook is reported as a miss. Before, a hit refused after the read (a
  passage above the caller's clearance, a blocked answer) still counted as a hit with a saving,
  overstating the hit rate and savings. A caller that reads a hit must now end it in `serve` or
  `refuse`. `SemanticCacheProxy` does so, and counts an undecodable entry as a miss.

### Security

- Go: `github.com/klauspost/compress` 1.19.1 → 1.20.2 for GO-2026-6865 (a panic on two-block
  frames), reachable through the CQL driver's gocql session.

## [0.0.47] - 2026-11-05

Go only; `techai-webutils` is unchanged at 0.9.2.

### Changed

- Breaking: `services/suite.Step.Run` takes `*StepEnv` instead of `StepEnv`. A `StepEnv` carries
  the whole suite environment (152 bytes), so a step copied it on every call and a consumer
  linting with gocritic's `hugeParam` at its default threshold could not satisfy the check, since
  the signature was fixed here. Migrate each registered step from
  `func(ctx context.Context, env suite.StepEnv)` to `func(ctx context.Context, env *suite.StepEnv)`;
  field access is unchanged.
- `foundation/decorate.Decorations` holds its collaborators by pointer, so the value shrinks from
  80 to 32 bytes and stays cheap to pass by value through `client.NewBase`, `Kinds.Build` and
  every `Decorate`. No signature changes; copies still share one registry, and the zero
  `Decorations` still decorates nothing (its `Observability()` is the zero `Observability`).

## [0.0.46] - 2026-11-04

Python: `techai-webutils` 0.9.2.

### Added

- Go `clients/outbox/sqs.Config.FairQueues`: the standard queues that are SQS fair queues. Each
  message sent to one carries the group id a FIFO message would (`Key`, else `Tenant`, else `Lane`)
  and no deduplication id, so SQS serves other groups ahead of one group's backlog. A queue not
  listed is sent to as before.
- `ExecutorConfig.ray_task_memory_bytes` (and `RealRayRuntime(task_memory_bytes=…)`,
  `ray_worker_factory(memory_bytes=…)`): the memory Ray reserves for each task or pool actor (its
  `memory` resource). Without it Ray placed tasks by CPU alone, so memory-heavy tasks could share
  a worker and get it killed together. The default `0` reserves none, as before.
- `IngestionJob.documents_scanned`: how many source documents a knowledge-base ingestion job has
  scanned, from Bedrock's `statistics.numberOfDocumentsScanned` (0 when absent). A poll-timeout
  result keeps the last count, so a caller can tell a slow job from a wedged one.

## [0.0.45] - 2026-11-04

Python: `techai-webutils` 0.9.1.

### Added

- `execution/executor/ray_runtime.RayUnavailableError` (an `UnavailableError`, so still transient):
  the Ray cluster connection itself is down. `ResilientRayRuntime` raises it once its connect
  retries are spent.
- `PooledExecutor(abort_on=…)`: exception types that abort the whole batch. The first one a worker
  build or `process` raises stops dispatch and is raised from `run` instead of being isolated into
  one FAIL per item. The default (empty) keeps today's behavior. A caller running it over the
  Ray actor pool passes `abort_on=(RayUnavailableError,)`.
- `ExecutorConfig.ray_worker_setup_hook` and `ray_log_encoding` (and the matching `RealRayRuntime`
  arguments). The hook is the dotted path of a no-argument callable that Ray runs in every worker
  process before it runs a task or actor (`worker_process_setup_hook`). It is where a consumer
  configures logging, since a worker never runs the consumer's entrypoint and otherwise logs plain
  text. The encoding (`TEXT` or `JSON`) sets Ray's own task and actor log format. Both default to
  blank, which keeps Ray's defaults.

### Fixed

- A unary gRPC call whose reply cannot be deserialized is retried as a transient `UNAVAILABLE`
  (naming the method) instead of resolving to `None`. grpc-python only logs "Exception
  deserializing message!" and hands back `None`, so the caller failed later on `None.<field>`,
  with no retry and no sign of which RPC broke.
- A Ray Client driver recovers after the Ray head restarts. The dead session stayed in Ray's
  client registry, so every later `ray.init("ray://…")` in the process was refused ("already
  connected to the cluster with allow_multiple=True") until the process restarted.
  `RealRayRuntime` now clears a registered context that has no live connection before connecting,
  and re-checks a session it established earlier instead of trusting it. Ray can also keep reporting
  the dead session as initialized and connected, so `warm_up` proves it live with one round trip to
  the cluster and replaces it when that fails.
- A Ray Client connection lost while a batch runs fails the batch, not each item.
  `RealRayRuntime.submit`
  raises `RayUnavailableError` (and resets the client) on a gRPC or connection error; a task's own
  failure (`RayTaskError`) is still the item's. `ResilientRayRuntime` connects once per batch rather
  than per item, and reconnects after a lost connection.
- `RayExecutor.run` no longer turns an unreachable cluster into one FAIL per item, which let a
  queue consumer acknowledge and drop the batch. It connects before the first item, and a
  `RayUnavailableError` (at that connect or mid-batch) stops dispatch and is raised, so the
  consumer redrives the batch. An item's own `UnavailableError` (a downstream outage) is still a
  per-item FAIL.
- `ResilientRayRuntime`'s connect is single-flight. Concurrent `submit`s share one retry sequence,
  and callers waiting on a sequence that failed share its error, instead of each item running its
  own: a batch against a down cluster made items x attempts connects.
- The Ray actor pool (`real_ray_pool.ray_worker_factory`) connects through the same
  resilience-decorated runtime as the task path (an injectable `RayRuntime`, by default
  `ray_runtime_from_config`) instead of its own unretried `ray.init`, so it gets the retry,
  stale-client recovery and `RayUnavailableError` too.
- Ray actor-pool actors restart (`max_restarts=3`) and re-run lost calls (`max_task_retries=3`)
  when their process dies, instead of failing every later item routed to their slot.
  `PooledWorker.process` must tolerate a re-run of the same item.

## [0.0.44] - 2026-11-04

Python: `techai-webutils` 0.9.0.

### Added

- Python semantic cache match tiers. `clients/semantic_cache/tiers.cache_lookup_from_config`
  builds an ordered `CacheLookup` from `CacheTierConfig` rows (`exact`, `semantic`,
  `verified`). The first tier that serves wins and stamps `CachedAnswer.tier`. `semantic` and
  `verified` share one neighbour search per lookup. A per-call `min_similarity` replaces each
  tier's threshold, so 1.0 means exact repeats only. The `verified` band `[floor, threshold)`
  serves only what a `CacheVerifier` confirms within `timeout_seconds`. The factory rejects an
  unknown or duplicate kind, a similarity outside (0, 1], `verified` without a verifier, and a
  floor at or above its ceiling.
- `clients/semantic_cache/verifier`: the `stub` verifier (confirms nothing; the default) and
  `llm` (`LlmCacheVerifier`, which confirms only on a reply starting with "yes"; a failed call
  confirms nothing), built by `cache_verifier_from_config`.
- `clients/semantic_cache/admission`: `allow_all` and `rules` (`CacheAdmission.admits(query,
  extra_phrases)` refuses a query containing a listed phrase as a whole word, case-insensitive),
  built by `cache_admission_from_config`.
- `clients/semantic_cache/reader.SemanticCacheReader`: the proxy's read, serve and write steps,
  callable by hand from a workflow-level cache (`read` → `CacheRead`, `serve`, `write` with a
  per-call TTL). Telemetry and fail-open behaviour are the same as the proxy's.
- `SemanticCacheProxy(..., lookup=)` reads through an injected tier chain. Without one it reads
  `cache.lookup` at `min_similarity`, as before.
- `SemanticCacheConfig.strip_trailing_punctuation` drops trailing `.?!` before the exact key, so
  "refund window?" repeats "refund window".
- The `semantic_cache.lookup` span carries `semantic_cache.tier` on a hit.

### Changed

- **Breaking:** `SemanticCache` gains the abstract primitives `exact(query, namespace)` (the
  normalized repeat, no embedding) and `nearest(query, namespace)` (the nearest neighbour, no
  threshold). `lookup` is now concrete: `exact`, then `nearest` at or above `min_similarity`. A
  custom backend must implement both primitives.
- `semantic_cache_hits_total` gains the label `tier`, and the first lookup of a label set creates
  a zero hit series for every tier. Hit-rate queries summing over the counter are unaffected; a
  query matching the old label set exactly must add `tier` or sum it away.
- The redis backend's below-threshold miss reads the payload once more (`nearest` returns the
  neighbour; the threshold is applied by the caller).

## [0.0.43] - 2026-11-03

Python: `techai-webutils` 0.8.3.

### Fixed

- Go Cassandra analytics `Store.Aggregate` starts its read at the start of the grain
  bucket the window (or a pushed-down `ts` clause) begins in. A row is stamped at its
  bucket's start, so filtering rows on `ts >= from` dropped the bucket a window starts
  in: a "last 24h" query of a day table lost the whole current day, and an hourly trend
  its first hour. A bucket the window only partly covers is now counted whole.

- Python `SemanticCacheProxy` creates the `semantic_cache_hits_total`, `…_misses_total` and
  `…_saving_usd_total` series of an `org_id`/`path`/`workspace` label set at 0 on its first
  lookup. Before, each series appeared only on its first increment, already at 1, so
  Prometheus' `increase()` read it as no change and a workspace's first hit never reached a hit
  rate. A hit always follows the miss that stored its answer, so the first hit now counts.

## [0.0.42] - 2026-11-03

Python: `techai-webutils` 0.8.2.

### Added

- Go `cache.KindMemory`: an in-process `ByteCache` (`clients/cache/memory`) — bounded, least
  recently used, each entry expiring at its TTL (`Config.DefaultTTL` for a zero TTL).
  `Config.Memory.MaxEntries` bounds it (`memory.DefaultMaxEntries`, 10,000, when zero). Each
  replica holds its own copy, so it suits a value read often that rarely changes, where no
  shared cache is deployed.

### Fixed

- Go `exponential.Retrier.Retry` and `RetryWithResult` charge the context's retry budget only
  for the attempts after the first. Before, every first attempt consumed a unit, so a request
  making more calls than its budget (e.g. `DefaultRetryBudget`, 10) failed with
  `ErrRetryBudgetExhausted` though no call had failed. A budget of N now allows N retries.
- Python `TracingServerInterceptor` attaches the inbound context (W3C trace context and
  baggage) for the whole server call. Before, it only parented the server span on it, so a
  handler, and the spans and logs it made, could not read the caller's baggage.

## [0.0.41] - 2026-11-03

Python: `techai-webutils` 0.8.1.

### Added

- Python `EmbeddingKind.BEDROCK`: `BedrockEmbeddingProvider` embeds with an Amazon Titan text
  model (`amazon.titan-embed-text-v2:0`) through bedrock-runtime `InvokeModel`, one call per text,
  with the configured `dimension` and normalized vectors. `token_count` is Titan's
  `inputTextTokenCount`. A vector of the wrong length is `INTERNAL`, and botocore failures map
  through `botocore_error_to_app_error`. The client opens on the first embed and is bounded by
  `EmbeddingConfig.timeout_seconds`; `EmbeddingConfig.region` names its region. A deployment with
  no local Ollama can now run the semantic cache.
- Python `RouteContext.team_id` and `RouteContext.user_id`: who a call is charged to. The
  `analytics` route-decision sink adds them to each `route_decisions` fact as the `team` and
  `user` dims when set.

### Changed

- Python `SemanticCacheProxy` counters carry an `org_id` label (from `fact_dimensions`; empty
  without one): `semantic_cache_{hits,misses}_total` and `semantic_cache_saving_usd_total` are now
  labelled `{org_id,path,workspace}`, and the new `semantic_cache_lookups_total` counts every lookup,
  so a dashboard reads one org's hit rate as hits over lookups. Dashboards that sum the counters are
  unaffected; a query that matched on the exact label set needs the new label.
- Python `route_decisions` facts name the workspace in a `workspace` dim (was `workspace_id`),
  matching the other cubes.

### Fixed

- Python `RedisSemanticCache` runs on Valkey Search (Valkey 9 with the `search` module, as
  ElastiCache serves it) as well as RediSearch. Before, every lookup on Valkey failed open into a
  miss: the KNN query sorted on its score alias, which Valkey Search rejects, and redis-py could
  not parse Valkey's `FT.SEARCH` reply. `invalidate_all` evicted nothing there, because
  `FT.DROPINDEX … DD` is rejected. The lookup now issues `FT.SEARCH` directly and reads either
  reply shape; `invalidate_all` drops the index and unlinks the index documents itself. The
  integration suite runs on `redis/redis-stack-server:7.4.0-v1` and `valkey/valkey-bundle:9.1.4`.

## [0.0.40] - 2026-11-01

Python: `techai-webutils` 0.8.0.

### Added

- Python `clients/model_gateway/routed.RefreshingPolicyStore`: a `RoutingPolicyStore` that
  answers from an in-memory snapshot of stored policies, which an injected async loader
  refreshes every `interval_s` (a workspace entry, then the tenant-wide one, then a fallback
  store). A failed refresh keeps the last snapshot, logs it and counts
  `routing_policy_refresh_total{outcome}`; entering the store refreshes once (a failure does not
  stop startup) and starts the loop, exiting cancels it.
- Python `new_model_gateway_from_config(..., policy_store=)` and
  `RoutedGateway.from_config(..., policy_store=)`: a given store replaces the one
  `routed.policy_store` describes.
- Python per-budget enforcement: `BudgetDecision.enforcement` (the budget's own level, `None`
  when unknown); the Redis ledger reads it from the limits hash's `enforcement` field (missing
  or unknown is `None`); `BudgetPolicy.per_budget` (default off) makes `decide` enforce an
  exhausted budget at that level when present. Ledger errors keep the policy's own level.

### Changed

- Python `Enforcement` moved to `core/interfaces/token_ledger` (still importable from
  `clients/token_ledger/policy`).

## [0.0.39] - 2026-11-01

Python: unchanged (`techai-webutils` 0.7.1).

### Added

- `GitClient` (`core/interfaces`): `Log` (`git log` output for the caller's args), `Status`
  (`git status --porcelain` for pathspecs), `LsUntracked` (untracked files `.gitignore` does not
  exclude), `Grep` (tracked text files holding a fixed string; no match is none, any other
  failure `UPSTREAM`), `Move` (`git mv --`) and `Remove` (`git rm -q -f --`; no paths is a
  no-op). The `exec` backend runs them, the client tier decorates them (`Move` and `Remove` run
  once, the rest are reads), the stub returns nothing and touches nothing, and the published
  `MockGitClient` carries them. A step that reads history or edits the tree no longer needs a
  raw `CommandRunner`.
- `core/types.DetailStep`: a step result with a status and detail text and no error, for report
  rows that explain themselves.

## [0.0.38] - 2026-11-01

Python: `techai-webutils` 0.7.1.

### Fixed

- Python `SemanticCacheProxy`: any coded `AppError` the `on_hit` hook raises now refuses the hit
  (it was only `FORBIDDEN`), so an enforced `AuditProxy` that cannot scan or record a hit no
  longer serves it unaudited. A stream hit whose hook returns something other than an
  `LLMResponse` counts as an `on_hit` failure.
- Python `AuditProxy.audit_cached` records the redacted prompt when the input check redacts, as
  a live call does; the raw prompt never reaches the append-only record.
- Python `AuditProxy` takes the route decision's model only when the audited call itself set
  the decision, so a plain provider after a gateway step records its own model.
- Python `foundation/resilience`: `retry_transient`, `retry_transient_async` and
  `ExponentialRetrier` share the new `backoff.exponential_jitter_wait`, so none calls tenacity's
  deprecated `wait_exponential_jitter(initial=…)`.
- Python `new_safety_check_from_config` rejects a managed kind whose `timeout_seconds` is not
  positive (`AppValueError`); every scan would otherwise time out.
- Python `CacheNamespace` rejects a `workspace_id` containing `:` (`AppValueError`), the key
  separator the backends evict by.

## [0.0.37] - 2026-11-01

Python: `techai-webutils` 0.7.0.

### Added

- Python `core/interfaces/{dataset,evaluator,grader}`: the eval contracts — `EvalCase`
  (an empty id is `INVALID_INPUT`), `Dataset` (`cases()`, a content-hash `version()`),
  `Grader` / `GradeResult`, and `Evaluator` with `EvalOutput`, `EvalResult` and `EvalReport`.
- Python `clients/dataset`: `DatasetKind` (`stub` default, `jsonl`, `aiops`), `DatasetConfig`
  and `new_dataset_from_config`. `aiops` comes from the injected `backends`; an unknown kind
  raises `AppValueError`. `JsonlDataset` versions by the file's sha256.
- Python `services/evaluator.ThresholdEvaluator` (a case passes when every grade passed and
  the mean score reaches the threshold) and `clients/grader/stub.StubGrader`.
- Python `core/interfaces/safety`: `SafetyCheck` (`scan(text, kind=prompt|answer)`), a frozen
  `SafetyResult` (flags, `allow`/`redact`/`block`, redacted text) and `blocked_error`, a coded
  `FORBIDDEN` naming the flags.
- Python `clients/safety`: `SafetyKind` (`noop` default, `regex`, `comprehend`,
  `bedrock_guardrails`), `SafetyConfig` with an `on_detect` policy (`flag`/`redact`/`block`) and
  `new_safety_check_from_config`. `regex` flags `pii.ssn`, `pii.email` and `pii.phone` with no
  infrastructure; the managed kinds load aiobotocore only when selected, open one client on first
  use, bound each call by `SafetyConfig.timeout_seconds` (default 5; past it, `UNAVAILABLE`) and map
  botocore failures through `botocore_error_to_app_error`. An unknown kind or policy raises
  `AppValueError`.
- Python `core/interfaces/semantic_cache`: `SemanticCache` (extends `CacheInvalidator`;
  fail-open `lookup` / `store`), `CacheNamespace` (workspace, embedding model and version, scope;
  `tag()`) and `CachedAnswer`.
- Python `clients/semantic_cache`: `SemanticCacheKind` (`stub` default, `redis`),
  `SemanticCacheConfig` and `semantic_cache_from_config` with injected collaborators.
- Python `clients/semantic_cache/redis.RedisSemanticCache`: an exact-repeat fast path (no
  embedding), then a namespace-tagged top-1 cosine KNN in RediSearch; an index document whose
  payload expired is a miss. Backend errors are logged, counted
  (`semantic_cache_errors_total{op}`) and served as a miss or a no-op.
- Python `core/interfaces/model_gateway`: `ModelGateway` (an `LLMProvider` with
  `resolve(RouteContext)`), `RouteContext`, `RouteDecision` / `RouteAttempt` (every field
  defaulted), `RouteContextProvider`, and `current_route_decision()` / `set_route_decision()`.
- Python `clients/model_gateway`: `GatewayKind` (`passthrough` default, `routed`),
  `GatewayConfig` and `new_model_gateway_from_config(config, provider_factory=…)`.
  `PassthroughGateway` delegates byte-for-byte and records a `passthrough` decision per call.
- Python `routed` model gateway kind (`RoutedGateway`): a model catalog validated at boot (unknown
  `LlmKind`, duplicate endpoint, missing `llm`, or an unpriced id is `INVALID_INPUT`), routes, a
  deterministic filter (capability → data policy → deny → allow; an end user's choice in `user`
  mode or a pin narrows first and still obeys policy; an empty result is `FORBIDDEN` or
  `INVALID_INPUT`), the `config` routing-policy store with workspace overrides, and the stage
  factories `RouteClassifierKind{stub}`, `CandidateRankerKind{static_order}` and
  `RoutePlannerKind{local}`. With the default stages and no pins it serves each step's model as
  `passthrough` does. Routing types live in `core/types/routing` and `core/interfaces/routing`.
- Python `routed` stages: `RouteClassifierKind.EMBEDDING` (top-k mean exemplar cosine against
  each route's threshold; exemplars embedded once at the gateway's `__aenter__`, which fails with
  `UNAVAILABLE` if they can't be; a request-time embedder failure degrades to the step's route),
  `CandidateRankerKind.COST_AWARE` (objective `cost` / `latency` / `quality` / `balanced` from the
  request's `slo`, the policy's `objective` or `routed.default_slo`; `max_cost_per_request` and
  `max_latency_ms` drop candidates as `over_cap` and an empty result is `FORBIDDEN`; a
  `quality_floor` drop unless `degrade_on_budget`; switches to `cost` near the tenant's budget).
- Python `routed.executor.ChainExecutor`: `max_attempts`, a breaker per endpoint
  (`breaker_failures`, `breaker_recovery_s`), failover on transient errors only, streams fail over
  before their first item only, exhaustion is `UNAVAILABLE`;
  `routed_attempts_total{endpoint,outcome}`.
- Python `RouteDecisionSink` with `RouteDecisionSinkKind` (`noop` default, `analytics`: one
  `route_decisions` fact per decision). Every served call finalizes its decision (attempts, the
  served endpoint, `failover` reason, tokens, estimated and actual cost), stamps a
  `route.decision` span and hands it to the sink; a sink failure is counted
  (`route_decision_sink_failures_total`), never raised.
- Python `routed.shadow`: an alternative classifier / ranker / planner planned in bounded
  background tasks, emitting `shadow=true` decisions and never calling a model.
- Python `clients/embedding/memo.MemoizedEmbedding` and `reset_embedding_memo()` (a per-request,
  bounded embedding memo), and `clients/token_ledger.estimate_cost` (`None` for an unpriced model).
- Python `new_model_gateway_from_config` takes `embedding`, `ledger`, `prices`, `facts` and
  `metrics`; `RoutedConfig` gains `default_slo`, `max_attempts`, `breaker_failures`,
  `breaker_recovery_s`, `sink` and `shadow`.
- Python `clients/decorators.TokenAccountingProxy`: budget check before each `complete` /
  `stream` / `stream_with_usage` / `embed` / `embed_batch`, a priced `UsageRecord` after it
  (`usage_from_llm`), `ai_tokens_total` / `ai_cost_usd_total` /
  `ai_budget_would_exceed_total` metrics; fail-open on a ledger error; a call with no scope
  passes through. `clients/token_ledger.BudgetPolicy` / `Enforcement` (`shadow` default, `soft`,
  `hard`), `core/interfaces/token_ledger.UsageScopeProvider`, and
  `core/interfaces/semantic_cache.served_from_cache()` / `set_served_from_cache()`.
- Python `clients/token_ledger/policy`: `decide(policy, decision, error) -> Verdict` (the
  shadow / soft / hard table), `OnLedgerError` (`allow` / `deny`; `None` takes the enforcement's
  default) and `core/interfaces/token_ledger.LEDGER_UNAVAILABLE_REASON`, so a backend that failed
  open still fails closed under `hard`.
- Python `core/interfaces/rate_limiter.PerKeyRateLimiter`,
  `foundation/resilience/redis_rate_limiter.RedisPerKeyRateLimiter` (fixed window shared by every
  replica) and `foundation/resilience/per_key_builder` (`PerKeyRateLimiterKind` `memory` /
  `redis`, `PerKeyRateLimiterConfig`, `per_key_rate_limiter_from_config`).
- Python `RedisTokenLedger(clock=…)`: the time the budget window is read at (injected for tests).
- Python `clients/decorators.SemanticCacheProxy` + `SemanticCacheBinding`: read-through caching
  of one unary method and, optionally, its stream (replayed on a hit; stored only after full
  consumption), fail-open, `served_from_cache()` on a hit, an `on_hit` hook run before a hit is
  served (it may return a replacement answer, and a `FORBIDDEN` it raises refuses the hit; a
  streamed hit reaches it as an `LLMResponse`), hit / miss / saving metrics, a
  `semantic_cache.lookup` span and a `cache_lookups` fact per lookup.
- Python `clients/decorators.AuditProxy` + `AuditEnforcement` (`shadow`, `enforced`): input and
  output safety chains around a model call, one `AuditRecord` per answer (streams on exhaustion,
  cache hits through `audit_cached`, which blocks or redacts a hit like a live answer; only a
  record for a call the gateway made takes the route decision's model), and
  `core/interfaces/audit.AuditContext`.
- Python `core/types/routing.RoutingPlan` (every field defaulted), `PlanRequest`,
  `PlanRequirements`, `ReasoningLevel`, `ContextStrategy`; `core/interfaces/routing.RouteTransport`;
  `RoutePlannerKind.OVERLORD` (`OverlordPlanner`, `OverlordPlannerConfig`) failing open to
  `local`; `new_model_gateway_from_config(planner_deps=…)` carries the transport.

### Changed

- Python `ModelGateway.resolve` is async (planning may await a classifier or a remote planner).
- Python `TokenAccountingProxy` applies `decide`: a ledger error under `hard` enforcement now
  rejects (fail closed); `soft` and `shadow` still serve.
- Python `InMemoryRateLimiter` implements `PerKeyRateLimiter` (`allow_key`; `allow(key)` is
  kept). `max_per_window=0` is unlimited through `allow_key`; `allow` keeps its meaning (0 allows
  nothing). `PerKeyRateLimiter` is its own port, not a `RateLimiter`: it takes a key and the
  global limiter does not.
- Python `retry_transient_async` computes its exponential-jitter backoff itself (same schedule),
  no longer calling tenacity's deprecated `wait_exponential_jitter(initial=…)`.
- Python routing seams: `RouteClassifier.classify` returns a `Classification` (route,
  confidence, `degraded`); `CandidateRanker.rank` receives the `PlanInput` (requirements and
  policy); `RouteContext.slo` defaults to `""` (no request objective).
- Python `AiSpanEnricher`: `gen_ai.system` is resolved through a gateway's `wrapped_provider`,
  so wrapping a `ModelGateway` keeps reporting the serving provider's system.

## [0.0.36] - 2026-10-31

Python: unchanged (`techai-webutils` 0.6.2).

### Added

- `foundation/okf`: Open Knowledge Format (OKF) v0.2 support for markdown knowledge bundles.
  `Parse` splits a file into typed frontmatter (the OKF keys, a bare `verified` mapping read as
  a one-element list, unknown keys kept in `Extra`), the body, and its links classified as
  relative, bundle-absolute, anchor or external (code blocks and spans skipped).
  `RenderFrontmatter` writes frontmatter in a stable key order; `RenderIndex` and
  `RenderRootIndex` write `index.md` in the OKF §8 format, independent of input order;
  `Conform` checks a concept's frontmatter, type vocabulary, per-type required keys and the
  reserved `index.md`/`log.md` names; `ConformLog` checks `log.md` date headings;
  `Frontmatter.Stale` compares `stale_after` to a clock; `HasKey` tests key presence.

## [0.0.35] - 2026-10-31

Python: unchanged (`techai-webutils` 0.6.2).

### Added

- `services/guard`: `Programs`, a cache of compiled guard expressions (one CEL environment,
  each expression's program by its source), safe for concurrent use, and `Deps.Programs` to
  share it across `NewFromConfig` calls. A caller that builds guards repeatedly (a composite
  gate's phases, one gate per run) type-checks each expression once per process: building
  two expr rows drops from ~250 µs to ~0.4 µs.

### Changed

- `services/guard`: `NewFromConfig` compiles each `expr` and `for` expression once (it
  compiled each twice, in validation and in the build) against one environment per call
  when `Deps.Programs` is nil.

## [0.0.34] - 2026-10-30

Python: unchanged (`techai-webutils` 0.6.2).

### Added

- `transport/docserve`: local documentation servers run until the context ends: Go pkgsite and
  Python pdoc as supervised processes, and a workspace's OpenAPI specs through an in-process
  Redoc server (one spec at `/`, several under an index). `Config` names the dirs, spec path,
  ports and pkgsite install hint; `Deps.Keep` filters the discovered Python packages.

### Changed

- `transport/docs`: `RedocHandler` pins the Redoc bundle to v3.0.1 with a Subresource Integrity
  hash and `crossorigin`, so a tampered CDN copy does not run.

## [0.0.33] - 2026-10-30

Python: unchanged (`techai-webutils` 0.6.2).

### Added

- `foundation/stepcache`: `Config.SaltDirs` adds the paths and contents of every file under
  these directories to a dir cache's salt, and `Config.SaltBinary` adds the running executable's
  hash. A dir cache derives its salt once, on first `Hit` or `Record`, so building one does no
  I/O and a command that never consults the cache never pays for the hashing.

## [0.0.32] - 2026-10-30

Python: unchanged (`techai-webutils` 0.6.2).

### Added

- `foundation/stepcache`: `Config.Salt` partitions a dir cache's keys, so a key recorded under
  one salt never hits under another, and `BinarySalt` hashes the running executable. Salting
  with the checker's build stops a rebuilt guard trusting the passes its predecessor recorded.

### Fixed

- A Go guard row's cache key covers the expanded row's whole definition, not just its name, and
  a tool run's key covers the whole run, not just its name and arguments. Editing a row's rule,
  data, environment or parser no longer replays a pass recorded under the old definition.
- `foundation/report`: a console serializes its writes. Goroutines sharing one console, such as
  a procedure's probes logging through the runner, raced on its writer and could interleave
  half-written lines.

## [0.0.31] - 2026-10-30

Python: `techai-webutils` 0.6.2.

### Added

- `taxonomy/error-codes.yaml` is the one source of the error-code taxonomy: each code's wire
  value, Go name, doc, HTTP status, gRPC status, retry class, client-safe message, and
  whether the REST or Python gRPC edge replaces the error's own message.
  `go generate ./go/core/errors/...` runs `go/tools/errcodes`, a `Generator`, to render it into
  Go `core/errors/codes.go` and Python `core/errors/codes.py`. `TestErrcodes_*` in the Go unit
  suite fails when a committed output differs from a fresh render, or the taxonomy is invalid.
- Go `core/errors`: `Codes()` lists every code in taxonomy order; `GRPCStatus`, `SafeMessage`
  and `HidesMessage` read a code's gRPC status, client-safe message and REST message policy.
- Python `core/errors/codes`: `GRPC_STATUS`, `HTTP_STATUS`, `TRANSIENT`, `PERMANENT`,
  `SAFE_MESSAGE`, `HIDDEN_MESSAGE` and `FIXED_CLIENT_MESSAGE`.

### Changed

- Every per-code fact is read from the rendered taxonomy instead of a hand-written switch or
  map: Go `IsTransient`, `IsPermanent`, `ToHTTPStatus`, `clients/rpc/wire.Code` and
  `SafeMessage`, and the REST controller's message policy; Python `AppError`'s properties,
  `classify_error`, and the REST and gRPC controllers' maps. No code's status, retry class or
  message changes.
- Python `ErrorCode` members iterate in taxonomy order, the order of Go's constants.

### Removed

- `go/core/errors/testdata/codes.json` and the Go and Python tests that compared each
  language's maps against it: both languages now render from one source.

## [0.0.30] - 2026-10-30

Python: unchanged (`techai-webutils` 0.6.1).

### Added

- `foundation/dataset` holds merged data to constraints written as data. `Dataset.Check`
  evaluates `Rule` rows (a name, a CEL expression, a message) over the sections: each
  identifier-shaped top-level key is a variable and `data` is every section. A rule passes
  on `true`, fails with its message on `false`, and fails once per string when it
  evaluates to a list of strings. Every failing rule is reported in one `CodeInvalidInput`
  error. `Dataset.Validate` checks the sections against a JSON Schema document and reports
  each failing instance location. `dataset.FromValue` builds a dataset from a Go value,
  encoded to YAML nodes without a text round trip, so data built or edited in code is held
  to the same rules.

## [0.0.29] - 2026-10-29

Python: unchanged (`techai-webutils` 0.6.1).

### Fixed

- `foundation/schemagen` names each `$defs` entry by package path and type, with every
  character outside `[A-Za-z0-9_.-]` mapped to `_`. A recursive type graph reflects by
  reference, and two failures followed: a generic type's name carries its type
  argument's import path, whose `/` split the JSON pointer of every `$ref` to it; and two
  types of one name from two packages shared one definition, so a field validated
  against the other type's schema.

## [0.0.28] - 2026-10-29

Python: unchanged (`techai-webutils` 0.6.1).

### Changed

- `foundation/dataset` merges files instead of rejecting a shared top-level key: maps merge
  key by key and lists concatenate in file order, so a front-end can split one section
  across files by topic. Only a value set twice is an error, `CodeInvalidInput` naming its
  key path (`check.ratchet.root`, `tools[buf]` for a list item's `name`) and both files.
  A section that fails to decode names every file that contributed to it.

### Added

- `dataset.LoadTree(fsys, dir, skip...)` reads every `*.yaml` under `dir`, subdirectories
  included, in lexical path order; a listed subdirectory (a template tree) is skipped.

## [0.0.27] - 2026-10-29

Python: unchanged (`techai-webutils` 0.6.1).

### Added

- `FileSelector.IncludeIgnored` (`include_ignored:` on a guard row's `files`) also lists
  the files the repository's ignore rules exclude, so a guard can judge a gitignored
  generated tier. The lookup is scoped to the selector's Paths, else its Roots, else its
  globs' literal directory prefixes, and runs once per scope per run. Listed files carry
  `File.Ignored`.
- `interfaces.IgnoredLister`, the optional source capability behind it; the git kind
  implements it with `git ls-files --others --ignored --exclude-standard`. The memory and
  fs kinds have no ignore rules and list none.

## [0.0.26] - 2026-10-29

Python: unchanged (`techai-webutils` 0.6.1).

### Added

- Guard rows carry `data:`, structured YAML an `expr` row reads as `data` (the
  expectations it compares the tree with), so a policy check needs no product config
  section; rows in one guard file share it through a YAML anchor.
- Guard rows take `for:`, a CEL expression over `data` and `vars` returning the
  placeholder maps the row repeats over — one run per map, crossed with `each`'s
  expansions (evaluated per expansion, its keys added to that expansion's vars). A row
  iterates the sets its own data lists instead of a product expander listing them again.

## [0.0.25] - 2026-10-28

Python: unchanged (`techai-webutils` 0.6.1).

### Added

- Guard rows of kind `gen`: `gen:` names a generator (expanded from `each` like
  `name`), `Deps.Generators` looks it up, and the row reports one finding per output
  that is missing or out of date against a fresh render (`foundation/gen.Check`), the
  state followed by the row's `message`. A row whose `files` select nothing checks
  nothing, so a drift check is the generator's own check mode, named in data.
- Guard rows of kind `tool`: `tool:` runs with `args:` (expanded from `each`) in
  `Deps.Root` through `Deps.Runner`, the objects `render:` renders on its stdin as YAML
  documents; a non-zero exit is one finding carrying the tool's output, and a render
  failure is a finding naming the chart. A manifest validator (kubeconform) is a row,
  not a Go guard.

## [0.0.24] - 2026-10-28

Python: unchanged (`techai-webutils` 0.6.1).

### Added

- Procedure `file` steps: `ensure` (create a missing file empty, replacing an empty
  directory in its place; a non-empty one fails), `copy` (seed `path` from `from` unless
  `path` exists), `mkdir` and `remove`, with an optional octal `mode`. Paths expand like
  a step's name and must stay inside `Deps.Root`; a dry run skips every file step.
  `Deps.FS` applies them (nil is the OS filesystem).

## [0.0.23] - 2026-10-28

### Added

- Match guard rows take `allow`: regular expressions (substrings under `literal`) that
  exempt a line from `forbid`, so a forbid pattern can spare a sanctioned literal RE2's
  missing lookahead cannot. `allow` expands `{placeholders}` like `forbid`, and a pattern
  that does not compile fails the guards' build.
- `foundation/workspace/golang.WorkspaceGraph` (over an `fs.FS`) and the I/O-free
  `ParseWorkspaceGraph` (over the go.work and go.mod bytes): every go.work module, the
  root included, with its module path and the workspace modules it requires directly,
  for module diagrams and impact analysis; `WorkUses` lists a go.work's use directories.

## [0.0.22] - 2026-10-28

Python: unchanged (`techai-webutils` 0.6.1).

### Added

- Guard `expr` rows read TOML and the time: `Codebase.Docs` decodes `.toml` files (format
  `toml`, and `decode('toml', text)`), an offset date-time as a timestamp and a local date
  or date-time as one in UTC; and an expression names `now`, the run's time as a
  timestamp, from the new `guard.Deps.Now` clock (nil is `time.Now`). An expiry in a
  suppression file is now a row, not a Go guard.
- Template generator rows render per element and into a marked region: `GenRow.Each`
  renders one file per element of the row's list data, with `out` and `template`
  themselves templates over the element (a Dockerfile per service, each from its
  language's template); `GenRow.Region` (`begin` / `end` marker text) replaces the lines
  from the begin marker through the end marker in the existing file at `out` and keeps
  the rest (a generated rule block inside a hand-kept linter config).
- Generator rows of kind `edit` (`types.GenEdit`) set values in an existing YAML file:
  `set` maps `yamlq` paths to value templates over the data (or, with `each`, the
  element), and each value replaces its token in place through `yamlq.Rewrite`, so
  comments, quoting and every other line are kept. A path that selects no scalar fails:
  the file must declare every value the row projects.
- `foundation/openapi`: the build-time half of the JSON:API runtime. It turns
  protoc-gen-openapiv2's Swagger 2.0 output into per-service OpenAPI 3 specs with JSON:API
  envelopes (`Convert`; the Swagger → OpenAPI 3 step is kin-openapi's `openapi2conv`, and
  each `$ref`'s description and readOnly are kept), builds the operation-keyed route table
  (`BuildRouteTable`) and writes it as the Go package the JSON:API runtime reads
  (`WriteRuntimeRouteTable`), and reports every REST RPC it cannot classify
  (`CheckCompleteness`). The `jsonapi.v1` file, message and method options drive it,
  read from a buf descriptor set. `Convert` takes the API-key header schemes every
  operation requires as data.
- `foundation/protogen`: the file passes a proto generation runs over buf's output. It
  adds the generated Python package's `__init__.py` files and PEP 561 `py.typed` marker,
  rewrites its absolute imports to package-relative ones, de-optionalises the TypeScript
  fields a descriptor marks required, reads a descriptor set, and cleans a generated
  directory or stashes it and settles it back after a regeneration.
- `foundation/mockgen`: a `Generator` over the `//go:generate mockgen` directives under a
  set of directories. It renders each mock into memory through the injected
  `CommandRunner`, so `gen.Check` compares the on-disk mocks with the render without
  writing to the tree.
- `foundation/workspace/golang` and `foundation/workspace/python`: workspace discovery
  over an `fs.FS` rooted at the repository. `golang` lists the go.work modules
  (`GoWorkModules`, with a filter), renders a scoped go.work that keeps the root's
  toolchain, godebug and replace directives with local replace targets made absolute
  (`ScopedWork`), reads the root module path (`ModulePath`), resolves staged files to
  their modules (`StagedModules`, with a keep filter), and probes for loadable packages
  through a per-run `Lister` that memoizes `go list` per directory. go.work and go.mod are
  parsed by `golang.org/x/mod/modfile`. `python` finds the directories holding a
  `pyproject.toml` under given roots (`Packages`) and a package's importable module
  (`ModuleName`).
- `foundation/imagescan`: a container-image vulnerability gate. `ScanImage` runs a Trivy
  image scan under a `TrivyPolicy` (scanners, severities, ignore file, ignore-unfixed,
  report-only) through the injected `CommandRunner`; a missing trivy is a Skip, or a
  Fail under strict. `GrypeEmergencies` / `CheckGrypeReport` read a grype JSON report
  and block only on a known-exploited (CISA KEV) vulnerability that has a fix.
- `impact.Classify` / `impact.SplitPaths`: classify changed paths into named regex
  classes (`impact.Class`, a language by its file types or a domain by its
  directories), one verdict per class in order; a pattern that does not compile is
  `CodeInvalidInput`. `SplitPaths` splits `git diff --name-only -z` output.
- `yamlq.Upsert` / `UpsertAt` splice two more cases instead of failing: a null on the
  path (`key:`, `key: ~`, `key: null`) becomes a mapping holding the missing keys, its
  inline comment kept; a source with no document (empty, or only comments) gains the
  keys as a block mapping after its lines.
- `yamlq.Append` / `AppendAt`: add an item to the end of a sequence. Into a non-empty block
  sequence the item is spliced after the last item, at the items' indentation, so comments
  and key order elsewhere are kept; a flow or empty sequence re-encodes.
- `KubectlClient.AuthCanI(ctx, verb, resource)`: `kubectl auth can-i` as a typed call.
  Exit 0 is allowed and exit 1 printing `no` is denied; any other failure (an unreachable
  cluster) is an error, never a denial. The stub denies everything.
- `clients/auth0`: an `Auth0Management` client family. `stub` (the default) reaches no
  tenant and is `CodeUnavailable`; `management` reads a tenant through the Management API
  (a client-credentials token minted once and reused until it nears expiry, the paged
  organization ids, an organization's id by name, an unknown name `CodeNotFound`) and its
  public JWKS (`SigningKey`: the first `sig` key's public key as PEM, with its kid, which
  needs no credentials). Credentials are `Deps`, never `Config`. `tests/mocks` generates
  `MockAuth0Management`.
- `transport/cobra`: `Options.Resolve(ctx, op)` returns the registry and observer one run
  uses, so a CLI that builds its registry after parsing (in a `PersistentPreRun`) builds the
  tree first; `Tree` then takes a nil registry, takes each leaf's flags from its spec, and
  an unknown operation fails the run. Every leaf (and every `Command`) carries its
  operation under `OperationAnnotation` (`"operation"`).
- `transport/cobra`: `Options.Before(cmd, op, input)` adjusts a leaf's input object and
  returns the operation to run (one a flag selects), and `Options.After(cmd, op, err)`
  runs after every run, failed or not, and returns the command's error.
- `core/types`: `ProcessSpec.LogFile` appends a process's stdout and stderr (those not
  given a writer) to a file the supervisor creates 0600, so a detached process's log needs
  no caller-side file handling.
- `tests/mocks`: `MockFS`, a generated mock of `interfaces.FS`.
- `clients/git`: `GitClient.RemoteHasRef(ctx, root, remote, ref)` asks a remote for a branch
  or tag (`git ls-remote --exit-code --heads --tags`); no match is `false`, a remote that
  cannot be asked is `CodeUnavailable`, and the stub reports `false`.
- `transport/cobra`: `Options.Run(ctx, reg, op, raw, obs)` runs each leaf's operation in
  place of the new `RunLocal` (the default, which admits secret flags): a scheduled
  front-end passes `transport/cron.Run`, so one tree serves the CLI and its CronJobs.
- `core/types`: `FlagStringArray` (`string_array`), a repeatable string list flag that never
  splits on commas, and `IsListFlag`; map inputs and their schemas treat it as a list.
- `services/procedure`: the `probe` step — `probe: {http | tcp | exec, status, contains,
  hint, timeout, delay, max_delay}` is a read-only readiness check retried with doubling
  waits (500ms → 5s by default) until it passes or its timeout ends; each attempt is
  bounded at 5s. An HTTP probe passes on `status` (any 2xx when unset) with `contains`
  in the first 4 KiB of the body, a TCP probe once a connection opens, an exec probe on
  exit 0 with `contains` in stdout. Exactly one kind must be non-empty once expanded, so
  one `each` row can probe a list of mixed checks; a failure carries the last attempt's
  error and the hint. `Deps.HTTP` / `Deps.Dialer` inject the HTTP client and dialer
  (nil: `http.DefaultClient`, a zero `net.Dialer`).
- `core/interfaces`: `Dialer` (`*net.Dialer`'s `DialContext`), mocked as `MockDialer`.
- `foundation/scaffold`: `PlanFiles(ctx, cb, files, policy)` plans content the caller
  rendered itself (a `types.Artifacts` map) under the same Once / Regenerate / Preserve
  decisions as `Plan`, in path order, for `Apply`.
- `services/procedure`: `Vars.Duration(key)` — the `time.Duration` a CLI flag carries or the
  text a tool call sends (`"90s"`); a missing, other or unparseable value is 0, like the
  other accessors.

- `core/types`: `FlagSpec.Secret` marks a credential flag. `ops.MapSchema` leaves it out
  of the input schema and `ops.Decode` refuses it, so a schema-driven caller (an MCP tool
  call, a CronJob's arguments) can neither see nor send it; `ops.DecodeLocal` (used by
  `transport/cobra`, where a human typed the flags) admits it.

### Changed

- **Breaking for implementers:** `interfaces.CommandRunner` gains
  `RunBufferedWithInput(ctx, dir, extraEnv, input, name, args...)`, a buffered run fed
  `input` on stdin (a manifest piped to `kubectl apply -f -` never touches disk);
  `foundation/system`'s runner, every builder decorator, the buffering runner and the
  gate's no-runner implement it, and `MockCommandRunner` is regenerated.
- `execution/ops`: `Decode` rejects a map input's key that no flag or argument declares,
  as it already did for a struct input's unknown field (`CodeInvalidInput` naming the
  key); null arguments decode as empty. `transport/mcp` decodes bounded and long-running
  tool calls through it, so an MCP caller's typo or secret argument fails the call
  instead of reaching the run.
- `services/procedure`: a registered Go step that panics fails its row instead of
  crashing the process — the engine wraps every Go step in `foundation/decorate`
  recovery, so the panic becomes a failed row named after the step (its message says the
  panic was recovered, never the panic value), the run stops as on any failed row, and
  `finally` still runs. `Deps.Log` receives the recovered panic with its stack; nil logs
  nothing.

### Fixed

- `execution/ops`: a map input's duration flag is a `time.Duration` (from JSON nanoseconds,
  a Go integer or its text, defaults included), so a procedure interpolates `{timeout}`
  as `2m0s` instead of `120000000000`.
- `transport/cobra`: a duration flag's spec default is its registered default, so help
  prints it and the flag no longer counts as set when not given.

## [0.0.21] - 2026-10-26

Python: unchanged (`techai-webutils` 0.6.1).

### Fixed

- `clients/outbox/sqs`: the sink packs each `SendMessageBatch` within SQS's 1 MiB request
  limit as well as its 10-entry limit. It used to pack by count alone, so ten large records
  made one oversized request that SQS rejected whole (`BatchRequestTooLong`) on every
  attempt until all ten parked. A record over SQS's 256 KiB message limit now fails
  `CodeInvalidInput` without reaching SQS, instead of failing every retry.

## [0.0.20] - 2026-10-24

Python: unchanged (`techai-webutils` 0.6.1).

### Added

- `services/procedure`: the `exec` step — `exec: ["{command...}"]` runs a command line the
  caller supplies (its first element the executable, no toolchain lookup), with the
  step's cwd, env (a `-NAME` entry removes an inherited variable), missing policy,
  stream, capture and dry-run handling; an empty command is `CodeInvalidInput`, and a
  step naming both `tool` and `exec` is refused at compile. This is what lets
  `search exec -- <cmd>` be a row.
- `services/procedure`: every procedure sees the platform it runs on as the built-in
  variables `os` and `arch` (`runtime.GOOS` / `GOARCH`), so a platform-specific row is a
  `when:` condition (`os == 'windows' && arch == 'arm64'`); an input of the same name
  overrides them, which is how a test pins a platform.
- `services/procedure`: `concurrent: true` on an `each` row runs its items concurrently
  (NumCPU-capped, `engine.Pool.FanOut`) — every item runs even when one fails, the results
  keep the items' order and the items' variables do not propagate, as in a `parallel`
  block; `concurrent` without `each` is rejected at compile. Text placeholders accept a
  path into a map-valued variable — `{item.key}` in a name, cwd, args or env, and
  `{item.list...}` splats — so a fan-out over records (build targets, modules) is rows.
- `services/guard`: the `go` kind — a row runs the Go guard the product registers in
  `Deps.Go` under its `func` (or its name), with the expanded row and placeholders; a
  `tool` names the binary it shells and `inputs` the files whose digest, with the tool's
  version (`Deps.Versions`) and the expansion, caches a pass in `Deps.Cache` — a cached
  expansion is skipped and reported `cached`, a failure is never cached. A row's
  expansions run in parallel (`engine.Pool.FanOut`), findings in expansion order, one
  progress tick per expansion. `Deps.RenderTool` names the renderer's binary, counted
  among a chart-rendering row's tools. `Guard.Meta().Tools` lists a row's tools.
- `services/suite`: `Composite` — a gate factory over a `types.Composite`: ordered phases
  that union suite references (each built by the product's `Suites` func under its own
  flags, selection and strictness) and named jobs from a `Jobs` map; an empty phase is
  dropped, an unknown job or a reference without a builder is one failing
  `INVALID_INPUT` job. `Entry.Tools` / `Step.Tools` and `Tools(suite, catalog, flags)`:
  the sorted, unique tools a suite's selection shells (a run row's `tool`, a guard's
  tools, a step's `Tools`) — what provisioning installs for a suite. Under
  `Opts.Strict`, a guard skipped for any reason but a cached pass fails with the skip's
  detail (`<tool> is not installed`).
- `types.Composite`, `types.CompositePhase`, `types.SuiteRef`, `types.GuardRow.Tool`,
  `types.GuardRow.Inputs`, `types.EntryMeta.Tools`, `types.CachedDetail` (the step
  detail of a cached skip, shared by the tool runner and the guards).
- `interfaces.Codebase.Docs`: the selected files decoded as documents
  (`types.Document{Path, Index, Format, Value}`): YAML and JSON natively, `.tf`/`.hcl`
  through hcl2json and `.alloy` through grafana/alloy's syntax; `codebase.Decode(format,
  name, src)` decodes one source, and the `expr` kind's CEL environment gains
  `decode(format, text)` for a River config embedded in a values file.
- `services/toolrun/selectors`: the `file_dirs` target kind — the distinct directories
  of the files a glob selects, one target each (a chart with a tests suite, a kustomize
  overlay).
- `foundation/stepcache.Digest(ctx, codebase, selector)`: the content digest of a file
  selection, the key the tool runner and the cached guards share; `Snapshot.Keys`.
- `clients/toolchain`: `InstallToolsOptions.DryRun` lists the tools an install would put
  in place and installs nothing; an archive asset's `member` names the binary's path
  inside the archive when it is not the binary's name.
- `services/procedure`: `sets` on a Go step names the variables it sets, so later
  expressions may read them (a step's outputs are declared like captures); a streamed
  tool step may `capture: {as: exit}` — the output streams, the exit status is captured;
  an exit capture records the real status (0, the command's, or 1 when it failed
  without one) and reports a non-zero status as a warning (`exit N`), never a failure,
  so a verdict step after it decides.
- `foundation/tfplan`: the saved-plan reader over hashicorp/terraform-json — `ReadUnits`
  walks a terragrunt `--json-out-dir` for each unit's `tfplan.json` into a `UnitPlan`
  (its changes, add/change/destroy counts — a replace is one add and one destroy —
  imports, output changes), `Summary` renders the reviewer's markdown (destroys first,
  then the unit table), `FailedSummary` names a failed plan.
- `foundation/ghactions`: `AppendSummary` appends markdown to a job summary file (an
  empty path is a no-op), `MaskEnv` registers every value of a `VAR=value` block with
  the runner's log masking (`::add-mask::`, one line per value line), `EscapeData`
  escapes a workflow-command value.
- `services/procedure`: a tool step's `env` expands like its `args` (`{name}`,
  `{name...}`, `${expr}` lists); `ProcStep.Stream` runs the tool with its output
  streamed to the operator (`RunWithEnv`) instead of buffered, and never captures.
- `services/procedure`: `Procedure.Finally` — steps that run after the steps whatever
  their outcome (a failure, an error, a cancellation), on a context detached from the
  run's cancellation and bounded by `finally_timeout` (`DefaultFinallyTimeout`, 30s),
  seeing the run's variables plus `failed` and `canceled`; a Finally step's error is its
  failed row and never stops the next one. `ProcStep.Fail` — an assertion step that
  runs nothing and fails with its expanded message (under `when`: a refused input as a
  row). Output a capture cannot decode (`capture json` on a non-JSON body) is the step's
  failed row, with the output as its detail, instead of an engine error.
- `services/procedure`: `Vars.Text` / `Bool` / `Strings` / `Int` read a step's variables
  typed, accepting the JSON-decoded forms a tool call sends and treating a missing or
  mistyped value as the zero value, so a Go step never hand-writes the type switches.

### Changed

- `services/procedure`: an advisory step's failure is reported as a warning (as the
  tool runner's `advisory` already did), not a failure that happens not to stop the
  procedure — a best-effort cleanup or a `pkill` that matched nothing no longer fails
  the gate.
- `foundation/schemagen.Reflect`: a recursive type (a step holding steps) reflects by
  reference — the type once under `$defs`, a `$ref` where it recurs — instead of
  overflowing the inlining reflector; `AllowExtraProps` walks `$defs` too.
- `ops.MapInput`: a run receives every declared input — an omitted flag as its default
  or its type's zero, an omitted argument as `""`, the rest as no items — and a sent
  value coerced to the flag's type (a JSON number to an int or duration, a JSON list to
  `[]string`), so a procedure's expressions see the same input from every front-end.

## [0.0.19] - 2026-10-23

Python: unchanged (`techai-webutils` 0.6.1).

### Added

- `report.Console`: a CLI's console on one stream: `Level` (`LevelQuiet`, `LevelNormal`,
  `LevelVerbose`, changeable after its reporters exist), a leveled `Logger`, `Debugf`,
  `Infof`, `Successf`, `Warnf`, `Errorf`,
  `CommandHook` (echoes each command at the verbose level), `FormatError` (prints
  `<CODE>: <message>`, the cause when verbose, and returns the exit code) and
  `Observer()` (table when verbose; line plus GitHub Actions annotations in CI; the
  interactive line otherwise; the GitHub step summary appended when
  `ConsoleConfig.StepSummaryPath` is set), and `Groupf` / `EndGroup` (a collapsible log
  group under GitHub Actions, otherwise a header when verbose). `ConsoleConfig` carries
  `Color`, `CI`, `GitHubActions`, `StepSummaryPath` and `Hints`; the console reads no
  environment.
- `report.ExitCode`: 2 for invalid input, not found and quality failed; 3 for
  unavailable; 1 otherwise.
- `report.ActionableLines` and `report.IsNoiseLine`: condense a failed step's output to
  the lines that explain it (Go test failures, file:line errors, pytest `FAILED`,
  govulncheck findings, the files a diff touches), dropping runner, test, tool, diff and
  govulncheck noise.
- `report.WriteStepSummary`: a gate's verdict as GitHub step-summary markdown.
- `report.Hint` and `Config.Hints`: remediation hints the failure block prints under a
  matching failed or warned step; `Config.Interactive` and `Config.Color`.
- `types.NewStep`, `types.OneStep`, `types.CheckStep`: single-step result builders.
- `errors.SplitCode`: splits an `AppError`'s `"<CODE>: <rest>"` text.
- `dataset.(*Dataset).Decode`: decodes every section into the matching field of one
  struct (yaml tag name, else the lower-cased field name), strictly; a key with no field
  or a field the section's type does not declare is `INVALID_INPUT` naming the file.
- `clients/prompt`: the confirmation `Prompter` on `client.Kinds`: `deny` (the default,
  refuses with the `--yes` guidance) and `tty` (asks on injected streams). Built
  undecorated, since a timeout or retry would cancel or repeat a question.
- `helm.BuildDeps`: runs `helm dependency build` once per chart per `codebase.Snapshot`,
  sharing the result with concurrent callers and with the `Renderer`.
- `infra.S3Config.SSEKMSKeyID` (`S3_SSE_KMS_KEY_ID`): every s3 `PutObject` and multipart
  create encrypts with that KMS key (`aws:kms`).
- `session.Expiring` and `session.ExpirySkew`: a cached credential that implements
  `Expiring` is resolved again once it is within five minutes of expiry.

- `clients/aws/account`: an environment's AWS session verified against the account it
  must run in, on `client.Kinds` (`stub`, the default, and `sdk`). The `Resolver` loads
  the ambient chain or the target's shared profile (`forceProfile` forces it), pins the
  retrieved credentials, asserts the account through the decorated `clients/aws/sts`
  client and caches the `Session` until it nears expiry; a wrong account is
  `INVALID_INPUT`, an unusable session `UNAUTHORIZED` naming the target's `LoginHint`.
  `UpsertProfile` writes an SSO profile into an owner-fenced block of the shared AWS
  config (refusing a same-named stanza outside it) and `ConfigPath` resolves that file.
- `secrets.GuardDomain` (refuses a credential whose domain is empty or not the expected
  one) and `secrets.ProjectEnv` (a secret's fields as sorted `VAR=value` child-env
  entries, skipping a `NOT_FOUND` field).
- `services/probe/readiness`: read-only `Probe[readiness.Target]`s that a cloud
  deployment's prerequisites are in place: `Secrets`, `DNS`, `SES`, `Bedrock`
  (`Target.NoInvoke` skips its billed call and warns `readiness.Unverified`), `Quotas`,
  `Registry`, `OIDC` and `Cluster`; `readiness.IsUnverified` reads such a warning.
- `clients/chaos`: the `FaultInjector` on `client.Kinds` (`stub`, the default, and
  `chaos-mesh`, which creates and deletes `PodChaos` / `NetworkChaos` resources with
  kubectl, labeled with `Config.ManagedBy`), plus `types.Fault`, `FaultTarget`,
  `FaultSpec` and the `FaultPodKill`, `FaultNetworkLatency` and `FaultNetworkLoss`
  types.
- `clients/planstore`: the saved-plan `PlanStore` on `client.Kinds` (`local`, the
  default, and `object`, which keeps each unit's plan in a `StorageClient` behind a
  SHA-256 manifest and refuses, on `Load`, another owner's manifest, a key outside the
  set's prefix, a mismatched digest and an expired object), over `types.PlanSet`; and
  `planstore.FindPlans`.
- `interfaces.HTTPDoer` and `interfaces.NSResolver`, and the generated mocks
  `MockHTTPDoer`, `MockNSResolver` and `MockFaultInjector`.
- `types.ToolRun.Group` (the step group; empty means the verb) and `ToolRun.Advisory` (a
  failed invocation is a warning that never fails the run), and a repo-relative `Cwd`
  (a run's fixed working directory under the root).
- `types.RunOptions` (`Vars` for `{name}` placeholders in a run's args, `Fix`, `Strict`)
  and `types.Selection`, with `toolrun.Select`: picks a suite's runs by verb, tags (all
  of, any of, none of) and name.
- `types.TargetSpec.Globs`, `Roots` and `Exclude`: extra file globs, and target filters
  every selector kind applies (keep targets under the roots, drop those matching an
  exclude glob).
- `stepcache.IsOff`: reports the off (or nil) cache. The tool runner computes no step
  key under it, so a cache-off run (CI) hashes no inputs and probes no tool version.
- The `empty_output` tool-run parser: any output is a failure (a formatter's list of
  unformatted files).
- `job.(Base).Check` (a one-step pass/fail job), `job.Warn` (downgrades a job's failed
  steps to warnings) and `job.Component` (a job's snake_case config component name).
- `system.(*Builder).WithEnv`: runs every command with extra environment ahead of the
  call's own.
- `toolchain.(*Installer).InstalledVersion`: the build of a tool on PATH (a Go binary's
  package and module version, else its version command's output), for keying cached
  tool-run results by the tool that produced them.

- `services/suite`: a suite gate from data. `types.Suite` (selectors, modifiers, gated
  flags, phases, opt-in steps) selects entries from a catalog (`Runs` for tool-run rows,
  `Steps` for registered Go steps, `Guards` for repository guards); `Select`, `Plan` and
  `Gate` run the selection phase by phase. `types.Selection.Matches` is the shared
  name/verb/tag match.
- `services/guard`: repository guards from data. `types.GuardRow` kinds `match` (line
  patterns, regular or `literal`, with per-file-type comment skipping and `names` for one
  guard per pattern), `yaml` (a path query with an optional expected value), `expr` (a
  CEL expression over `files`, `file`, `docs`, `objects` and `vars` returning a bool or a
  list of findings) and `go` (a product probe); `each` expands a row over a registered
  `Expander`. `interfaces.Guard` is a `Probe[Codebase]` with `Meta`.

- `services/procedure`: procedures from data. A `types.Procedure` (inputs, CEL-derived
  vars, steps) runs tool steps with `{name}` / `{name...}` / `${expr}` arguments and
  `capture` (`text`, `lines`, `json`, `exit`), `when` and `each` (CEL), `parallel`,
  `call`, `confirm` (through the `Prompter`; refusal is `CANCELED`) and registered Go
  `StepFunc`s; `advisory` failures continue. `interfaces.ProcedureRunner` runs one by
  name and `suite.Procedures` makes them suite entries. `RunOptions.DryRun` reports each
  `mutating` step's command without running it; `RunOptions.Yes` answers every
  confirmation.

- `transport/cobra.Tree`: a Cobra command tree from data. `types.CommandSpec` (use,
  help, aliases, hidden, help group, flags incl. persistent and required, positional
  arguments, subcommands) makes a group print its help and a leaf run its operation; a
  leaf's flags and arguments become a JSON object decoded into the operation's input.
- `ops.MapInput` / `ops.MapSchema`: an operation whose input is a `map[string]any`
  keyed by `types.FlagSpec` fields, its MCP schema derived from the same flag specs.

- `gen.NewFromRow`: generators as data. A `types.GenRow` of kind `run` runs a tool with
  `{out}` set to a scratch directory and returns every file written there under `Out`;
  kind `template` renders a repository `text/template` over a registered `gen.DataFunc`
  (missing keys fail). Both work with `gen.Check` and `gen.Apply`.
- `types.ToolRun.Env` and `types.MergeEnv`: per-run environment entries (`NAME=value`
  sets, `-NAME` removes an inherited variable, placeholders expand); the system runner
  and `clients/process/exec` apply removals.

### Changed

- `interfaces.ToolRunner.Run` takes a `types.RunOptions` in place of its `fix bool`.
  Migration: pass `types.RunOptions{Fix: fix}`.
- `helm/exec.(*Client).DependencyBuild` runs under a private repository cache and config,
  removed on return, so concurrent builds of different charts no longer race on helm's
  shared per-user index files.
- `report` line and table output: the line reporter prints a status line per phase, a
  failure block with each step's actionable lines and hint, and `"n ok, … (elapsed)"`;
  its per-step ticks need `Config.Interactive` (they were always on). The table reporter
  prints a `STEP / STATUS / DURATION / ERROR` table and a `TOTAL:` line per phase.
  `Config.Verbose` now selects the verbose level instead of printing every step's detail.
- The tool manifest's schema moved from `clients/toolchain` to `core/types`, so a
  foundation-tier manifest can hold it without importing a client. Migration: replace
  `toolchain.ToolEntry`, `InstallMethodEntry`, `AssetEntry`, `InstallKind` (and its
  `InstallKind*` values), `ToolCategory` (and `Category*`), `VersionParseFirst`,
  `VersionParseGo` and `ValidateToolEntries` with the same names in `types`.
- `storage/s3.NewClient` and `NewClientFromAPI` take the SSE-KMS key id as a new last
  argument. Migration: pass `""` for unencrypted writes.

### Fixed

- The tool runner checks a prefixed tool's prefix (`uv` for `uv run ruff`) for presence,
  not the tool's own binary, which need not be on PATH.
- `dataset`: a folded (`>`) scalar with more-indented lines decodes to the string the file
  holds; re-encoding a section had re-folded it with an extra blank line.

## [0.0.18] - 2026-10-21

Python: unchanged (`techai-webutils` 0.6.1); Python has no repository entity cache yet.

### Fixed

- `repository.Cache` inside a transaction (`interfaces.InTx`): `Get` and `Exists` read the
  store and never fill or read the cache (a fill could cache a row that never commits, a
  hit could predate the transaction's own writes, and the shared miss read could hand an
  uncommitted row to a reader outside the transaction); `Create` primes the cache only
  after the commit (`interfaces.RegisterAfterCommit`); `Update` and `Delete` evict at once
  and again after the commit, so a reader that raced the write cannot re-cache the
  pre-commit row for the TTL. Outside a transaction nothing changes.

## [0.0.17] - 2026-10-20

Python: unchanged (`techai-webutils` 0.6.1); the repository tooling substrate is Go-only for now
(ARCHITECTURE.md#python-parity-gap).
Breaking: `interfaces.OpService` and its mock are removed.

### Added

- A repository tooling substrate (ARCHITECTURE.md#repository-tooling-substrate):
  - `interfaces.Codebase` with Go, YAML and rendered-chart views over a memoizing
    `foundation/codebase` snapshot; `clients/codebase` kinds `git`, `fs` and `memory`;
    `foundation/yamlq` for YAML queries and in-place edits.
  - `interfaces.Probe[T]` / `ProbeSet[T]` and `services/probe.NewSet` (parallel, per-probe
    timeout, transient retry, strict mode); `types.Verdict` and `Verdict.Step`.
  - `types.ToolRun` and `services/toolrun` with target selectors and output parsers;
    `foundation/stepcache` (`off`, `dir`).
  - `foundation/report` (line, table, gh-actions, json, quiet, composite).
  - `interfaces.Generator`, `foundation/gen` (`Check`, `Apply`), `foundation/scaffold`,
    `foundation/impact`, `foundation/pins` (Renovate config from detected ecosystems and a
    consumer `Policy`), `foundation/schemagen` (JSON Schema, Kind extraction, config reference
    generator and audit) and `foundation/dataset` (merge-loaded YAML data, strict sections).
  - Command-line clients `clients/{git,helm,kubectl,docker,terraform}` (`stub|exec`), with
    `helm.NewRenderer`; `clients/process` (supervised child processes);
    `client.Output`, `client.SplitNUL` and `client.Call` / `CallOnce`.
  - AWS SDK-seam clients `clients/aws/{sts,secretsmanager,ses,bedrock,servicequotas,iam,route53}`
    (`stub|sdk`) and `clients/session` (verified, cached credentials).
  - `clients/toolchain`: tool manifests (`ToolEntry`, `ValidateToolEntries`), `Catalog`,
    `Detector`, `Installer` (per-platform installs, SHA-256-verified downloads, `CheckPins`) and
    `Registry`; `interfaces.Prompter`.
  - `execution/ops` (operations registry with exposure policies, `Func`, `WithDefaults`,
    `Decode`, `InputSchema`), `execution/runs` (background runs), and the front-ends
    `transport/cobra`, `transport/mcp` and `transport/cron`; `interfaces.Operation` /
    `Reservation` and `types.OperationDescriptor` / `ExposurePolicy` / `MCPSettings`.
- Dependencies: `github.com/invopop/jsonschema`, `github.com/modelcontextprotocol/go-sdk` and
  the AWS SDK `sesv2`, `bedrockruntime`, `servicequotas`, `iam` and `route53` modules;
  `github.com/pmezard/go-difflib` and `spf13/cobra` (v1.10.2) become direct.

### Removed

- `interfaces.OpService[A, R]` and `mocks.MockOpService`: an operation is registered in
  `execution/ops` instead. A consumer that still implements the contract declares it locally.

## [0.0.16] - 2026-10-19

Python: unchanged (`techai-webutils` 0.6.1); the entity bases come to Python in a later release.
Breaking: the role compositions are removed in favor of entity bases.

### Added

- An `Entity` base at every entity tier, typed by the entity and embedding the tier's `Base`:
  `store.Entity[C, T, P, ID]` (`store.NewEntity`, from `store.Funcs`), `repository.Entity`,
  `service.Entity`, `pipeline.Entity` and `workflow.Entity` (each `[T, P, ID, N]`, built over the
  next tier `N`, which `Next()` returns). Each serves exactly the roles its contract names
  (`Get`, `List`, `Create`, `Update`, `Delete`, `Exists`, `Insert`, `Upsert`, `PurgeBefore`) and
  fails construction when one has no statement or next-tier method. A component embeds one base
  and adds only its product operations.
- `interfaces.Upserter[T]` and `interfaces.Purger` roles; `foundation/decorate.Entity`, `Roles`,
  `RolesOf`, `RoleKind` and `RoleRunner`, the core the entity bases share.
- `interfaces.OutboxWriter`: `Enqueue(ctx, types.OutboxRecord)`, the producer side of the outbox,
  now part of `OutboxStore`. The postgres kind writes the pending row on the bound `*sql.Tx` (an
  id already enqueued is left untouched); the stub discards it.
- `repos/outbox.New(decs, name, store)`, the outbox repository.

### Removed

- The role compositions: `CRUD`, `CRUDNoList`, `ReadListExist` and `Resource` on the store,
  repository, service, pipeline and workflow bases; `store.Base.Outbox`, `FromFuncs`,
  `FuncResource` and the `b.Reader` … `b.Exister` builders; `repository.Base.Outbox`,
  `TxSafeInsert` and `Cached` (the cache is `repository.NewEntity`'s `cache` argument).

## [0.0.15] - 2026-10-18

Python: `techai-webutils` 0.6.1.

### Added

- `pipeline.Base.CRUD(svc)` and `workflow.Base.CRUD(pipes)` (Python `PipelineBase.crud`,
  `WorkflowBase.crud`): the CRUD role composition at the pipeline and workflow tiers, the same
  shape as `service.Base.CRUD`, so a CRUD resource's contract embeds `interfaces.Service` from the
  service tier up. The workflow runs Get and List as reads and Create, Update and Delete each as
  one command.

## [0.0.14] - 2026-10-18

Python: `techai-webutils` 0.6.0. Breaking: every tier base is now built from a contract, and the
operation-value API of 0.0.12–0.0.13 is removed.

### Changed

- Every tier base is built from its contract: `<tier>.NewBase[C](decs, name, …) (Base, error)`
  (Python `XBase(contract, decorations, name)`). Each method of `C` is one operation, decorated
  as `<name>.<op>` where `op` is the method name in snake_case (`decorate.OpName`: `FindByKey` →
  `find_by_key`). Running an op the contract does not declare fails `INTERNAL`. A non-interface
  contract is an error.
- Every tier package has the same layout: `<tier>.go` (`Tier()`, `Base`, `NewBase`) and
  `roles.go` (role compositions as `Base` methods). The same role names recur across tiers:
  `CRUD`, `CRUDNoList`, `ReadListExist` and `Resource` on store, repository and service;
  `Outbox` on store and repository (one `decorate.NewOutbox`); `Resource(next)` on pipeline and
  workflow. `repository.Cached` and `store.Resource`'s funcs moved to `(b Base) Cached` and
  `(b Base) FromFuncs`.
- `decorate.Subject` has the same views at every tier: `Once()` (no retry), `Observed()`,
  `Streaming()` (no retry, no timeout), `Component()` (any op on the component's chain) and
  `Timeout(op)`, plus `Exec` / `ExecOnce`. An op shares its component's breaker, bulkhead and
  rate limiter unless its own override enables one.
- `decorate.NewSubject(tier, name, ops, adjust...)` and `decorate.SubjectOf[C]`; nil ops gives a
  wire subject for op names that come from the wire. `client.NewWireBase(decs, name, opts...)`
  with `client.Producer()`, `client.Handler()` and `client.AtMostOnce()` replaces
  `NewProducerBase` / `NewHandlerBase`; `client.Kinds.Decorate` takes `(base, decs, name,
  opts...)`.
- A job has one base: `job.NewBase(decs, name)` with op `execute`; a gate's op is `run`.
- `decorate.Fixed(deps)` builds `Decorations` with fixed deps for tests;
  `decorate.Decorations.Inventory()` (Python `inventory()`) lists every resolved component and
  op with its layers and source config keys.
- Op labels in spans, metrics and logs are now snake_case contract method names, for example
  storage `presign_url`, `create_multipart_upload` and `list_objects_page_token`; outbox
  `get_queue_url`, `send_message_batch` and `put_object`; outbox store `claim`, `stats` and
  `delete_sent_before`.
- A zero `Base` is undecorated at every tier (no recovery). Tests build bases with
  `fixtures.Must(x.NewBase[C](fixtures.Decorations(), "test"))`.

### Removed

- Go: `interfaces.Op` and its mock; `store.Query` / `Statement`, `repository.Query` /
  `Command`, `service.Op`, `workflow.Read` / `Command` / `Saga`, `client.Call` / `CallOnce`;
  `decorate.Scope`, `Operation`, `OpFunc`; `store.Decorate`, `outbox.Decorate`,
  `repository.DecoratedFromConfig`, `repository.Settings` / `Deps`; the `NewBaseFrom`
  constructors, `client.Once`, `pipeline.Named` / `job.Named` and `pipeline.Subject(name)`;
  `tools/decorgen`, `tools/opmockgen` and `tools/internal`. `interfaces.OpService` stays.
- Python: `core.interfaces.op`, `foundation.decorate.scope`, the client `decorate` /
  `decorate_from_decorations` proxy, every `from_decorations`, `named`, the
  `query` / `command` / `read` / `saga` / `op` builders, `op_service` / `OpServiceImpl`, and
  `ClientBase.producer` / `handler` / `once`. `core.interfaces.op_service` stays.

## [0.0.13] - 2026-10-18

Python: unchanged (`techai-webutils` 0.5.5).

### Added

- `tools/opmockgen` and its `cmd/opmockgen` command: generates the mocks of operation contracts
  (structs of `interfaces.Op` fields, role interfaces and embedded structs of them). For each
  named struct it writes a `Mock<Name>` with one gomock mock per field, flattened through the
  embedded structs, a `NewMock<Name>(ctrl)`, and a `Contract()` that assembles the struct from
  them. A field whose interface is declared in `core/interfaces` uses the engine's published mock;
  any other uses the mockgen mock of the same name in the output package. Run it from a
  `go:generate` directive with `-source <contracts package> -out <file> <Struct>...`.

### Changed

- `tools/decorgen` now shares its import and type rendering with opmockgen through
  `tools/internal/gofile`; its output is unchanged.

## [0.0.12] - 2026-10-17

Python: `techai-webutils` 0.5.5.

### Added

- `interfaces.Op[In, Out]` (Python `core.interfaces.op.Op`): one named operation of a component,
  with one method, `Execute(ctx, in)`. A component whose verbs are not CRUD exposes them as `Op`
  values beside its role interfaces; `Pipeline` and `Workflow` have the same method set.
- Operation builders at every tier, each decorating its operation under its own name
  `<component>.<op>`, so the config tunes one query, command or call on its own:
  - store: `store.Query(base, op, fn)` runs on the client a statement on its context runs on;
    `store.Statement(base, op, fn)` does too, but only inside a transaction (outside one it
    fails INTERNAL without running).
  - repository: `repository.Query` (retried) and `repository.Command` (never retried); Python
    `RepositoryBase.query` / `command`.
  - service: `service.Op`, which validates an input that implements `interfaces.Validatable`
    before running; Python `ServiceBase.op` (an input with `validate()`).
  - workflow: `workflow.Read` and `workflow.Saga` (no transaction) and `workflow.Command` (one
    transaction); Python `WorkflowBase.read` / `saga` / `command`.
  - client: `client.Call(base, op, sdkFunc)` adapts an SDK function shaped
    `func(ctx, in, ...opt) (out, error)` (an AWS SDK v2 operation) into an `Op` under the client
    tier, and `client.CallOnce` never retries; Python `ClientBase.call` / `call_once`.
- `NewBaseFrom(decs, name, …)` for the store, repository, service, workflow and client bases
  (Python `from_decorations` already existed): the base resolves its own decoration and each of
  its operations by name.
- `decorate.Scope` (Python `Scope`), `Decorations.Scope(tier, name)`, `decorate.OpFunc` and
  `decorate.Operation(subject, fn)`: the per-operation resolution the builders share.
- `Decorations.Components()` (Python `components()`), the inventory of every component resolved,
  for a generator to write one decoration entry per component; and
  `Decorations.VerifyExplicit(prefixes...)` (Python `verify_explicit`), which is `Verify` and also
  fails `INVALID_INPUT` on a resolved component with no override of its own name.
- `mocks.MockOp[In, Out]`.

## [0.0.11] - 2026-10-17

Python: `techai-webutils` 0.5.4.

### Changed

- Breaking: an override that turns on a layer its tier does not run (retry on a workflow, a
  breaker on a store) is `INVALID_INPUT` from `Decorations.Deps`, instead of being ignored.
- Breaking (Python): `PipelineBase.from_decorations(name, …)` and `JobBase.from_decorations(name,
  …)` take `name` as a prefix: each stage or job resolves `<name>.<stage>` (an override of `name`
  still covers them all) and is labelled by that full name.
- Breaking: `interfaces.Updater[T, ID, U]` takes the update input type `U` (`Update(ctx, id, U)`);
  the old `Updater[T, ID]` is `Updater[T, ID, *T]`. `Writer[T, ID]` is now the composition of
  `Creator[T, *T]` and `Updater[T, ID, *T]`, with the same method set.
- `decorate.Writer` is the composition of the new `decorate.Creator` and `decorate.Updater`; its
  behavior is unchanged.

### Added

- Role interfaces `Creator[T, C]` (`Create(ctx, C)`, an input-generic create) and `Suggester[P]`
  (`SuggestValues`), and the composition `Resource[T, P, ID, C, U]`: `Get`, `List`, `Create`
  from `C`, `Update` from `U`, `Delete` and `Exists`.
- A Base implementation of the roles and of `Resource` at every tier, so a resource is assembled
  rather than hand-written:
  - store: `store.Reader`, `Lister`, `Creator`, `Updater`, `Deleter`, `Exister` and
    `store.Resource`, built by `store.NewResource(base, store.Funcs{…})` from one statement per
    role, each run on the client its context's statement runs on; writes run through `Write`, so
    only inside a transaction. A missing statement fails INTERNAL at construction.
  - repository: `repository.Base.Resource(store)`, every role decorated and `Create` never
    retried.
  - service: `service.Base.Resource(repo, service.Validators{Create, Update})`, rejecting an
    invalid write input before the repository.
  - pipeline: `pipeline.Base.Resource(name, svc)`, and `pipeline.Unit`, which adapts an
    error-only step into a stage function.
  - workflow: `workflow.NewResource(flows, pipes)`, whose reads run with no transaction and whose
    writes each run as one command.
- Decorators `decorate.Creator`, `decorate.Updater`, `decorate.Suggester` and `decorate.Resource`
  (`decorate.NewResource(ops, inner, validateCreate, validateUpdate)`).
- Per-component decoration, Go and Python:
  - overrides cascade along a component's dotted name: `api` covers `api.documents.create`, and
    the deepest override wins (`decoration.Tier.Overriding` / `Tier.overriding`);
  - a `gates` tier (`decoration.gates`): `gate.Tier()` and `Gate.Decorate(decs)` in Go,
    `tier()` and `GateBuilder.decorate(decorations)` in Python, run a gate as one decorated
    `Run` operation;
  - `pipeline.NewBaseFrom(decs, prefix)` and `job.NewBaseFrom(decs, prefix)` resolve each stage
    and job by its own name `<prefix>.<name>`, and `Base.Named(sub)` (Python `named`) scopes a
    set's stages or jobs beneath `sub`;
  - `Decorations.Subject(tier, name)` and `Decorations.Verify(prefixes...)` (Python `subject`,
    `resolve`, `verify`): a resolution error is recorded and fails `Verify`, as does an override
    under the prefixes that no component resolved.

## [0.0.10] - 2026-10-17

Python: `techai-webutils` 0.5.3.

### Changed

- Breaking: `workflow.Base` is an embeddable base like every other tier's. A workflow embeds it
  and runs each operation as a read (`Exec`, no transaction), a command (`ExecTx`, one
  transaction) or a saga (`Exec` whose body commits each local step with `InTx`, undecorated).
  `NewBase(name, tx, deps)` takes the workflow's name. `Func`, `Wrap`, `Read` and `Tx` are
  removed. Python: `WorkflowBase(name, tx, deps)` with `exec`, `exec_tx` and `in_tx`; `func`,
  `wrap`, `read` and `tx` are removed.
- Breaking: a workflow's series and spans are labelled by the workflow's name and the operation
  (`{workflow=<name>, operation=<op>}`, span `<name>.<op>`), in place of
  `{workflow=<op>, operation=Execute}`.
- `ExecTx` and `InTx` (Python `exec_tx`, `in_tx`) fail INTERNAL on a context already in a
  transaction, or with no transaction manager, without running their body.
- Breaking: the outbox relay moves from `services/outbox` to `workflows/outbox`, since a pass is a
  saga. `NewRelay(cfg, tx, store, sink, …)` takes the transaction manager its writes commit
  through: the claim commits in one transaction, delivery runs with none open, and each row's
  finalize commits in its own. An outcome is counted once its finalize commits.
- Breaking: the `postgres` outbox store's writes (`Claim`, `MarkSent`, `Retry`, `Park`,
  `DeleteSentBefore`) run on the `*sql.Tx` bound to the context and fail INTERNAL when none is;
  `Stats` reads on the bound transaction when there is one. `outboxtest.Harness` takes the `Tx`
  its writes run in.

### Added

- `store.Base.Write(ctx, op, fn)`: run a store write through the store tier only inside a
  transaction; outside one it fails INTERNAL without running `fn`.
- Python `core.interfaces.repository.in_transaction()` and `marking_transaction()`, the mirror of
  Go's `interfaces.InTx` and `WithInTx`.
- `workflow.Base.Pass(op, pass)`: run a background loop's pass as one decorated operation with no
  transaction; its method value is a `loop.Decorator`, in place of `Wrap`. Go only, as
  `workflows/loop` has no Python mirror.
- `stores/sqltx`: the `database/sql` transaction manager. It binds the open `*sql.Tx` to the
  context (`sqltx.Tx(ctx)`), runs after-commit hooks, and fails INTERNAL on a nested
  transaction.
- `tests/fixtures.Must(v, err)`: a test's wiring of a `(T, error)` constructor, panicking on the
  error.

### Fixed

- `stream.NewMetrics`: the depth gauges could stay one item off for as long as the producer was
  blocked, when the producer's and the consumer's updates raced; each change and its report now
  happen under one lock.

## [0.0.9] - 2026-10-17

### Added

- `core/interfaces.OutboxRepository` and `repository.Base.Outbox(store)`: the outbox store run
  through the repository tier. `Claim` runs without retry (it leases rows and counts an
  attempt); `MarkSent`, `Retry`, `Park`, `Stats` and `DeleteSentBefore` get the full chain.

### Changed

- `outbox.NewRelay` takes an `interfaces.OutboxRepository`. The method set is the
  `OutboxStore`'s, so existing callers compile; build the argument with
  `repository.Base.Outbox` to put the relay's store calls behind the repository tier.

## [0.0.8] - 2026-10-17

Python: `techai-webutils` 0.5.2.

### Added

- `decorate.LoadDecorations(loader, collaborators)` (Python `Decorations.load`): read the
  decoration section and build the `Decorations` in the one call a composition root makes.
- A generated `MetricsQuerier` mock.
- `tools/decorgen` (`go run …/go/tools/decorgen/cmd/decorgen -source <pkg> -out <file>
  <Interface>…`): generates a `Decorated<Name>` per interface whose context-first,
  error-last methods run through a `decorate.Subject` (named by the method) and whose other
  methods pass through — the Go counterpart of Python's runtime `decorate(client, base)`.

### Changed

- Breaking: `job.Base.Local(name, group, fn)` replaces `job.Base.Runnable` and
  `core/interfaces.Runnable` (and its mock): a runner-less job is a name, a group and a
  function, with no adapter type to implement.
- Breaking: a Connect client call is retried only when its schema declares the procedure
  idempotent (`idempotency_level` `NO_SIDE_EFFECTS` or `IDEMPOTENT`); a procedure of unknown
  idempotency runs at most once, since its first attempt may have landed.

### Removed

- Breaking: the config fields the decoration tiers replaced — `transport.rate_limit`
  (`transport.RateLimitConfig`; a controller's rate limit is `decoration.controllers`),
  `replay.op_timeout` (`infra.ReplayConfig.OpTimeout`; the replay client's timeout is
  `decoration.clients`), `pipelines.timeout` (`pipelines.Config.Timeout`) and the
  `schema/workflows` package (`workflows.timeout`); a pipeline's and a workflow's timeout
  are `decoration.pipelines` and `decoration.workflows`.

### Fixed

- `decoration.Load` keeps a dotted component name (`outbox.sqs`, `seed.ingress.gateway`): the
  layered YAML loader split such an override key into nested maps, so it decoded as an empty
  override of its first segment and was dropped. An override may be written as one dotted key
  or nested by segment.

## [0.0.7] - 2026-10-13

### Added

- Python parity with the Go repository, service, pipeline and workflow tiers:
  `foundation/decorate` (`OpMiddleware`, `chain`, `exec_op` and the recovery, tracing, metrics,
  logging, auth, timeout, retry and circuit-breaker middlewares); `repos.repo_op_chain` +
  `RepoOpDeps` and `services.service_op_chain` + `ServiceOpDeps`, which decorate custom repository
  queries and domain service operations with the tier's CRUD stack; `DelegatingRepository` and
  `DelegatingCrudService`, so a consumer type inherits decorated CRUD and adds only its custom
  ops; `ServiceBuilder.with_validation`, `with_metrics` and `with_tracing`; `pipelines.then`
  (Go `pipeline.Stage.Then`); and `workflows.tx_workflow` (Go `workflow.Base.Tx`).
- One shape for the Go request tiers (pipeline, workflow, service, repository), on one engine:
  `decorate.Tier` (a tier's name and layer order, as data), `decorate.Deps` and
  `decorate.Subject` (`Exec[R]`), plus role decorators (`decorate.Reader`, `Lister`, `Writer`,
  `Inserter`, `Deleter`, `Exister`) from which every decorated CRUD shape is composed. Each tier
  package is one file with a `Tier()` and a `Base` whose helpers are generic methods (Go 1.27):
  `pipeline.Base` (`Stage`, `FanOut`; `pipeline.Stage.Then`), `workflow.Base` (`Func`, `Wrap`,
  `Read`, `Tx`), `service.Base` (embeds `Exec`; `CRUD`, `CRUDNoList`, `OpService`) and
  `repository.Base` (embeds `Exec`; `CRUD`, `ReadListExist`, `CRUDNoList`, `TxSafeInsert`), with
  `repository.Cached` for the read-through entity cache.
- The store tier, `go/stores`, between the clients and the repositories. `stores/store`:
  `Tier()` (Tracing → Metrics → Logging → Timeout, decorated by `decoration.stores`),
  `Decorate(store, name, deps)`, and `Base[C]` (`NewBase(name, client, deps)`; `Exec` through
  the tier, `Client(ctx)` the transaction-bound client) with `WithClient` / `ClientFrom`; kinds
  `KindEnt` / `KindGORM`, selected by `stores.kind`. `repository.DecoratedFromConfig` puts its
  store behind the store tier.
- `core/interfaces.ReadListExistStore`, `CRUDNoListStore`, `CRUDNoListRepository` and
  `InsertOnlyStore`, with generated mocks for every role interface and `OpService`;
  `fixtures.Workflows(tx)` for tests that build workflows.
- Configurable decoration for every tier. `foundation/config/schema/decoration` (`Config`,
  `Load`, `DefaultConfig`, `Tier`, `Layers`, `Merge`) gives the clients, workflows, pipelines,
  services, repositories, stores and jobs tiers each `defaults` plus per-component `overrides`
  keyed by the component's name; every layer (recovery, tracing, metrics, logging, auth, timeout,
  retry, circuit breaker, bulkhead) is switched and tuned there, and a partial section changes
  only what it sets. `decorate.Decorations` (`NewDecorations(cfg, Collaborators)`, `Deps(tier,
  name)`) and `decorate.Build` turn a component's resolved layers into its `decorate.Deps`
  (`Deps.SkipRecovery` drops recovery). The default keeps today's behavior: clients, workflows
  and jobs observed, the pipeline, service, repository and store tiers not; retry and a breaker
  on repositories; a 30 s timeout, bulkhead and breaker on the `storage`, `outbox.sqs`,
  `outbox.s3` and `prometheus` clients.
- The execution substrate in the same shape: `job.Tier()` and `job.Base` (`Func`, `Runnable`,
  `Wrap`), which decorate every job once; `engine.Pool` (`FanOut` as a generic method);
  `engine.Step` / `engine.Steps` (`Serial`); and a chainable `*gate.Gate` (`Observe`, `Run`,
  `RunLocal`).
- The clients tier in the same shape. `clients/client` holds the client decoration tier
  (`client.Tier()`: Bulkhead → Retry → CircuitBreaker → Timeout → Tracing → Metrics → Logging),
  `client.Base` (`Once`, `Do`, `DoOnce`, `Stream`), `client.NewHandlerBase` (observed, never
  retried — a message handler) and the kind registry `client.Kinds[C, D, T]` (`New`, `Build`,
  which takes the family's layers from `Decorations` under the client's `Config.Name`). Every
  family is a root `<family>.go` (`Kind` constants, a data-only `Config`, a `Deps`, a kinds table,
  `NewFromConfig(ctx, cfg, deps)`), a `decorated.go` with `Decorate(base, name, deps)` where the
  family is decorated, and one subpackage per backend. `foundation/decorate` gains the
  `LayerBulkhead` layer (`decorate.NewBulkhead`, `Deps.Bulkhead`); its timeout codes a deadline
  overrun `CodeTimeout`.
- `clients/cache/stub` and `transport/server/stub`, so every family with a meaningful stub boots
  with no infrastructure (`database` and `rpc` default to `postgres` and `grpc`).
- `core/interfaces.CQLSession` (`CQLQuery`, `CQLIter`, `CQLBatch`, `CQLBatchKind`): the CQL
  contract the analytics store runs on, with generated mocks.
- The controller tier: `transport.Tier()` (tracing as a server span → metrics → logging →
  recovery → rate limit → bulkhead → auth → timeout), switched and tuned per controller by
  the new `decoration.controllers` tier; `transport.Base` (`NewBase`, `Handler`) runs a REST or
  RPC handler through it. `transport.Interceptors` lays the tier out for an RPC framework, and
  `transport/connect/interceptors.ServerOptions` (with `Edge{Authn, Inner}`) and
  `transport/grpc/interceptors.ServerOptions` run every Connect and gRPC server RPC through it,
  their status-aware tracing, metrics and access logs standing in for the tier's own.
- `decorate.LayerRateLimit` (`NewRateLimit`, `Deps.RateLimiter`; `decoration.rate_limit`) and a
  shedding bulkhead (`Deps.ShedLoad`; `decoration.bulkhead.shed`, `bulkhead.Shed`): an operation
  over the rate, or arriving at a full bulkhead, fails `CodeResourceExhausted` at once.
  `decorate.Tier.Middleware` builds one layer, for protocol adapters.
- `clients/rpc/wire.MetadataCarrier`, the OTel carrier over gRPC metadata.
- Python (`techai-webutils` 0.5.1): every tier decorated like Go's, from the same `decoration`
  config section. `foundation/config/decoration` (`DecorationConfig`, `Tier`, `Layers` and the
  retry, circuit-breaker, bulkhead and rate-limit tunings; `default_config`, `from_mapping`,
  `load`) reads the YAML the Go services read, with Go durations parsed by
  `foundation/config/duration.parse_duration`. `foundation/decorate` (a package now) adds
  `Layer`, `Tier`, `Subject`, `Deps`, `Observability`, `Decorations`, `Collaborators` and the
  bulkhead (waiting or shedding) and rate-limit middlewares; `foundation/resilience/retrier`
  adds `ExponentialRetrier`. Each tier has Go's `tier()` and a base built
  `from_decorations(name, decorations)`: `clients.client.ClientBase` and `decorate` (a client
  whose every coroutine method runs through the client tier), `controllers.ControllerBase`,
  `repos.RepositoryBase`, `services.ServiceBase`, `pipelines.PipelineBase` (`stage`, `fan_out`;
  `Stage.then`), `workflows.WorkflowBase` (`func`, `wrap`, `read`, `tx`) and
  `execution.job.JobBase`. `core/interfaces/tracer.SpanKind` sets a span's kind.
- Python gRPC server and client on the controller and client tiers.
  `controllers/grpc/interceptors.server_interceptors(name, deps, Edge(authn, inner))` lays the
  controller tier out as `grpc.aio` interceptors (`controllers.interceptors.lay_out`, the
  `transport.Interceptors` twin) with gRPC-native `TracingServerInterceptor`,
  `MetricsServerInterceptor` (`grpc_server_requests_total`, `grpc_server_duration_seconds`) and
  `LoggingServerInterceptor`; `service_auth` and `ValidatingServerInterceptor` are its edge
  interceptors. `clients/rpc/grpc/interceptors.client_interceptors` runs each unary call through
  the client tier and injects the trace context and the service token;
  `new_rpc_channel_from_config(config, decorations)` installs it, named by the new
  `RpcConfig.name` and carrying `RpcConfig.service_token`.
- Python messaging on the client tier, as Go's: `clients.messaging.decorate` runs each publish
  through the client tier under the new `MessagingConfig.name` (op: the topic), and both
  backends run every handler call through the handler tier as `<name>.handler`. The publisher's
  trace context rides SQS message attributes and memory-broker metadata, and the handler
  continues it (`foundation/tracer.inject` / `continued`). `new_messaging_from_config` and
  `new_messaging_subscriber_from_config` take `decorations` and a shared memory `broker`.

### Changed

- Breaking: server transport moved out of `clients/` into `transport/`: `clients/transport` →
  `transport/server` (`NewFromConfig`, `Config`, `KindStub`, `KindConnect`) with
  `transport/server/stub`; the Connect server → `transport/connect`; the Connect server
  interceptors → `transport/connect/interceptors`; the gRPC server and its tracing, metrics and
  logging interceptors → `transport/grpc` and `transport/grpc/interceptors`. The Connect client
  options moved to `clients/rpc/connect/interceptors.ClientOptions`.
- Breaking: removed the hand-ordered server builders and the interceptors the controller tier
  replaces — Connect `NewServerBuilder`, `RecoveryInterceptor`, `RateLimitInterceptor`,
  `BulkheadInterceptor`; gRPC `NewServerBuilder`, `RecoveryServerInterceptor`,
  `RateLimitServerInterceptor`, `BulkheadServerInterceptor` — and `transport/decorators`
  (`HandlerBuilder`), replaced by `transport.Base`. A server's observability now wraps its
  recovery and load shedding, so a rejected or panicking RPC is still traced, counted and logged.
- Breaking: the JSON:API codec moved to `foundation/jsonapi` — the route table (`Role*`,
  `RouteEntry` with the new `Resource()`, `ResourceConfig`, `Config.MatchRoute`), the
  `Transform*` functions and `MemberCode`; `transport/jsonapi` keeps `Middleware` (now taking a
  `foundation/jsonapi.Config`) and `IsRESTRequest`. The generic converters moved from
  `transport/rpc` to `foundation/convert` (`EnumMapper`, `NewEnumMapper`, `ParseUUID`,
  `Int32OrPanic`, `CountToInt32`); `transport/rpc` keeps the Connect error mapping.
- Breaking: the request tiers' builders, decorator subpackages and pass-through bases are
  replaced by the tier `Base`s. Removed: `pipeline.BasePipeline` / `NewBasePipeline` /
  `pipeline.Then`; `workflow.BaseWorkflow` / `NewBaseWorkflow` / `NewTxWorkflow`; the
  `pipelines/pipeline/decorators`, `workflows/workflow/decorators`, `services/service/decorators`
  and `repos/repository/decorators` packages; `service.BaseService` / `service.New` /
  `NewCRUDNoListService` / `OpChain`; `repository.BaseRepository` / `repository.New` /
  `NewReadListExistRepository` / `NewCRUDNoListRepository` / `NewTxSafeInsertRepository` /
  `OpChain` / `NewOpChain` / `OpDeps`; the `services` package (`Base`, `Build`); `decorate.MetricsSpec`;
  `interfaces.DecoratedRepository` / `DecoratedService` (use `Repository` / `Service`).
  `decorate.NewLogging`, `NewTracing`, `NewMetrics` and `NewRecovery` take `(…, tier, name)`.
  `repository.DecoratedFromConfig` keeps its signature and returns `interfaces.Repository`.
- Breaking: every request tier emits `<tier>_operations_total`, `<tier>_errors_total` and
  `<tier>_operation_duration_seconds` labelled `{<tier>, operation}` (pipelines and workflows
  emitted `<tier>_executions_total` / `<tier>_execute_duration_seconds` by name only; the
  repository label was `repo`), and spans carry `<tier>.name` / `<tier>.operation`.
- Breaking: the execution substrate drops its builders and standalone runners. `job.Adapt` →
  `job.Base.Runnable`; `job/decorators` → `job.Base` (jobs emit `job_operations_total` /
  `job_errors_total` / `job_operation_duration_seconds` in place of `execution_job_runs_total` /
  `execution_job_duration_seconds`, and a job whose results fail is no longer a `failed` outcome);
  `engine.FanOut(ctx, items, n, fn)` → `engine.Pool(n).FanOut(ctx, items, fn)`;
  `engine.NewStep` / `StepWarnOnly` / `RunStepsSerial` → `engine.Step{…}` / `engine.Steps.Serial`;
  `gate.NewGate(…)…Build()` → `gate.New(…)…`, `WithObserver` → `Observe` (nil keeps the
  current observer), `gate.RunGate(ctx, r, root, g)` → `g.Run(ctx, r, root)` and
  `gate.RunGateNoRunner(ctx, g)` → `g.RunLocal(ctx)`. Removed as unused: `job.New` / `Builder` /
  `Job` / `JobConfig` / `Single` and its options, `job.When` / `Conditional`, `job.Tag` /
  `TaggedJob` / `FilterByLang` / `LangTag`, `engine.WorkUnit`, `engine.RunStepsParallel`,
  `engine.StepFunc` and `engine.WithObserverCtx` / `ObserverFromCtx`.
- Breaking: client kinds are strings (`client.Kind`) and every family builds through
  `NewFromConfig(ctx, cfg, deps)` with its runtime collaborators (observability, SDK clients,
  shared Redis client, …) in a `Deps`, never in `Config`. Removed: each family's `New(kind,
  opts...)`, functional options (`With*`), `Kind.String()`, `ParseKind` and `ToOptions`;
  `messaging.NewPublisher` / `NewSubscriber` / `NewAdapter` (use `messaging.NewFromConfig` /
  `NewConsumerFromConfig`); `storage.New`; `prometheus.New` / `HTTPDoer` / `DecorateDoer` /
  `Sample`, now in `clients/prometheus/http`. `messaging.Config` takes the env-bound
  `infra.SQSConfig` plus `Receive` (nack delay, backoff, long poll); `outbox`, `lock`,
  `replaybuffer`, `prometheus` and `analytics` take their client-tier tuning as `Client
  client.Config` (outbox's `Resilience` is renamed). `outbox/sqs.New` and `outbox/s3.New` take
  the SDK client as an argument instead of `Config.API`. `connector.NewSourceBuilder(cfg, deps)`.
  `sqs.NewPublisher` and `sqs.NewSubscriber` take a `ctx` (`NewPublisherContext` is removed).
- Breaking: `clients/cassandra` is renamed `clients/cql`, with string kinds `cassandra` (default)
  and `keyspaces`; each kind subpackage dials through the gocql adapter in `clients/cql/driver`
  (`cassandra.Cluster` / `keyspaces.Cluster` build the configuration without dialing).
  `cql.Session` and friends move to `core/interfaces.CQLSession` etc. `analytics.Config`'s
  `Cassandra` field is `CQL`, and `analytics.Deps.Dial` replaces `SessionFactory`.
- Breaking: one decoration engine for the clients tier. Removed: `clients/decorators` (`Stack`),
  `foundation/decorator`, and the `analytics`, `cache`, `connector`, `jobs`, `lock`,
  `messaging`, `outbox`, `replaybuffer` and `storage` `decorators` packages. Decorated clients
  emit `client_operations_total` / `client_errors_total` / `client_operation_duration_seconds`
  labelled `{client, operation}`, replacing `lock_operation*`, `replaybuffer_operation*`,
  `messaging_handle_*` (a subscriber's handler is the client `messaging.handler`) and the
  analytics store's `analytics_executions_total` / `analytics_execute_duration_seconds` /
  `analytics_errors_total`. `cache` is decorated fail-open (a tier failure reads as a miss) and
  keeps `cache_hits_total` / `cache_misses_total` labelled `{cache}`;
  `cache_operation_duration_seconds` is `client_operation_duration_seconds{client="cache"}`.
- Breaking: decoration comes from config, not hand-passed collaborators. Every client family's
  `Deps` embeds `decorate.Decorations` (and its `Config` gains `Name`, replacing `Client
  client.Config`); `client.Config` / `DefaultConfig` / `DepsFromConfig`, `decorate.Tiers` /
  `NewTiers` and `reswire.NewRetrier` / `NewBreaker` / `NewBulkhead` are removed.
  `repository.DecoratedFromConfig` takes `Deps{Decorations, Cache, IDOf}`, returns an error, and
  `Settings` keeps only `CacheTTL` / `CacheVersion`. `river.NewInsertClient` takes the
  `decorate.Decorations` and runs each insert as the `river.insert` client
  (`river.InsertClientName`), resolved from `decoration.clients`. The messaging SQS and Redis
  backends take a ready-built `Handlers client.Base` in place of `Metrics` / `Tracer` /
  `HandlerTimeout`.
- Breaking: RPC clients run on the client tier. `clients/interceptorcore` and the per-concern
  client interceptors are removed — gRPC `ClientBuilder`, `StreamingClientBuilder`,
  `Retry*`, `CircuitBreaker*`, `Timeout*`, `Metrics*Client*`, `Tracing*Client*`,
  `Logging*Client*` and `ServiceAuth*ClientInterceptor`; Connect `ClientBuilder`,
  `RetryInterceptor`, `CircuitBreakerInterceptor`, `TimeoutInterceptor` and
  `ClientTracingInterceptor`. In their place `interceptors.ClientOptions(base, serviceToken)`
  (gRPC) and `interceptors.ClientOptions(base)` (Connect) run each call through a
  `client.Base`, and `rpc.NewFromConfig` installs them (`rpc.Config` gains `Name` and
  `ServiceToken`; `rpc.Deps` embeds `decorate.Decorations`). RPC client series are
  `client_*{client, operation="pkg.Service/Method"}`, replacing `grpc_client_*` and
  `grpc_client_stream_*`; a retried call returns its last error rather than Unavailable
  "retries exhausted". A gRPC stream's open is never retried.
- `clients/rpc/wire` (`FromError`, `Code`, `ToGRPC`, `ToConnect`): the RPC-status ↔ domain-code
  codec; `transport/rpc.FromRPCError` delegates to it. `Unimplemented` now maps to
  `CodeInvalidInput` (was `CodeUnknown`), so it is never retried.
- `client.Base.Open`: open a long-lived stream with the client's timeout bounding only the open.
  The client tier's spans are `SpanKindClient` (`decorate.Tier.SpanKind`; `decorate.NewTracing`
  takes the kind). `bulkhead.Shed` runs a call only when a slot is free (the server bulkhead
  interceptors use it).
- Fixed: the gobreaker circuit breaker's rejection (open, or half-open over quota) is
  `CodeUnavailable` instead of an uncoded error. The exponential retrier's `MaxRetries` counts
  retries as documented — it made `MaxRetries` total attempts, one fewer than configured.
- Breaking: persistence moves to `go/stores`. `repos/repository/compiler/ent` and
  `repos/repository/entlist` → `stores/ent` (`compiler.Apply` → `ent.Apply`); the
  `repos/repository/compiler` Kind enum (with its never-implemented mongo / elastic kinds) is
  removed; `repos/adapters/gorm` → `stores/gorm` (`Kind` is the string `"postgres"`);
  `repos/errors` → `stores/errors` (`NewDBMapper(kind string)`, `KindPostgres = "postgres"`).
  Config: `repos.compiler.kind` → `stores.kind`; `repos.timeout` is removed (the decoration
  config's repositories tier owns it).
- Breaking: `core/errctx` is merged into `core/errors`: `errctx.WithSink` / `Capture` /
  `Captured` are `errors.WithSink` / `Capture` / `Captured`.
- Breaking: the outbox store moves to the store tier. `repos/outbox/pgstore` →
  `stores/outbox/postgres`; `stores/outbox.NewFromConfig(ctx, cfg, deps)` builds it by kind
  (`KindStub` default, `KindPostgres` over `Deps.DB`) behind the store tier, named `Config.Name`
  (default `outbox`). `interfaces.OutboxStore` gains `DeleteSentBefore`. The test-only
  `outboxtest.SQLStore` reference store is removed; the conformance suites run against the
  postgres kind.
- A message handler continues its publisher's trace: `tracer.Inject` / `tracer.Extract`
  carry the process propagator's context (traceparent, tracestate, baggage) on SQS message
  attributes and memory-broker metadata, and the SQS subscriber hands a message's string
  attributes to the handler as `Message.Metadata`. Redis Pub/Sub carries the payload alone, so
  a trace stops at a Redis channel.
- Removed the unused jobs client: `clients/jobs` (`NewFromConfig`, `Config`), `core/interfaces`
  `Job`, `Worker`, `PeriodicJob`, `JobEnqueuer`, `JobScheduler` and `WorkerRegistry`, and the
  River `Client` / `Config` / `EventPublisher` / periodic jobs / workers;
  `clients/jobs/river` keeps `InsertClient`, `Migrate` and `Runtime`. Also removed the dead
  `messaging/sqs.Adapter`.
- Breaking (Python, 0.5.1): the tier builders, op chains and proxies are replaced by the tier
  bases. Removed: `foundation.decorator`; `repos` `RepositoryBuilder`, `BaseRepository`,
  `repo_op_chain`, `RepoOpDeps`; `services` `ServiceBuilder`, `BaseCrudService`,
  `service_op_chain`, `ServiceOpDeps`, the op-service `build`; `pipelines` `PipelineBuilder`,
  `AsyncPipelineBuilder`, `BasePipeline`, `BaseAsyncPipeline`, `then`; `workflows`
  `WorkflowBuilder`, `AsyncWorkflowBuilder`, `BaseWorkflow`, `BaseAsyncWorkflow`, `tx_workflow`;
  `controllers.decorators.HandlerBuilder`; `execution.job.decorators`; the client proxies
  (`LoggingProxy`, `RetryProxy`, `CircuitBreakerProxy`, `MetricsProxy`, `HedgeProxy`,
  `RateLimitProxy`, …) with `new_client_stack_from_config` / `ClientStackConfig`, and the
  `event_stack` / `job_stack` helpers. The synchronous pipeline and workflow variants are gone.
  The tier series follow Go's names: `<tier>_operations_total`, `<tier>_errors_total` and
  `<tier>_operation_duration_seconds`, labelled `{<tier>, operation}` (the client tier drops the
  former `outcome` / `code` labels).
- Breaking (Python): the gRPC server moved under the controller tier. `clients.transport.grpc`
  (`GracefulServer`, `ServerConfig`, `create_server`), `clients.rpc.grpc.errors` and
  `clients.rpc.grpc.interceptors.auth` → `controllers.grpc`; `ServerInterceptorBuilder` and the
  client `InterceptorBuilder` with its retry, timeout, circuit-breaker, logging, metrics and
  tracing interceptors are removed — use `server_interceptors` and `client_interceptors`.
- `techai-webutils` versions: 0.5.0 carried the Python tier additions above (no Go change); 0.5.1
  carries the breaking Python changes above.
- Breaking (Go): `transport/grpc/interceptors.ServerOptions(name, deps, edge)` takes an `Edge`
  (`Authn` unary and `StreamAuthn` stream interceptors, run just before Auth) and now decorates
  stream RPCs too (no timeout on a stream); `Tracing`, `Metrics` and `Logging` gain
  `*StreamServerInterceptor` twins.
- The controller tier is the edge (`decorate.Tier.Edge`, Go and Python): a REST handler's failure
  is logged at Warn for a client fault and at Error otherwise, where inner tiers log at Debug.
- Messaging spans carry their role, Go and Python: a publish is a PRODUCER span
  (`client.NewProducerBase` / `ClientBase.producer`) and a handler call a CONSUMER span
  (`client.NewHandlerBase` / `ClientBase.handler`), where both were CLIENT spans.
- `client.Kinds.AtMostOnce` lists the kinds `Build` never retries; the Redis messaging
  publisher uses it in place of a special case in `messaging.NewFromConfig`.
- Python: a decorated client (`clients.client.decorate`) forwards `async with` to the client
  it wraps; a refused auth layer raises `ForbiddenError("<name>.<op>: not allowed")`.
- A controller's bulkhead sheds by default once enabled (`decoration.controllers` defaults
  `bulkhead.shed: true`; the bulkhead itself stays off), Go and Python.
- Recovery logs a panic with its stack even when the tier's logging layer is off
  (`decorate.Deps.PanicLogger` / Python `Deps.panic_logger`, set by `Decorations` whenever
  recovery is on).

### Fixed

- Python: a `null` decoration section (an empty YAML key) decodes as its default instead of
  `None`.
- A tier rejection on the Connect and gRPC servers (a denial, a rate limit, a panic) answers
  only its code's client-safe message (`clients/rpc/wire.SanitizeConnect` / `SanitizeGRPC`;
  Python `controllers.grpc.safe_status`); the real error is captured for the access log instead
  of reaching the caller.
- A gRPC server continues its caller's trace: `TracingServerInterceptor` extracts the W3C
  trace context the client injected into the incoming metadata instead of starting a new
  trace per hop.
- Python: the gRPC client's span was tagged `kind="client"` as an attribute instead of being a
  CLIENT span, and the client injected neither the trace context nor the service token; both
  now ride every call. A rate-limited Python gRPC call was answered UNIMPLEMENTED; the
  controller tier answers RESOURCE_EXHAUSTED.

## [0.0.6] - 2026-10-12

### Added

- `workflows/loop.Spec` + `NewGroupFromSpecs`: a service declares its background loops as
  data (run, name, op, schedule) and the composition root builds one decorated `Group`.
- `core/interfaces.KeyedLimiter` and its in-process backend `foundation/resilience/bulkhead/keyed`:
  a non-blocking per-key concurrency cap (one tenant cannot take every slot).
- `foundation/config.Section[T]`: unmarshal and validate one typed config section (value- or
  pointer-receiver `Validate`); `foundation/tracer.NewFromTracing`: a service's tracer from
  the tracing section, falling back to noop so a missing collector never blocks boot.
- `foundation/chartspec.Validate`: validate an already-decoded `types.ChartSpec` exactly as
  `Parse` validates JSON, so a proto-mapped spec needs no JSON round trip. A shelf node with
  both a field and an operator is now `CodeInvalidInput` on both paths.
- `repos/outbox/pgstore`: the production PostgreSQL `OutboxStore` over a product's own outbox
  table, named by config (table, key, tenant and attribute columns, lease, error cap), plus
  `DeleteSentBefore` for retention; proven against the `outboxtest` conformance suite.
- `repos/repository.OpDeps` + `NewOpChain`: a repository's custom-op chain built from one
  bundled value instead of six positional collaborators.
- `foundation/resilience/pausegate`: a receive gate that closes for a configured pause after an
  outage-coded error (default `CodeUnavailable`), with an optional paused gauge, so a consumer
  stops pulling messages it cannot process during a downstream outage.

### Changed

- Python `new_client_stack_from_config` is generic: it returns the stack typed as the client it
  was given, so callers no longer `cast` the result.
- `techai-webutils` is published as 0.4.0. PyPI already holds 0.1.0 through 0.3.3 from the
  package's earlier release line, which also made those the newest by version; continuing above
  them means no collision and an unpinned install gets this line. The release PR now sets the
  Python version by hand (AutoGitSemVer is removed: the repo's Go `v*` tags reset its count).
- Releases are cut by merging to `main` (`scripts/release.sh`): the Go module is tagged `vX.Y.Z`
  from the newest `CHANGELOG.md` section, and the Python package is published and tagged
  `techai-webutils-vX.Y.Z` from its pyproject version. A tag push no longer triggers a release,
  and CI's `release-check` fails a PR whose versions would re-release or go backwards.
- `core/interfaces.AnalyticsStore` embeds `HealthChecker` (breaking for out-of-tree
  implementations): the Cassandra store's `Readiness` runs `SELECT release_version FROM
  system.local` and is `CodeUnavailable` when stopped or unreachable; the stub is always ready;
  the decorated store delegates the probes undecorated.

## [0.0.5] - 2026-10-11

### Fixed

- `clients/cassandra` (self-managed kind): a cluster with `DisableHostDiscovery` selects hosts
  DC-aware round robin instead of token-aware. With one pinned endpoint token awareness routes
  nothing, and gocql v1.7.0's token-aware policy dereferenced a nil host once that endpoint
  left its ring during an outage, crashing the process from a driver goroutine. Discovering
  clusters keep the token-aware policy.

## [0.0.4] - 2026-10-11

### Added

- `clients/messaging/sqs.NewAWSClient`: builds the SDK SQS client the publisher and subscriber
  use (region, endpoint override, static or default-chain credentials) for a caller that
  sends through the SDK directly. An access key without its secret is `CodeInvalidInput`.
  No I/O until the first call.
- `go/tests/mocks`: generated mocks for `CacheInvalidator`, `Encryptor`, `EventPublisher`,
  `JobEnqueuer`, `JobScheduler`, `WorkerRegistry`, `Locker`, `CountingPublisher`,
  `MessageConsumer`, `Repository`, `Source` and `Transaction`, so a consumer imports the
  engine's mocks instead of regenerating them.
- `testdata/analytics_fact.golden.json`: a dim holding `<`, `>`, `&` and U+2028 pins that Go
  and Python escape them identically.
- `pipelines/pipeline.Then`: composes two pipelines into one, the first's output feeding the
  second. An error from the first is returned unchanged and the second does not run; each
  stage keeps its own decorators. A nil stage panics.
- `workflows/loop`: background work as decorated workflow passes. `Pass` adapts a
  `func(context.Context) error` into a `Workflow[struct{}, struct{}]`. `NewTicker` runs a pass
  per `Config.Interval` (back to back when zero; `RunAtStart` adds a startup pass), logs a
  failed pass and waits `ErrorBackoff`, and returns nil when its context ends. A negative
  duration is `CodeInvalidInput`. `Group` is an `interfaces.Lifecycle` that runs `Runner`s
  (`RunnerFunc` adapts a function) together for the lifetime of its `Start` context and logs
  one that stops with an error without stopping the others; a runner or pass that fails
  after the shutdown began is logged at debug, or not at all when it returns the context's
  own error; `Stop` cancels and waits within its context (`CodeTimeout` /
  `CodeCanceled`), and a second `Start` is `CodeConflict`.

## [0.0.3] - 2026-10-11

### Added

- `core/interfaces.Stream[T]`: a pull-based, closable sequence that every large result can
  travel on. `Close` may come from another goroutine and ends a running `Next`.
- `foundation/stream`: `FromSlice`, `Chunk` (greedy split at a byte budget; an oversized item
  is `CodeResourceExhausted`) and `Collect` (drain under a byte budget, closing the source
  on every path). `Buffer` decouples producer from consumer, selected by `Kind` + `Config` +
  `NewFromConfig` (`ParseKind`: `direct`, the default, or `bounded`, which reads ahead on a
  goroutine bounded by item count and bytes and blocks the producer when full). A context
  deadline ending a read is `CodeTimeout`; a cancellation is `CodeCanceled`. `NewMetrics`
  decorates a `Buffer` with the `stream_buffer_items` and `stream_buffer_bytes` gauges and
  the `stream_buffer_producer_wait_seconds` histogram, labelled `buffer`.

## [0.0.2] - 2026-10-11

### Changed (breaking)

- `foundation/listquery`: `Set`, `NewSet` and `ParseList` are removed. `ParseSort(m, spec)`
  sorts against the `Map`: only fields declared with `Field.Sortable()` may be sorted, and an
  unknown, unsortable or repeated field, an empty token or a bad direction is
  `CodeInvalidInput` instead of being dropped.
- `foundation/chartspec`: `CubeSchema` is replaced by `listquery.Schema`; `Compile` and `Drill`
  take it.
- `core/types.ChartSpec`: `FilterJSON json.RawMessage` is replaced by `FilterTree *FilterNode`
  (the wire key stays `filter`).

### Added

- `core/types.FilterNode`: the filter tree with a JSON codec for the listquery grammar, and
  `MaxFilterDepth`. `FilterOperator.Known` reports whether an operator is one of the defined
  set.
- `foundation/listquery.ParseFilter`: checks a `FilterNode` against a `Map`; `Parse` is now
  built on it. Integers outside ±(2^53−1) are rejected, and so is an empty or unknown
  operator in a tree built in code (`CodeInvalidInput`).
- `testdata/listquery/filters.golden.json`: the shared filter corpus.
- `foundation/chartspec`: a content-addressed node encoding for `ChartSpec`. `Node` and `Hash`
  (SHA-256 over `"chartspec/v1\x00"` and the node's RFC 8785 canonical JSON); `Encode` splits a
  spec into a `Tree` of shared nodes, `Decode` rebuilds it through a `NodeGetter` and verifies
  each node against its hash, and `Diff` reports the changed paths between two roots as
  `Change`s (a zero side is one root `Change`). `Encode` rejects an unknown filter operator,
  stores a nil `[]any` operand as an empty array, and treats a typed-nil field as absent. New
  dependency: `github.com/gowebpki/jcs`.
- `testdata/chartspec/nodes.golden.json` and `testdata/chartspec/specs.golden.json`: pinned
  node and root hashes.
- `clients/cassandra`: `CassandraConfig.DisableHostDiscovery` pins a cluster reached through
  a proxy, tunnel or port mapping to its one IP-literal contact point, translating every
  address the cluster advertises back to it; `ReconnectInterval` sets how often downed
  hosts are retried. `WithDisableHostDiscovery` and `WithReconnectInterval` set them.

## [0.0.1] - 2026-10-10

### Added

- Initial release of the Go module `github.com/gt-tech-ai/knowledge-engine-toolkit` and the
  Python package `techai-webutils`: the layered substrate (core → foundation → clients →
  repos → services → pipelines → workflows → transport), its `Kind` + `Config` factories,
  decorator stacks, the execution fan-out engine, and the test fixtures and generated mocks.
  `ARCHITECTURE.md` describes each layer.

[0.0.72]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.71...v0.0.72
[0.0.71]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.70...v0.0.71
[0.0.70]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.69...v0.0.70
[0.0.69]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.68...v0.0.69
[0.0.68]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.67...v0.0.68
[0.0.67]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.66...v0.0.67
[0.0.66]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.65...v0.0.66
[0.0.65]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.64...v0.0.65
[0.0.64]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.63...v0.0.64
[0.0.63]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.62...v0.0.63
[0.0.62]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.61...v0.0.62
[0.0.61]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.60...v0.0.61
[0.0.60]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.59...v0.0.60
[0.0.59]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.58...v0.0.59
[0.0.58]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.57...v0.0.58
[0.0.57]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.56...v0.0.57
[0.0.56]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.55...v0.0.56
[0.0.55]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.54...v0.0.55
[0.0.54]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.53...v0.0.54
[0.0.53]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.52...v0.0.53
[0.0.52]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.51...v0.0.52
[0.0.51]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.50...v0.0.51
[0.0.50]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.49...v0.0.50
[0.0.49]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.48...v0.0.49
[0.0.48]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.47...v0.0.48
[0.0.47]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.46...v0.0.47
[0.0.46]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.45...v0.0.46
[0.0.45]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.44...v0.0.45
[0.0.44]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.43...v0.0.44
[0.0.43]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.42...v0.0.43
[0.0.42]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.41...v0.0.42
[0.0.41]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.40...v0.0.41
[0.0.40]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.39...v0.0.40
[0.0.39]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.38...v0.0.39
[0.0.38]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.37...v0.0.38
[0.0.37]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.36...v0.0.37
[0.0.36]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.35...v0.0.36
[0.0.35]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.34...v0.0.35
[0.0.34]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.33...v0.0.34
[0.0.33]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.32...v0.0.33
[0.0.32]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.31...v0.0.32
[0.0.31]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.30...v0.0.31
[0.0.30]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.29...v0.0.30
[0.0.29]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.28...v0.0.29
[0.0.28]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.27...v0.0.28
[0.0.27]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.26...v0.0.27
[0.0.26]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.25...v0.0.26
[0.0.25]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.24...v0.0.25
[0.0.24]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.23...v0.0.24
[0.0.23]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.22...v0.0.23
[0.0.22]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.21...v0.0.22
[0.0.21]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.20...v0.0.21
[0.0.20]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.19...v0.0.20
[0.0.19]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.18...v0.0.19
[0.0.18]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.17...v0.0.18
[0.0.17]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.16...v0.0.17
[0.0.16]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.15...v0.0.16
[0.0.15]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.14...v0.0.15
[0.0.14]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.13...v0.0.14
[0.0.13]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.12...v0.0.13
[0.0.12]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.11...v0.0.12
[0.0.11]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.10...v0.0.11
[0.0.10]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.9...v0.0.10
[0.0.9]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.8...v0.0.9
[0.0.8]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.7...v0.0.8
[0.0.7]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.6...v0.0.7
[0.0.6]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.5...v0.0.6
[0.0.5]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.4...v0.0.5
[0.0.4]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.3...v0.0.4
[0.0.3]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.2...v0.0.3
[0.0.2]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/compare/v0.0.1...v0.0.2
[0.0.1]: https://github.com/gt-tech-ai/knowledge-engine-toolkit/releases/tag/v0.0.1
