package unit_test

import (
	"context"
	"encoding/json"
	"reflect"
	"strings"
	"testing"
	"time"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"go.uber.org/mock/gomock"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/gen"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/schemagen"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/services/procedure"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/services/toolrun"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/mocks"
)

// schemaInner is a nested section of schemaOuter.
type schemaInner struct {
	// Port is required.
	Port int `yaml:"port" jsonschema:"required"`
}

// schemaOuter is the struct the schema tests reflect.
type schemaOuter struct {
	// Inner is a nested section.
	Inner schemaInner `yaml:"inner"`

	// Wait is a duration.
	Wait time.Duration `yaml:"wait"`
}

// schemaNode is a recursive section: a node holding nodes.
type schemaNode struct {
	// Name is the node's name.
	Name string `yaml:"name"`

	// Children are the nested nodes.
	Children []schemaNode `yaml:"children"`
}

// schemaOf reflects schemaOuter under opts and decodes the JSON into a map.
func schemaOf(t *testing.T, opts schemagen.Options) map[string]any {
	t.Helper()
	raw, err := schemagen.For[schemaOuter](opts)
	require.NoError(t, err)
	assert.True(
		t,
		strings.HasSuffix(string(raw), textBraceCloseNewline),
		"newline-terminated",
	)
	var out map[string]any
	require.NoError(t, json.Unmarshal(raw, &out))
	return out
}

// TestFoundationSchemagen_For tests JSON Schema reflection.
//
// Why this test is important:
//   - A committed schema validates hand-written YAML: a misspelled key must be
//     rejected, a duration must accept its string form, and the field docs the
//     reader sees must come from the Go source.
//
// What it tests:
//   - For reflects the yaml keys with additionalProperties: false, only
//     jsonschema:"required" fields required, a duration as string|integer and the
//     descriptions from Comments; Root wraps the schema in a one-key document
//     requiring that key; AllowExtraProps lifts additionalProperties: false at every
//     depth, $defs included; a recursive type reflects by reference — the type once
//     under $defs, a $ref where it recurs — while a tree of plain structs stays
//     inline.
func TestFoundationSchemagen_For(t *testing.T) {
	t.Parallel()
	pkg := reflect.TypeFor[schemaOuter]().PkgPath()
	s := schemaOf(t, schemagen.Options{Comments: map[string]string{
		pkg + ".schemaOuter.Wait": "Wait is a duration.",
	}})
	assert.Equal(t, false, s["additionalProperties"])
	props := s["properties"].(map[string]any)
	wait := props[textWait].(map[string]any)
	assert.Equal(t, "Wait is a duration.", wait[textDescription])
	assert.Equal(t, []any{
		map[string]any{textType: textString}, map[string]any{textType: "integer"},
	}, wait["oneOf"])
	inner := props["inner"].(map[string]any)
	assert.Equal(t, []any{"port"}, inner["required"])
	assert.Nil(t, s["required"])

	wrapped := schemaOf(t, schemagen.Options{Root: "outer"})
	assert.Equal(t, []any{"outer"}, wrapped["required"])
	assert.Contains(t, wrapped["properties"], "outer")

	loose := schemagen.Reflect(schemaOuter{}, schemagen.Options{})
	schemagen.AllowExtraProps(loose)
	raw, err := schemagen.Marshal(loose)
	require.NoError(t, err)
	assert.NotContains(t, string(raw), `"additionalProperties": false`)
	assert.Nil(t, s["$defs"], "a tree of plain structs stays inline")

	raw, err = schemagen.For[[]schemaNode](schemagen.Options{Root: "nodes"})
	require.NoError(t, err)
	var tree map[string]any
	require.NoError(t, json.Unmarshal(raw, &tree))
	nodes := tree["properties"].(map[string]any)["nodes"].(map[string]any)
	// A definition is named by package path and type, "/" and the like mapped to "_".
	const nodeDef = "github.com_gt-tech-ai_knowledge-engine-toolkit_go_tests_unit_test.schemaNode"
	assert.Equal(t, map[string]any{textRef: "#/$defs/" + nodeDef}, nodes["items"])
	node := tree["$defs"].(map[string]any)[nodeDef].(map[string]any)
	children := node["properties"].(map[string]any)["children"].(map[string]any)
	assert.Equal(t, map[string]any{textRef: "#/$defs/" + nodeDef}, children["items"])
	assert.Equal(t, false, node["additionalProperties"])

	looseTree := schemagen.Reflect([]schemaNode{}, schemagen.Options{})
	schemagen.AllowExtraProps(looseTree)
	raw, err = schemagen.Marshal(looseTree)
	require.NoError(t, err)
	assert.NotContains(t, string(raw), `"additionalProperties": false`)
}

// schemaSources is a Go config schema tree: two packages each declaring a Config with
// a Default constructor, a Kind with a String method, and a test file to ignore.
func schemaSources() map[string]string {
	return map[string]string{
		"schema/a/config.go": `package a

// Config configures a.
type Config struct {
	// Timeout bounds a call | in seconds.
	Timeout int ` + "`mapstructure:\"timeout\"`" + `

	Name string ` + "`mapstructure:\"name\"`" + `

	// Skip has no key.
	Skip string

	// Tags are composite.
	Tags map[string]string ` + "`mapstructure:\"tags,omitempty\"`" + `
}

// DefaultConfig returns the defaults.
func DefaultConfig() *Config {
	return &Config{Timeout: 5, Tags: map[string]string{
		"a": "b",
	}}
}
`,
		"schema/b/config.go": `package b

// Config configures b.
type Config struct {
	// Timeout bounds b.
	Timeout int ` + "`mapstructure:\"timeout\"`" + `
}

// DefaultConfig returns the defaults.
func DefaultConfig() Config { return Config{Timeout: 9} }
`,
		"schema/b/config_test.go": "package b\n\ntype T struct {\n\tX int `mapstructure:\"x\"`\n}\n",
		"store/kind.go": `package store

// Kind names a store backend.
type Kind int

// String names the kind.
func (k Kind) String() string {
	switch k {
	case 0:
		return "memory"
	case 1:
		return "postgres"
	default:
		return "unknown"
	}
}
`,
	}
}

// TestFoundationSchemagen_ParseAndKinds tests the Go sources the docs come from.
//
// Why this test is important:
//   - The reference lists every config field with its key, default and doc, and every
//     Kind a factory accepts; a default leaking between packages that both declare a
//     Config, or a sentinel default arm listed as a valid kind, documents a value the
//     code does not use.
//
// What it tests:
//   - ParseGoSchema returns one section per mapstructure-tagged struct, sorted by
//     package-qualified title, with each field's type, key (options stripped), doc
//     and its own package's Default constructor value; untagged fields and test files
//     are skipped; a missing dir is no sections. ExtractGoKinds returns the String
//     method's case values without the default arm and skips an absent package.
//   - Comments keys type and field docs by the package's import path.
func TestFoundationSchemagen_ParseAndKinds(t *testing.T) {
	t.Parallel()
	cb := memoryCodebase(t, schemaSources())
	secs, err := schemagen.ParseGoSchema(t.Context(), cb, textSchema)
	require.NoError(t, err)
	require.Len(t, secs, 2)
	assert.Equal(
		t,
		[]string{"a.Config", "b.Config"},
		[]string{secs[0].Title(), secs[1].Title()},
	)
	assert.Equal(t, []schemagen.Field{
		{
			Name: textTimeoutTitle, Type: textInt, Key: textTimeout, Default: "5",
			Description: "Timeout bounds a call | in seconds.",
		},
		{Name: textNameTitle, Type: textString, Key: textName},
		{
			Name:        "Tags",
			Type:        "map[string]string",
			Key:         textTags,
			Default:     "map[string]string{\n\t\"a\": \"b\",\n}",
			Description: "Tags are composite.",
		},
	}, secs[0].Fields)
	assert.Equal(t, "9", secs[1].Fields[0].Default)

	none, err := schemagen.ParseGoSchema(t.Context(), cb, textAbsent)
	require.NoError(t, err)
	assert.Empty(t, none)

	kinds, err := schemagen.ExtractGoKinds(t.Context(), cb, []schemagen.GoKindRef{
		{Label: "Store", Key: "store.kind", PackageDir: textStore},
		{Label: "Absent", Key: "x.kind", PackageDir: textAbsent},
	})
	require.NoError(t, err)
	assert.Equal(t, []schemagen.KindEntry{{
		Label: "Store", Key: "store.kind", Source: textGoLower,
		Values: []string{"memory", "postgres"},
	}}, kinds)

	docs, err := schemagen.Comments(t.Context(), cb, textSchema, "example.com/cfg")
	require.NoError(t, err)
	assert.Equal(t, "Config configures b.", docs["example.com/cfg/b.Config"])
	assert.Equal(t, "Timeout bounds a call | in seconds.",
		docs["example.com/cfg/a.Config.Timeout"])

	_, err = schemagen.ParseGoSchema(t.Context(),
		memoryCodebase(t, map[string]string{"schema/x.go": "package"}), textSchema)
	assert.Equal(t, apperr.CodeInvalidInput, apperr.Code(err))
}

// pythonRunner is a CommandRunner mock whose `uv run python -c` calls answer from
// out by the class or enum name in the script; a name without an answer fails.
func pythonRunner(t *testing.T, out map[string]string) *mocks.MockCommandRunner {
	t.Helper()
	r := mocks.NewMockCommandRunner(gomock.NewController(t))
	r.EXPECT().RunBuffered(gomock.Any(), gomock.Any(), textUv, textRun, textPython, "-c",
		gomock.Any()).DoAndReturn(
		func(_ context.Context, _, _ string, args ...string) interfaces.CmdResult {
			for name, body := range out {
				if strings.Contains(args[len(args)-1], "import "+name) {
					return interfaces.CmdResult{Stdout: []byte(body)}
				}
			}
			return interfaces.CmdResult{
				ExitCode: 1, Err: apperr.New(apperr.CodeInternal, "ImportError"),
			}
		}).AnyTimes()
	return r
}

// TestFoundationSchemagen_ConfigDocs tests the config reference generator and audit.
//
// Why this test is important:
//   - The committed reference is drift-checked, so its rendering is the contract; a
//     composite default spanning lines or a `|` in a doc would break the table; the
//     audit is the gate that keeps every field documented in both languages.
//
// What it tests:
//   - The generator renders the preamble, the Selectable Kinds table and one table per
//     section (Go then Python) with defaults on one row and pipes escaped, and the
//     output is in sync with itself under gen.Check; a Python service whose directory
//     is absent is left out of the render.
//   - AuditContract flags a Go field with no doc comment and a Python field with no
//     description, and fails when a present service cannot be introspected.
//   - Render fails, naming it, when a present settings class or Kind cannot be
//     introspected: a run that fails on a loaded machine dropped its rows, so the
//     drift check reported the committed reference stale and gen wrote one short.
func TestFoundationSchemagen_ConfigDocs(t *testing.T) {
	t.Parallel()
	files := schemaSources()
	files["svc/app/settings.py"] = "class Settings: ...\n"
	files["broken/app/settings.py"] = "class Broken: ...\n"
	runner := pythonRunner(t, map[string]string{
		"Settings": `{"properties": {"port": {"type": "integer", "default": 80,` +
			` "description": "Port served."}, "mode": {}}}`,
		"Mode": `["fast", "safe"]`,
	})
	cfg := schemagen.DocsConfig{
		Path:      "docs/config.md",
		Preamble:  "# Config\n\n",
		SchemaDir: textSchema,
		Python: []schemagen.PythonSettingsRef{
			{Dir: textSvc, Module: "app.settings", Class: "Settings"},
			{Dir: textGone, Module: textX, Class: "Gone"},
		},
		GoKinds: []schemagen.GoKindRef{
			{Label: "Store", Key: "store.kind", PackageDir: textStore},
		},
		PythonKinds: []schemagen.PythonKindRef{
			{
				Label:  "Mode",
				Key:    "mode.kind",
				Dir:    textSvc,
				Module: "app.kinds",
				Enum:   "Mode",
			},
		},
	}
	deps := schemagen.DocsDeps{Runner: runner, Root: textRepo}
	g := schemagen.NewConfigDocs(cfg, deps)
	out, err := g.Render(t.Context(), memoryCodebase(t, files))
	require.NoError(t, err)
	doc := string(out["docs/config.md"])
	assert.True(t, strings.HasPrefix(doc, "# Config\n\n## Selectable Kinds\n"), doc)
	assert.Contains(t, doc, "| Mode | `mode.kind` | `fast`, `safe` | python |\n")
	assert.Contains(t, doc, "| Store | `store.kind` | `memory`, `postgres` | go |\n")
	assert.Contains(t, doc, "## a.Config (go)\n")
	assert.Contains(t, doc, "| `Timeout` | `int` | `timeout` | `5` | "+
		"Timeout bounds a call \\| in seconds. |\n")
	assert.Contains(t, doc, "| `Tags` | `map[string]string` | `tags` | "+
		"`map[string]string{\"a\": \"b\"}` | Tags are composite. |\n")
	assert.Contains(t, doc, "## Settings (python)\n")
	assert.Contains(t, doc, "| `mode` | `object` | `mode` |  |  |\n")
	assert.Less(t, strings.Index(doc, "## b.Config"), strings.Index(doc, "## Settings"))

	files["docs/config.md"] = doc
	d, err := gen.Check(t.Context(), memoryCodebase(t, files), g)
	require.NoError(t, err)
	assert.True(t, d.InSync, d.Diff)

	violations, err := schemagen.AuditContract(
		t.Context(),
		memoryCodebase(t, files),
		cfg,
		deps,
	)
	require.NoError(t, err)
	assert.Equal(t, []string{
		"Config.Name: missing doc comment",
		"Settings.mode: missing Field(description=…)",
	}, violations)

	cfg.Python = append(
		cfg.Python,
		schemagen.PythonSettingsRef{
			Dir:    textBroken,
			Module: "app.settings",
			Class:  "Broken",
		},
	)
	_, err = schemagen.AuditContract(t.Context(), memoryCodebase(t, files), cfg, deps)
	require.Error(t, err)
	assert.Contains(t, err.Error(), "Broken")
	_, err = schemagen.NewConfigDocs(cfg, deps).Render(t.Context(), memoryCodebase(t, files))
	require.Error(t, err)
	assert.Contains(t, err.Error(), "Broken")

	cfg.Python = cfg.Python[:len(cfg.Python)-1]
	cfg.PythonKinds = append(cfg.PythonKinds, schemagen.PythonKindRef{
		Label: "Tier", Key: "tier.kind", Dir: textSvc, Module: "app.kinds", Enum: "Tier",
	})
	_, err = schemagen.NewConfigDocs(cfg, deps).Render(t.Context(), memoryCodebase(t, files))
	require.Error(t, err)
	assert.Contains(t, err.Error(), "Tier")
}

// TestFoundationSchemagen_ConfigDocsGoDirs tests the Go config directories documented
// beside the schema directory.
//
// Why this test is important:
//   - A service keeps its own config structs beside its code, not under the shared
//     schema directory; a reference that read only that directory would leave those
//     keys undocumented and the audit blind to their missing doc comments.
//
// What it tests:
//   - A struct under a GoDirs entry renders as its own section beside the schema
//     directory's, sorted among them by title.
//   - Inputs lists the GoDirs entry, so a change there re-runs the generator.
//   - AuditContract flags its undocumented field.
func TestFoundationSchemagen_ConfigDocsGoDirs(t *testing.T) {
	t.Parallel()
	files := schemaSources()
	files["svc/config/retention.go"] = `package config

// RetentionConfig configures the sweep.
type RetentionConfig struct {
	// Grace is how old a row must be before it may go.
	Grace int ` + "`mapstructure:\"grace\"`" + `

	Interval int ` + "`mapstructure:\"interval\"`" + `
}
`
	cfg := schemagen.DocsConfig{
		Path: "docs/config.md", Preamble: "# Config\n\n", SchemaDir: textSchema,
		GoDirs: []string{"svc/config"}, PythonPrelude: "", Python: nil,
		GoKinds: nil, PythonKinds: nil,
	}
	deps := schemagen.DocsDeps{Runner: nil, Root: textRepo}
	g := schemagen.NewConfigDocs(cfg, deps)

	assert.Contains(t, g.Inputs().Roots, "svc/config")

	out, err := g.Render(t.Context(), memoryCodebase(t, files))
	require.NoError(t, err)
	doc := string(out["docs/config.md"])
	assert.Contains(t, doc, "## config.RetentionConfig (go)\n")
	assert.Contains(t, doc, "| `Grace` | `int` | `grace` |  | "+
		"Grace is how old a row must be before it may go. |\n")
	assert.Less(t, strings.Index(doc, "## b.Config"),
		strings.Index(doc, "## config.RetentionConfig"))

	violations, err := schemagen.AuditContract(
		t.Context(), memoryCodebase(t, files), cfg, deps)
	require.NoError(t, err)
	assert.Contains(t, violations, "RetentionConfig.Interval: missing doc comment")
}

// TestFoundationSchemagen_RejectsPythonNames tests the names spliced into Python.
//
// Why this test is important:
//   - A settings class or Kind is introspected by running `python -c` with its module and
//     name spliced into the script; a name that is not an identifier would run whatever
//     it spells, so a typo or a hostile config must fail before anything runs.
//
// What it tests:
//   - Render and AuditContract fail with INVALID_INPUT naming the value when a module,
//     class or enum is not a (dotted) identifier, and never run Python;
//     ExtractPythonKinds leaves such a Kind out.
func TestFoundationSchemagen_RejectsPythonNames(t *testing.T) {
	t.Parallel()
	runner := mocks.NewMockCommandRunner(gomock.NewController(t))
	files := map[string]string{"svc/app/settings.py": "class Settings: ...\n"}
	deps := schemagen.DocsDeps{Runner: runner, Root: textRepo}
	for _, cfg := range []schemagen.DocsConfig{
		{Python: []schemagen.PythonSettingsRef{
			{Dir: textSvc, Module: "app; import os", Class: "Settings"},
		}},
		{Python: []schemagen.PythonSettingsRef{
			{Dir: textSvc, Module: "app.settings", Class: "Settings()"},
		}},
		{PythonKinds: []schemagen.PythonKindRef{
			{Dir: textSvc, Module: "app.kinds", Enum: "Mode]; print(1); ["},
		}},
	} {
		_, err := schemagen.NewConfigDocs(cfg, deps).Render(t.Context(),
			memoryCodebase(t, files))
		assert.Equal(t, apperr.CodeInvalidInput, apperr.Code(err), err)
		_, err = schemagen.AuditContract(t.Context(), memoryCodebase(t, files), cfg, deps)
		assert.Equal(t, apperr.CodeInvalidInput, apperr.Code(err), err)
		assert.Empty(t, schemagen.ExtractPythonKinds(t.Context(), runner,
			memoryCodebase(t, files), textRepo, cfg.PythonKinds))
	}
}

// schemaBox is a generic holder, so a reflected name carries its type argument's
// import path.
type schemaBox[T any] struct {
	// Value is the held value.
	Value T `yaml:"value"`
}

// schemaTree is a recursive struct holding a generic type over another package's type:
// the shape that reflects by reference.
type schemaTree struct {
	// Kids are the nested trees.
	Kids []schemaTree `yaml:"kids"`

	// Box holds a type from another package.
	Box schemaBox[interfaces.CmdResult] `yaml:"box"`

	// Procedure and ToolRun are two types of one name, Config, from two packages.
	Procedure procedure.Config `yaml:"procedure"`

	// ToolRun is the other Config.
	ToolRun toolrun.Config `yaml:"toolrun"`
}

// TestSchemagen_RecursiveGenericRefsResolve tests the definition names of a schema
// reflected by reference.
//
// Why this test is important:
//   - A recursive type graph reflects under $defs, and a generic type's name carries its
//     type argument's import path; a "/" in a definition name is a JSON-pointer separator,
//     so every $ref to it points nowhere and validators reject the whole schema.
//   - Two types of one name from two packages must not share a definition, or one
//     field validates against the other's schema.
//
// What it tests:
//   - Every $ref in the reflected schema of a recursive struct holding a generic type
//     names a key of $defs, and no $defs key contains "/".
//   - The two Config fields reference two different definitions.
func TestSchemagen_RecursiveGenericRefsResolve(t *testing.T) {
	t.Parallel()

	raw, err := schemagen.Marshal(schemagen.Reflect(schemaTree{}, schemagen.Options{}))
	require.NoError(t, err)
	var doc map[string]any
	require.NoError(t, json.Unmarshal(raw, &doc))
	defs, ok := doc["$defs"].(map[string]any)
	require.True(t, ok, "a recursive type reflects under $defs")
	for name := range defs {
		assert.NotContains(t, name, textSlash, "definition %q", name)
	}
	var refs []string
	var walk func(v any)
	walk = func(v any) {
		switch x := v.(type) {
		case map[string]any:
			if r, ok := x[textRef].(string); ok {
				refs = append(refs, r)
			}
			for _, c := range x {
				walk(c)
			}
		case []any:
			for _, c := range x {
				walk(c)
			}
		}
	}
	walk(doc)
	require.NotEmpty(t, refs)
	for _, r := range refs {
		_, ok := defs[strings.TrimPrefix(r, "#/$defs/")]
		assert.True(t, ok, "$ref %q resolves", r)
	}
	var tree map[string]any
	for name, d := range defs {
		if strings.HasSuffix(name, "schemaTree") {
			tree, _ = d.(map[string]any)
		}
	}
	require.NotNil(t, tree, "the root type is a definition")
	props, _ := tree["properties"].(map[string]any)
	ref := func(field string) string {
		f, _ := props[field].(map[string]any)
		r, _ := f[textRef].(string)
		return r
	}
	assert.NotEqual(
		t,
		ref("procedure"),
		ref("toolrun"),
		"same-named types share a definition",
	)
}
