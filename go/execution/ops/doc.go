// Package ops is an operations registry: one set of typed operations that several
// front-ends run the same way, such as a CLI, an MCP server (transport/mcp) and a
// scheduled job (transport/cron).
//
// An operation is a descriptor (name, summary, safety class, lifecycle, timeout),
// usually loaded as data, paired with a Builder that binds it to the front-end's
// environment; Func adapts a plain function over a typed input, whose JSON Schema is
// reflected from the input's json tags. NewFromConfig builds a Registry from the
// builders, the descriptors and one ExposurePolicy: it admits only the operations the
// policy allows (safety-class ceiling, lifecycles, allow and deny lists) and wraps each
// run in recovery → timeout → logging → code mapping. A run's timeout is the
// descriptor's, or the first timeout_when override whose boolean input the run sets
// true (a map input only), so one operation can carry a short bound and a session-long
// one; the registry keeps one chain per bound. The registry is a single-slot
// bulkhead: one operation runs at a time, and Reserve claims the slot before a run
// starts.
//
// A map input's flag values are coerced to their flag's type (MapInput, FillInput):
// JSON decodes every number as a float64, so a number an int or duration flag cannot
// hold exactly (a fraction, a non-finite value, or one outside the int range) is
// CodeInvalidInput naming the flag, refused at Decode before a run starts and again at
// Run, never truncated. WholeInt is the one check, and the CLI reads an int flag's
// default through it too.
package ops
