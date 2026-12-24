package schemagen

import (
	"bytes"
	"context"
	"fmt"
	"go/ast"
	"go/printer"
	"go/token"
	"maps"
	"path/filepath"
	"slices"
	"sort"
	"strings"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
)

// Field is one documented configuration attribute.
type Field struct {
	// Name is the Go field name or the Python field key.
	Name string

	// Type is the Go type text or the JSON-schema type.
	Type string

	// Key is the mapstructure key (Go) or the field key (Python).
	Key string

	// Default is the default value text, from the Go Default<Struct> constructor or
	// the Python schema's "default"; empty when there is none.
	Default string

	// Description is the Go doc comment or the Python field description.
	Description string

	// Inline marks a field mapstructure squashes (or yaml inlines) into this section
	// whose type the reference could not read: a type outside the documented
	// directories, or one already being flattened. It has no key of its own (Key is
	// empty, rendered as "(inline)"), its Description is the squashing field's own doc
	// comment, and AuditContract does not report it.
	Inline bool
}

// inlineKey is the key cell of an Inline row.
const inlineKey = "(inline)"

// Section is the fields of one config struct or settings model.
type Section struct {
	// Name is the Go struct or Python settings class name.
	Name string

	// Package is the Go package declaring the struct; empty for Python.
	Package string

	// Source is SourceGo or SourcePython.
	Source string

	// Fields are the documented attributes, in declaration (Go) or key (Python) order.
	Fields []Field
}

// Title is the section heading: <package>.<Name> for Go, the class name for Python.
func (s Section) Title() string {
	if s.Package == "" {
		return s.Name
	}
	return s.Package + "." + s.Name
}

// PythonSettingsRef locates one pydantic settings class.
type PythonSettingsRef struct {
	// Dir is the codebase-relative service project directory.
	Dir string `yaml:"dir"`

	// Module is the importable module holding the class.
	Module string `yaml:"module"`

	// Class is the settings class name.
	Class string `yaml:"class"`
}

// DocsConfig is what the config reference documents and where it is written.
type DocsConfig struct {
	// Path is the reference's codebase-relative output path.
	Path string `yaml:"path"`

	// Preamble is the markdown before the tables (title, provenance, how to override).
	Preamble string `yaml:"preamble"`

	// SchemaDir is the Go config schema directory; empty documents no Go structs.
	SchemaDir string `yaml:"schema_dir"`

	// GoDirs are more Go config directories (a service's own config package),
	// documented beside SchemaDir's structs.
	GoDirs []string `yaml:"go_dirs"`

	// PythonPrelude are Python statements run before a settings class is imported
	// (e.g. pointing its config loader at an empty directory).
	PythonPrelude string `yaml:"python_prelude"`

	// Python are the settings classes to document.
	Python []PythonSettingsRef `yaml:"python"`

	// GoKinds are the Go Kinds to list.
	GoKinds []GoKindRef `yaml:"go_kinds"`

	// PythonKinds are the Python Kinds to list.
	PythonKinds []PythonKindRef `yaml:"python_kinds"`
}

// DocsDeps carries what introspecting Python settings needs.
type DocsDeps struct {
	// Runner runs the Python introspection.
	Runner interfaces.CommandRunner

	// Root is the working-tree root the codebase paths are relative to.
	Root string
}

// ParseGoSchema returns one section per struct under dir in cb whose fields carry
// mapstructure tags, sorted by title, each field with its type, key, doc comment and
// the value its own package's Default<Struct> constructor sets. A field mapstructure
// squashes (or yaml inlines) is flattened into its parent's rows (see parseGoDirs). A
// missing dir has no sections.
func ParseGoSchema(
	ctx context.Context,
	cb interfaces.Codebase,
	dir string,
) ([]Section, error) {
	return parseGoDirs(ctx, cb, []string{dir})
}

// goSections returns the sections of cfg's SchemaDir and every GoDirs entry, parsed as
// one set so a squashed field in one directory resolves a type declared in another,
// sorted by title.
func goSections(ctx context.Context, cb interfaces.Codebase, cfg DocsConfig) (
	[]Section, error,
) {
	return parseGoDirs(ctx, cb, append([]string{cfg.SchemaDir}, cfg.GoDirs...))
}

// source renders an expression back to source text.
func source(fset *token.FileSet, expr ast.Expr) string {
	var buf bytes.Buffer
	if err := printer.Fprint(&buf, fset, expr); err != nil {
		return "?"
	}
	return buf.String()
}

// pythonSections introspects each settings class whose service directory cb holds.
// Under strict, a present class that cannot be introspected is an error; otherwise it
// is left out.
func pythonSections(
	ctx context.Context,
	cb interfaces.Codebase,
	cfg DocsConfig,
	deps DocsDeps,
	strict bool,
) ([]Section, error) {
	var sections []Section
	for _, ref := range cfg.Python {
		if !hasDir(ctx, cb, ref.Dir) {
			continue
		}
		prelude := ""
		if cfg.PythonPrelude != "" {
			prelude = cfg.PythonPrelude + "; "
		}
		script := fmt.Sprintf("import json,os; %sfrom %s import %s; "+
			"print(json.dumps(%s.model_json_schema()))",
			prelude, ref.Module, ref.Class, ref.Class)
		var schema map[string]any
		err := runPython(
			ctx,
			deps.Runner,
			filepath.Join(deps.Root, ref.Dir),
			script,
			&schema,
		)
		switch {
		case err != nil && strict:
			return nil, apperr.Wrap(err, apperr.CodeInternal,
				"introspect python settings "+ref.Class)
		case err != nil:
			continue
		}
		sections = append(sections, pythonSection(ref.Class, schema))
	}
	return sections, nil
}

// pythonSection flattens a model_json_schema's top-level properties into a section,
// sorted by key; a property with no type is an object.
func pythonSection(class string, schema map[string]any) Section {
	sec := Section{Name: class, Source: SourcePython}
	props, _ := schema["properties"].(map[string]any)
	for _, k := range slices.Sorted(maps.Keys(props)) {
		spec, _ := props[k].(map[string]any)
		desc, _ := spec["description"].(string)
		typ, _ := spec["type"].(string)
		if typ == "" {
			typ = "object"
		}
		def := ""
		if v, ok := spec["default"]; ok && v != nil {
			def = fmt.Sprintf("%v", v)
		}
		sec.Fields = append(sec.Fields, Field{
			Name: k, Type: typ, Key: k, Default: def, Description: desc, Inline: false,
		})
	}
	return sec
}

// docs is the config reference Generator.
type docs struct {
	// deps runs the Python introspection.
	deps DocsDeps

	// cfg is what the reference documents.
	cfg DocsConfig
}

// NewConfigDocs returns a Generator that renders the config reference to cfg.Path: the
// preamble, a Selectable Kinds table, then one table per Go section and per Python
// section. A Go field mapstructure squashes (or yaml inlines) is flattened into its
// parent's table under its type's own keys, named by dotted Go path; a squashed type
// outside SchemaDir and GoDirs is one row keyed "(inline)", so a consumer lists that
// type's directory in GoDirs to see its keys. A Python class or Kind whose service
// directory is absent is left out; one that is present but cannot be introspected fails
// the render, so a failed Python run never yields a reference missing its rows.
func NewConfigDocs(cfg DocsConfig, deps DocsDeps) interfaces.Generator {
	return &docs{cfg: cfg, deps: deps}
}

// Name identifies the generator.
func (d *docs) Name() string { return "config-docs" }

// Inputs are the schema, settings and Kind source directories.
func (d *docs) Inputs() types.FileSelector {
	roots := []string{}
	if d.cfg.SchemaDir != "" {
		roots = append(roots, d.cfg.SchemaDir)
	}
	roots = append(roots, d.cfg.GoDirs...)
	for _, r := range d.cfg.Python {
		roots = append(roots, r.Dir)
	}
	for _, r := range d.cfg.GoKinds {
		roots = append(roots, r.PackageDir)
	}
	for _, r := range d.cfg.PythonKinds {
		roots = append(roots, r.Dir)
	}
	slices.Sort(roots)
	return types.FileSelector{Roots: slices.Compact(roots), IncludeGenerated: true}
}

// Render builds the reference from cb. A Python module, class or enum that is not an
// identifier is CodeInvalidInput.
func (d *docs) Render(
	ctx context.Context,
	cb interfaces.Codebase,
) (types.Artifacts, error) {
	if err := d.cfg.validatePython(); err != nil {
		return nil, err
	}
	goSecs, err := goSections(ctx, cb, d.cfg)
	if err != nil {
		return nil, err
	}
	// Strict: a present class or Kind that cannot be introspected fails the render, so a
	// transient Python failure is reported as itself, never as a reference without its
	// rows (which the drift check would call stale, and gen would write).
	pySecs, err := pythonSections(ctx, cb, d.cfg, d.deps, true)
	if err != nil {
		return nil, err
	}
	kinds, err := ExtractGoKinds(ctx, cb, d.cfg.GoKinds)
	if err != nil {
		return nil, err
	}
	pyKinds, err := pythonKinds(ctx, d.deps.Runner, cb, d.deps.Root,
		d.cfg.PythonKinds, true)
	if err != nil {
		return nil, err
	}
	kinds = append(kinds, pyKinds...)
	return types.Artifacts{
		d.cfg.Path: []byte(render(d.cfg.Preamble, append(goSecs, pySecs...), kinds)),
	}, nil
}

// AuditContract returns the documentation violations, sorted: a Go config field with
// no doc comment and a Python field with no description. A flattened field is named by
// its dotted Go path (Config.Budget.Calls). An Inline row is never reported: it stands
// for keys of a type the reference cannot read, which documenting the squashing field
// would not document. A present Python class that
// cannot be introspected is an error, so a broken environment cannot pass the audit; a
// Python module, class or enum that is not an identifier is CodeInvalidInput.
func AuditContract(
	ctx context.Context,
	cb interfaces.Codebase,
	cfg DocsConfig,
	deps DocsDeps,
) ([]string, error) {
	if err := cfg.validatePython(); err != nil {
		return nil, err
	}
	goSecs, err := goSections(ctx, cb, cfg)
	if err != nil {
		return nil, err
	}
	pySecs, err := pythonSections(ctx, cb, cfg, deps, true)
	if err != nil {
		return nil, err
	}
	var violations []string
	for _, sec := range slices.Concat(goSecs, pySecs) {
		missing := "missing doc comment"
		if sec.Source == SourcePython {
			missing = "missing Field(description=…)"
		}
		for _, f := range sec.Fields {
			if !f.Inline && strings.TrimSpace(f.Description) == "" {
				violations = append(violations, sec.Name+"."+f.Name+": "+missing)
			}
		}
	}
	slices.Sort(violations)
	return violations, nil
}

// validatePython rejects a Python settings or Kind reference whose module, class or enum
// is not an identifier, before any of them is run.
func (cfg DocsConfig) validatePython() error {
	for _, ref := range cfg.Python {
		if err := pythonNames(ref.Module, ref.Class); err != nil {
			return err
		}
	}
	for _, ref := range cfg.PythonKinds {
		if err := ref.validate(); err != nil {
			return err
		}
	}
	return nil
}

// render emits the reference markdown.
func render(preamble string, sections []Section, kinds []KindEntry) string {
	var b strings.Builder
	if preamble == "" {
		preamble = "# Configuration Reference\n\n"
	}
	b.WriteString(preamble)
	renderKinds(&b, kinds)
	for _, sec := range sections {
		fmt.Fprintf(&b, "## %s (%s)\n\n", sec.Title(), sec.Source)
		b.WriteString("| Field | Type | Key | Default | Description |\n" +
			"| --- | --- | --- | --- | --- |\n")
		for _, f := range sec.Fields {
			key := "`" + cell(f.Key) + "`"
			if f.Inline {
				key = inlineKey
			}

			fmt.Fprintf(&b, "| `%s` | `%s` | %s | %s | %s |\n",
				cell(f.Name), cell(f.Type), key, codeOrEmpty(f.Default),
				cell(f.Description))
		}
		b.WriteString("\n")
	}
	return b.String()
}

// renderKinds emits the Selectable Kinds table, sorted by label; nothing when empty.
func renderKinds(b *strings.Builder, kinds []KindEntry) {
	if len(kinds) == 0 {
		return
	}
	sorted := slices.Clone(kinds)
	sort.SliceStable(
		sorted,
		func(i, j int) bool { return sorted[i].Label < sorted[j].Label },
	)
	b.WriteString("## Selectable Kinds\n\n")
	b.WriteString("Each config-selected implementation and its allowed `kind` values, " +
		"extracted from the factory source (Go `Kind.String()`, Python `StrEnum`). An " +
		"empty/omitted `kind` uses the tier's default (see each tier's `Default` below).\n\n")
	b.WriteString(
		"| Kind | Config key | Allowed values | Source |\n| --- | --- | --- | --- |\n",
	)
	for _, k := range sorted {
		vals := make([]string, len(k.Values))
		for i, v := range k.Values {
			vals[i] = "`" + escapePipe(v) + "`"
		}
		fmt.Fprintf(b, "| %s | `%s` | %s | %s |\n",
			escapePipe(k.Label), escapePipe(k.Key), strings.Join(vals, ", "), k.Source)
	}
	b.WriteString("\n")
}

// codeOrEmpty renders a default as inline code, or nothing.
func codeOrEmpty(s string) string {
	if s == "" {
		return ""
	}
	return "`" + cell(s) + "`"
}

// cell makes s safe in one table cell: whitespace runs collapse to one space, the
// padding that leaves inside braces and a trailing comma are dropped, and `|` is
// escaped.
func cell(s string) string {
	s = strings.Join(strings.Fields(s), " ")
	s = strings.NewReplacer("{ ", "{", ", }", "}", " }", "}").Replace(s)
	return escapePipe(s)
}

// escapePipe escapes a literal `|` so it cannot split a table cell.
func escapePipe(s string) string {
	return strings.ReplaceAll(s, "|", "\\|")
}
