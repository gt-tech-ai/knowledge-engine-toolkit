package unit_test

import (
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/schemagen"
)

const (
	// squashDocPath is the reference path the squash tests render.
	squashDocPath = "docs/config.md"

	// squashRelayDir is the documented directory declaring relay.Section.
	squashRelayDir = "schema/relay"

	// squashRelaySource declares relay.Section with two documented fields and its own
	// constructor default.
	squashRelaySource = "package relay\n\n" +
		"// Section is one relay's settings.\n" +
		"type Section struct {\n" +
		"\t// Batch sizes a batch.\n" +
		"\tBatch int `mapstructure:\"batch\"`\n\n" +
		"\t// Interval is the poll interval in seconds.\n" +
		"\tInterval int `mapstructure:\"interval\"`\n" +
		"}\n"
)

// squashDocsConfig documents schemaDir and goDirs into squashDocPath.
func squashDocsConfig(schemaDir string, goDirs ...string) schemagen.DocsConfig {
	return schemagen.DocsConfig{
		Path: squashDocPath, Preamble: "# Config\n\n", SchemaDir: schemaDir,
		GoDirs: goDirs, PythonPrelude: "", Python: nil, GoKinds: nil, PythonKinds: nil,
	}
}

// squashEdgeSource is a config package exercising every flattening edge.
const squashEdgeSource = "package cfg\n\n" +
	"import (\n" +
	"\t\"example.com/schema/relay\"\n" +
	"\totherrelay \"example.com/other/relay\"\n" +
	"\t\"example.com/vendor/vendorcfg\"\n" +
	")\n\n" +
	"// Root is the root config.\n" +
	"type Root struct {\n" +
	"\t// Name names the service.\n" +
	"\tName string `mapstructure:\"name\"`\n\n" +
	"\t// Budget is squashed under an empty key.\n" +
	"\tBudget budget `mapstructure:\",squash\"`\n\n" +
	"\tinner `mapstructure:\",squash\"`\n\n" +
	"\tPool *pool `mapstructure:\"pool,squash\"`\n\n" +
	"\tExtras extras `yaml:\",inline\"`\n\n" +
	"\tOuter outer `mapstructure:\",squash\"`\n\n" +
	"\t// External holds vendor settings.\n" +
	"\tExternal vendorcfg.Settings `mapstructure:\",squash\"`\n\n" +
	"\tOpaque vendorcfg.Other `mapstructure:\",squash\"`\n\n" +
	"\t// Keyed stays one key.\n" +
	"\tKeyed extras `mapstructure:\"keyed\" yaml:\",inline\"`\n\n" +
	"\t*relay.Section `mapstructure:\",squash\"`\n\n" +
	"\tForeign otherrelay.Section `mapstructure:\",squash\"`\n\n" +
	"\t// Quoted is quoted.\n" +
	"\tQuoted int \"mapstructure:\\\"quoted\\\"\"\n\n" +
	"\t// Pool is embedded under a key.\n" +
	"\t*pool `mapstructure:\"spare_pool\"`\n" +
	"}\n\n" +
	"type budget struct {\n" +
	"\t// Calls caps calls.\n" +
	"\tCalls int `mapstructure:\"calls\"`\n\n" +
	"\t// Tokens caps tokens.\n" +
	"\tTokens int `mapstructure:\"tokens\"`\n\n" +
	"\tSpare int `mapstructure:\"spare\"`\n" +
	"}\n\n" +
	"type inner struct {\n" +
	"\t// Depth is the depth.\n" +
	"\tDepth int `mapstructure:\"depth\"`\n" +
	"}\n\n" +
	"type pool struct {\n" +
	"\t// Size sizes the pool.\n" +
	"\tSize int `mapstructure:\"size\"`\n" +
	"}\n\n" +
	"type extras struct {\n" +
	"\t// Tag tags.\n" +
	"\tTag string `mapstructure:\"tag\"`\n" +
	"}\n\n" +
	"type outer struct {\n" +
	"\tInner innerMost `mapstructure:\",squash\"`\n" +
	"}\n\n" +
	"type innerMost struct {\n" +
	"\t// Level is the level.\n" +
	"\tLevel int `mapstructure:\"level\"`\n" +
	"}\n\n" +
	"type node struct {\n" +
	"\t// Weight weighs the node.\n" +
	"\tWeight int `mapstructure:\"weight\"`\n\n" +
	"\t// Next links the next node.\n" +
	"\tNext *node `mapstructure:\",squash\"`\n" +
	"}\n\n" +
	"// DefaultRoot is the root default.\n" +
	"func DefaultRoot() Root {\n" +
	"\treturn Root{Name: \"svc\", Budget: budget{Calls: 30}}\n" +
	"}\n\n" +
	"// DefaultPool is the pool default.\n" +
	"func DefaultPool() pool {\n" +
	"\treturn pool{Size: 10}\n" +
	"}\n\n" +
	"// DefaultBudget is the budget default.\n" +
	"func DefaultBudget() budget {\n" +
	"\treturn budget{Calls: 5, Tokens: 10}\n" +
	"}\n"

// TestFoundationSchemagen_FlattenEdges tests how the config reference flattens every
// shape of squashed or inlined field.
//
// Why this test is important:
//   - mapstructure decodes a squashed field's keys at its parent's level, whatever the
//     field's shape; a reference that misses one shape lists keys that do not exist or
//     omits keys that do
//   - a squashed type the reference cannot read must show honestly, and must not fail a
//     consumer's documentation audit over keys it cannot document
//
// What it tests:
//   - an unnamed, an embedded, a pointer, a yaml-inline, a nested and an embedded
//     cross-directory (*relay.Section) squash each render their type's rows under the
//     dotted Go name (Budget.Calls, inner.Depth, Pool.Size, Extras.Tag,
//     Outer.Inner.Level, Section.Batch)
//   - a field with a mapstructure name and a yaml inline option stays one keyed row
//   - a type outside the documented directories and a self-referencing squash render one
//     (inline) row with the field's own doc comment
//   - a flattened row's default comes from the parent's literal (30); a key that literal
//     omits stays empty (it runs as the zero value), and only a squashed field the parent
//     does not set by literal takes the inner constructor's value (Pool.Size 10)
//   - a selector to another module whose last path element matches a documented
//     directory (example.com/other/relay) does not resolve to it
//   - a tag written as an interpreted string literal is read, and an embedded field
//     with a mapstructure name is a normal row under that key
//   - AuditContract names a flattened field by its dotted path and never reports an
//     (inline) row, documented or not
func TestFoundationSchemagen_FlattenEdges(t *testing.T) {
	t.Parallel()

	files := map[string]string{
		"cfg/cfg.go":                   squashEdgeSource,
		squashRelayDir + "/relay.go":   squashRelaySource,
		"vendor/vendorcfg/settings.go": "package vendorcfg\n\ntype Settings struct{}\n",
	}
	cfg := squashDocsConfig("cfg", squashRelayDir)

	deps := schemagen.DocsDeps{Runner: nil, Root: textRepo}

	out, err := schemagen.NewConfigDocs(cfg, deps).
		Render(t.Context(), memoryCodebase(t, files))
	require.NoError(t, err)

	doc := string(out[squashDocPath])
	for _, row := range []string{
		"| `Name` | `string` | `name` | `\"svc\"` | Name names the service. |\n",
		"| `Budget.Calls` | `int` | `calls` | `30` | Calls caps calls. |\n",
		"| `Budget.Tokens` | `int` | `tokens` |  | Tokens caps tokens. |\n",
		"| `Budget.Spare` | `int` | `spare` |  |  |\n",
		"| `inner.Depth` | `int` | `depth` |  | Depth is the depth. |\n",
		"| `Pool.Size` | `int` | `size` | `10` | Size sizes the pool. |\n",
		"| `Extras.Tag` | `string` | `tag` |  | Tag tags. |\n",
		"| `Outer.Inner.Level` | `int` | `level` |  | Level is the level. |\n",
		"| `External` | `vendorcfg.Settings` | (inline) |  | " +
			"External holds vendor settings. |\n",
		"| `Opaque` | `vendorcfg.Other` | (inline) |  |  |\n",
		"| `Keyed` | `extras` | `keyed` |  | Keyed stays one key. |\n",
		"| `Section.Batch` | `int` | `batch` |  | Batch sizes a batch. |\n",
		"| `Next` | `*node` | (inline) |  | Next links the next node. |\n",
		"| `Foreign` | `otherrelay.Section` | (inline) |  |  |\n",
		"| `Quoted` | `int` | `quoted` |  | Quoted is quoted. |\n",
		"| `pool` | `*pool` | `spare_pool` |  | Pool is embedded under a key. |\n",
	} {
		assert.Contains(t, doc, row)
	}

	assert.Contains(t, doc, "## relay.Section (go)\n")
	assert.NotContains(t, doc, "| `Budget` |")
	assert.NotContains(t, doc, "| `Extras` |")

	violations, err := schemagen.AuditContract(
		t.Context(), memoryCodebase(t, files), cfg, deps,
	)
	require.NoError(t, err)
	assert.Contains(t, violations, "Root.Budget.Spare: missing doc comment")
	assert.NotContains(t, violations, "Root.Opaque: missing doc comment")
	assert.NotContains(t, violations, "Root.External: missing doc comment")
}

// TestFoundationSchemagen_ConfigDocsFlattensASquashedField tests the reference for a
// service config that squashes a section declared in another documented directory.
//
// Why this test is important:
//   - A reader looks a key up in the reference to write YAML; a squashed field's own
//     name is a key no file has, and its real keys were missing from the parent
//
// What it tests:
//   - config.Config lists tasks, batch, interval and per_call, named Relay.Batch,
//     Relay.Interval and Budget.PerCall, and no row keyed relay_section or budget
//   - relay.Section keeps its own section
func TestFoundationSchemagen_ConfigDocsFlattensASquashedField(t *testing.T) {
	t.Parallel()

	files := map[string]string{
		squashRelayDir + "/relay.go": squashRelaySource,
		"svc/config/config.go": "package config\n\n" +
			"import \"example.com/schema/relay\"\n\n" +
			"// Config is the service config.\n" +
			"type Config struct {\n" +
			"\t// Tasks lists the tasks.\n" +
			"\tTasks []string `mapstructure:\"tasks\"`\n\n" +
			"\t// Relay is the relay.\n" +
			"\tRelay relay.Section `mapstructure:\"relay_section,squash\"`\n\n" +
			"\t// Budget is the call budget.\n" +
			"\tBudget budget `mapstructure:\"budget,squash\"`\n" +
			"}\n\n" +
			"type budget struct {\n" +
			"\t// PerCall caps one call.\n" +
			"\tPerCall int `mapstructure:\"per_call\"`\n" +
			"}\n",
	}

	out, err := schemagen.NewConfigDocs(
		squashDocsConfig("schema", "svc/config"),
		schemagen.DocsDeps{Runner: nil, Root: textRepo},
	).Render(t.Context(), memoryCodebase(t, files))
	require.NoError(t, err)

	doc := string(out[squashDocPath])
	for _, row := range []string{
		"| `Tasks` | `[]string` | `tasks` |  | Tasks lists the tasks. |\n",
		"| `Relay.Batch` | `int` | `batch` |  | Batch sizes a batch. |\n",
		"| `Relay.Interval` | `int` | `interval` |  | " +
			"Interval is the poll interval in seconds. |\n",
		"| `Budget.PerCall` | `int` | `per_call` |  | PerCall caps one call. |\n",
	} {
		assert.Contains(t, doc, row)
	}

	assert.Contains(t, doc, "## config.Config (go)\n")
	assert.Contains(t, doc, "## relay.Section (go)\n")
	assert.NotContains(t, doc, "`relay_section`")
	assert.NotContains(t, doc, "| `budget` |")
	assert.NotContains(t, doc, "`budget` |")
}
