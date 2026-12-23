package types

import "time"

// Capture values: how a procedure step's output becomes a variable.
const (
	// CaptureText is the trimmed standard output.
	CaptureText = "text"

	// CaptureLines is the standard output's non-empty trimmed lines.
	CaptureLines = "lines"

	// CaptureJSON is the standard output decoded as JSON.
	CaptureJSON = "json"

	// CaptureExit is the exit status: 0, the status the command exited with, or 1 when
	// it failed without one. A non-zero status does not fail the step (it is reported as
	// a warning naming the status). A streamed step may capture this way: its output
	// reaches the operator and its status the variable.
	CaptureExit = "exit"
)

// Procedure is an ordered list of steps run as data: tool invocations over variables,
// with captured output, CEL conditions and loops, confirmations, sub-procedures and
// registered Go steps.
type Procedure struct {
	// Name identifies the procedure; operations and Call steps name it.
	Name string `yaml:"name" json:"name"`

	// Title labels the procedure in output; empty uses Name.
	Title string `yaml:"title" json:"title,omitempty"`

	// Group is the phase its steps report under; empty uses Name.
	Group string `yaml:"group" json:"group,omitempty"`

	// Inputs are the variables a caller supplies. Every procedure also sees `os` and
	// `arch`, the platform it runs on (runtime.GOOS / GOARCH), unless an input names
	// them.
	Inputs []string `yaml:"inputs" json:"inputs,omitempty"`

	// Vars are derived variables, each a CEL expression over the inputs and the vars
	// before it, evaluated in order before the first step.
	Vars []ProcVar `yaml:"vars" json:"vars,omitempty"`

	// Steps run in order; a failed step stops the procedure unless it is advisory (its
	// failure is a warning) or continue_on_error (its failure stays a failure, and the
	// steps after it still run).
	Steps []ProcStep `yaml:"steps" json:"steps"`

	// Finally are steps that run after Steps whatever their outcome — after a failure,
	// an error or a cancellation too — on a context detached from the run's
	// cancellation and bounded by FinallyTimeout: the teardown of what the steps set up
	// (a scratch database, a kubeconfig, containers an interrupted start left running).
	// They see the run's variables plus `failed` (a step failed or errored) and
	// `canceled` (the run was cancelled); their results follow the steps' in the run's,
	// and a failing one never stops the others.
	Finally []ProcStep `yaml:"finally" json:"finally,omitempty"`

	// FinallyTimeout bounds the Finally steps as a whole; zero is the engine's default.
	FinallyTimeout time.Duration `yaml:"finally_timeout" json:"finally_timeout,omitempty"`
}

// ProcVar is one derived procedure variable.
type ProcVar struct {
	// Name is the variable.
	Name string `yaml:"name" json:"name"`

	// Expr is the CEL expression that computes it.
	Expr string `yaml:"expr" json:"expr"`
}

// ProcProbe is a readiness check a probe step retries until it passes or its Timeout
// ends. Exactly one of HTTP, TCP and Exec is non-empty once expanded, so an Each item
// can choose the kind: a row probing a list of mixed checks leaves the others empty.
// Every text field expands like a step's Name, and Exec like its Args.
type ProcProbe struct {
	// HTTP is a URL to GET; it passes on Status (any 2xx when Status is empty or 0)
	// with Contains in the first 4 KiB of the body.
	HTTP string `yaml:"http" json:"http,omitempty"`

	// TCP is a host:port that passes once a connection opens.
	TCP string `yaml:"tcp" json:"tcp,omitempty"`

	// Status is the HTTP status the probe expects, as decimal text; empty or 0 accepts
	// any 2xx.
	Status string `yaml:"status" json:"status,omitempty"`

	// Contains is text an HTTP body or an Exec probe's stdout must contain; empty
	// checks nothing.
	Contains string `yaml:"contains" json:"contains,omitempty"`

	// Hint is appended to a failure, saying what to check.
	Hint string `yaml:"hint" json:"hint,omitempty"`

	// Timeout is the probe's deadline as a Go duration ("120s"); empty makes one
	// attempt.
	Timeout string `yaml:"timeout" json:"timeout,omitempty"`

	// Delay is the first retry's wait as a Go duration, doubling each attempt up to
	// MaxDelay; empty is 500ms.
	Delay string `yaml:"delay" json:"delay,omitempty"`

	// MaxDelay caps the retry wait as a Go duration; empty is 5s.
	MaxDelay string `yaml:"max_delay" json:"max_delay,omitempty"`

	// Exec is a command line that passes on exit 0 with Contains in its stdout.
	Exec []string `yaml:"exec" json:"exec,omitempty"`
}

// The ProcFile operations.
const (
	// FileEnsure creates Path as an empty file when it is missing, replacing an empty
	// directory left in its place (a non-empty one is CodeConflict); an existing file is
	// left as is.
	FileEnsure = "ensure"

	// FileCopy copies From to Path when Path is missing; an existing Path is left as is,
	// and a missing From fails.
	FileCopy = "copy"

	// FileMkdir creates the directory Path and its parents.
	FileMkdir = "mkdir"

	// FileRemove removes Path and anything under it; a missing Path passes.
	FileRemove = "remove"
)

// ProcFile is a filesystem operation a file step applies under the procedure's root.
// Path and From expand like a step's Name and must stay inside the root once expanded.
type ProcFile struct {
	// Op is FileEnsure, FileCopy, FileMkdir or FileRemove.
	Op string `yaml:"op" json:"op"`

	// Path is the file or directory the operation applies to, relative to the root.
	Path string `yaml:"path" json:"path"`

	// From is the file FileCopy copies, relative to the root; only FileCopy reads it.
	From string `yaml:"from" json:"from,omitempty"`

	// Mode is the octal permission of a created file or directory ("0600"); empty is
	// 0644 for a file and 0755 for a directory.
	Mode string `yaml:"mode" json:"mode,omitempty"`
}

// ProcStep is one procedure step. Exactly one of Tool, Exec, Step, Call, Parallel,
// Fail, Probe and File says what it runs. Text fields expand `{name}` from the
// variables — a `{name.key}` path reads into a map-valued variable, such as an Each
// item that is an object; an argument that is exactly `{name...}` (or
// `{name.key...}`) splats a list, and one that is exactly `${expr}` is a CEL
// expression (a list splats).
type ProcStep struct {
	// Capture stores the step's output in a variable.
	Capture *Capture `yaml:"capture" json:"capture,omitempty"`

	// Probe is a readiness check retried until it passes or its timeout ends; it is
	// read-only, so a dry run runs it.
	Probe *ProcProbe `yaml:"probe" json:"probe,omitempty"`

	// File is a filesystem operation under the root; it changes state, so a dry run
	// reports it as skipped.
	File *ProcFile `yaml:"file" json:"file,omitempty"`

	// Name labels the step's result.
	Name string `yaml:"name" json:"name"`

	// When is a CEL condition; false skips the step.
	When string `yaml:"when" json:"when,omitempty"`

	// Each is a CEL list; the step runs once per item, bound to As.
	Each string `yaml:"each" json:"each,omitempty"`

	// As names the Each item variable; empty means "item".
	As string `yaml:"as" json:"as,omitempty"`

	// Confirm asks this question first; a no cancels the procedure.
	Confirm string `yaml:"confirm" json:"confirm,omitempty"`

	// Step names a registered Go step.
	Step string `yaml:"step" json:"step,omitempty"`

	// Sets names the variables a Go step sets, so later expressions may read them.
	Sets []string `yaml:"sets" json:"sets,omitempty"`

	// Call names a procedure to run with the current variables.
	Call string `yaml:"call" json:"call,omitempty"`

	// Fail makes the step an assertion: it runs nothing and fails with this message
	// (expanded like Name), so a condition the inputs violate is a failed row under
	// When — a refused flag combination, a name with a space.
	Fail string `yaml:"fail" json:"fail,omitempty"`

	// Tool names the toolchain tool to invoke with Args.
	Tool string `yaml:"tool" json:"tool,omitempty"`

	// Exec is a command line the caller supplies, run as is: expanded like Args (so
	// `{command...}` splats an input list), its first element the executable and the rest
	// its arguments, with no toolchain lookup. Cwd, Env, Missing, Stream, Capture and
	// Mutating apply as for Tool; an empty expansion is CodeInvalidInput.
	Exec []string `yaml:"exec" json:"exec,omitempty"`

	// Cwd is the working directory, relative to the root; empty is the root.
	Cwd string `yaml:"cwd" json:"cwd,omitempty"`

	// Missing is "skip" to skip the step when its tool is not installed; empty (or any
	// other value) fails. It is expanded like Name, so a `{name}` placeholder lets an
	// earlier step choose the policy (a strict run fails, a local one skips).
	Missing string `yaml:"missing" json:"missing,omitempty"`

	// Args are the tool's arguments.
	Args []string `yaml:"args" json:"args,omitempty"`

	// Env are NAME=value entries added to the tool's environment, expanded like Args: a
	// `{name}` placeholder, a `{name...}` splat of a list, a `${expr}` list.
	Env []string `yaml:"env" json:"env,omitempty"`

	// Parallel are steps run concurrently.
	Parallel []ProcStep `yaml:"parallel" json:"parallel,omitempty"`

	// Advisory reports a failure as a warning, without stopping the procedure: a
	// best-effort step (a cleanup, a `pkill` that may match nothing).
	Advisory bool `yaml:"advisory" json:"advisory,omitempty"`

	// ContinueOnError keeps the procedure going after the step fails: its failed rows
	// stay failures, so the run still fails, but the steps after it run (an Each step's
	// remaining items too), and a step error becomes the step's failed row. It lets a
	// run report every one of several independent checks (test lanes run one after
	// another). It excludes Advisory, which turns a failure into a warning; a
	// cancelled run still stops.
	ContinueOnError bool `yaml:"continue_on_error" json:"continue_on_error,omitempty"`

	// Mutating marks a step that changes state; a dry run reports it instead.
	Mutating bool `yaml:"mutating" json:"mutating,omitempty"`

	// Stream sends the tool's output to the operator as it runs (a long job's progress)
	// instead of buffering it for the result; a streamed step captures only its exit
	// status (CaptureExit).
	Stream bool `yaml:"stream" json:"stream,omitempty"`

	// Concurrent runs an Each step's items concurrently (NumCPU-capped) instead of in
	// order, like Parallel: every item runs even when one fails, the results keep the
	// items' order, and the items' variables do not propagate.
	Concurrent bool `yaml:"concurrent" json:"concurrent,omitempty"`
}
