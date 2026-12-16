package schemagen

import (
	"bytes"
	"context"
	"fmt"
	"go/ast"
	"go/printer"
	"go/token"
	"maps"
	"path"
	"path/filepath"
	"reflect"
	"slices"
	"sort"
	"strconv"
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

// Struct tag keys and options the Go config reader interprets.
const (
	// tagMapstructure is the key the config decodes through.
	tagMapstructure = "mapstructure"

	// tagYAML is the yaml key, read only for its inline option.
	tagYAML = "yaml"

	// optSquash is mapstructure's flatten option.
	optSquash = "squash"

	// optInline is yaml's flatten option.
	optInline = "inline"

	// inlineKey is the key cell of an Inline row.
	inlineKey = "(inline)"
)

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

// goStruct is one struct type declared in a parsed directory.
type goStruct struct {
	// fields are the struct's fields.
	fields *ast.FieldList

	// imports maps each import's local name to its path; an unaliased import's local
	// name is the last element of its path.
	imports map[string]string

	// dir is the codebase-relative directory of the declaring file.
	dir string

	// pkg is the declaring file's package clause.
	pkg string

	// name is the type name.
	name string
}

// key identifies s among every parsed directory.
func (s *goStruct) key() string { return s.dir + "\x00" + s.name }

// structIndex is every struct of the parsed directories, with their constructors'
// defaults.
type structIndex struct {
	// fset positions every parsed file.
	fset *token.FileSet

	// byKey finds a struct by directory and name.
	byKey map[string]*goStruct

	// byName lists the structs of one name across directories.
	byName map[string][]*goStruct

	// defaults is directory → struct → (dotted) field → default value text.
	defaults map[string]map[string]map[string]string

	// order is every struct in parse order.
	order []*goStruct
}

// parseGoDirs returns one section per struct declared under dirs in cb with at least
// one documented row, sorted by title. Every directory is parsed once, as one set, so
// a field mapstructure squashes (or yaml inlines) resolves its type in any of them and
// its type's fields become rows of the parent, named by dotted Go path. A squashed type
// none of dirs declares, or one already being flattened (a cycle), is one row with
// Inline set. An empty dir is skipped.
func parseGoDirs(
	ctx context.Context,
	cb interfaces.Codebase,
	dirs []string,
) ([]Section, error) {
	ix, err := indexGoDirs(ctx, cb, dirs)
	if err != nil {
		return nil, err
	}

	sections := make([]Section, 0, len(ix.order))

	for _, s := range ix.order {
		scopes := []defaultScope{{dir: s.dir, name: s.name, prefix: ""}}

		fields := structFields(ix, s, "", map[string]bool{s.key(): true}, scopes)
		if len(fields) == 0 {
			continue
		}

		sections = append(sections, Section{
			Name: s.name, Package: s.pkg, Source: SourceGo, Fields: fields,
		})
	}

	sort.SliceStable(sections, func(i, j int) bool {
		return sections[i].Title() < sections[j].Title()
	})

	return sections, nil
}

// indexGoDirs parses every Go source under dirs once (a file under two of them is read
// once) and indexes its structs and Default constructors.
func indexGoDirs(
	ctx context.Context,
	cb interfaces.Codebase,
	dirs []string,
) (*structIndex, error) {
	ix := &structIndex{
		fset:     token.NewFileSet(),
		byKey:    map[string]*goStruct{},
		byName:   map[string][]*goStruct{},
		defaults: map[string]map[string]map[string]string{},
		order:    nil,
	}
	seen := map[string]bool{}

	for _, dir := range dirs {
		if dir == "" {
			continue
		}

		files, err := goSources(ctx, cb, dir)
		if err != nil {
			return nil, err
		}

		for _, f := range files {
			if seen[f.Path] {
				continue
			}

			seen[f.Path] = true

			file, err := parseGo(ctx, cb, ix.fset, f.Path)
			if err != nil {
				return nil, err
			}

			ix.add(path.Dir(f.Path), file)
		}
	}

	return ix, nil
}

// add indexes file's structs and records its Default constructors' values.
func (ix *structIndex) add(dir string, file *ast.File) {
	if ix.defaults[dir] == nil {
		ix.defaults[dir] = map[string]map[string]string{}
	}

	imports := fileImports(file)

	for _, decl := range file.Decls {
		if fn, ok := decl.(*ast.FuncDecl); ok {
			collectDefaults(ix.fset, fn, ix.defaults[dir])

			continue
		}

		gd, ok := decl.(*ast.GenDecl)
		if !ok || gd.Tok != token.TYPE {
			continue
		}

		for _, spec := range gd.Specs {
			ts, ok := spec.(*ast.TypeSpec)
			if !ok {
				continue
			}

			st, ok := ts.Type.(*ast.StructType)
			if !ok || st.Fields == nil {
				continue
			}

			s := &goStruct{
				fields: st.Fields, imports: imports, dir: dir,
				pkg: file.Name.Name, name: ts.Name.Name,
			}
			ix.byKey[s.key()] = s
			ix.byName[s.name] = append(ix.byName[s.name], s)
			ix.order = append(ix.order, s)
		}
	}
}

// fileImports maps each of file's imports to its local name: its alias, else the last
// element of its path. A blank or dot import has no name a selector can use.
func fileImports(file *ast.File) map[string]string {
	out := map[string]string{}

	for _, imp := range file.Imports {
		importPath, err := strconv.Unquote(imp.Path.Value)
		if err != nil {
			continue
		}

		local := path.Base(importPath)
		if imp.Name != nil {
			local = imp.Name.Name
		}

		if local != "_" && local != "." {
			out[local] = importPath
		}
	}

	return out
}

// resolve finds the struct a field's type names: an identifier in the field's own
// directory, or a selector x.T among the indexed structs named T whose directory's
// last element is the import path's; several such candidates narrow to those whose
// directory ends the import path. It reports false for anything else, or when no
// single candidate remains.
func (ix *structIndex) resolve(from *goStruct, expr ast.Expr) (*goStruct, bool) {
	if star, ok := expr.(*ast.StarExpr); ok {
		expr = star.X
	}

	switch typ := expr.(type) {
	case *ast.Ident:
		s, ok := ix.byKey[from.dir+"\x00"+typ.Name]

		return s, ok
	case *ast.SelectorExpr:
		pkg, ok := typ.X.(*ast.Ident)
		if !ok {
			return nil, false
		}

		importPath, ok := from.imports[pkg.Name]
		if !ok {
			return nil, false
		}

		return ix.byImport(importPath, typ.Sel.Name)
	default:
		return nil, false
	}
}

// byImport is the one struct named name whose directory matches importPath, if any.
func (ix *structIndex) byImport(importPath, name string) (*goStruct, bool) {
	var candidates []*goStruct

	for _, s := range ix.byName[name] {
		if path.Base(s.dir) == path.Base(importPath) {
			candidates = append(candidates, s)
		}
	}

	if len(candidates) > 1 {
		candidates = slices.DeleteFunc(candidates, func(s *goStruct) bool {
			return importPath != s.dir && !strings.HasSuffix(importPath, "/"+s.dir)
		})
	}

	if len(candidates) != 1 {
		return nil, false
	}

	return candidates[0], true
}

// defaultScope is one struct whose Default constructor can set a row's default: the
// row's field is found under prefix plus the field's name.
type defaultScope struct {
	// dir and name locate the struct.
	dir, name string

	// prefix is the dotted path from the struct to the row's own struct.
	prefix string
}

// rowDefault is the first default any scope records for field, outermost first, so a
// parent's literal overrides the inner type's own constructor.
func (ix *structIndex) rowDefault(scopes []defaultScope, field string) string {
	for _, scope := range scopes {
		if v, ok := ix.defaults[scope.dir][scope.name][scope.prefix+field]; ok {
			return v
		}
	}

	return ""
}

// structFields returns s's mapstructure-tagged fields as rows, named prefix plus the
// field name, with their doc comments and defaults. A field mapstructure squashes (or
// yaml inlines) contributes its type's rows in place, recursively; one whose type does
// not resolve, or is already on path (a cycle), is one Inline row carrying the field's
// own doc comment.
func structFields(
	ix *structIndex,
	s *goStruct,
	prefix string,
	onPath map[string]bool,
	scopes []defaultScope,
) []Field {
	var fields []Field

	for _, field := range s.fields.List {
		if field.Tag == nil {
			continue
		}

		name := fieldName(field)
		desc := docText(field.Doc)

		if flattens(field.Tag.Value) {
			fields = append(fields,
				flattened(ix, s, field, prefix+name, onPath, scopes, desc)...)

			continue
		}

		key, _ := tagParts(field.Tag.Value, tagMapstructure)
		if len(field.Names) == 0 || key == "" {
			continue
		}

		fields = append(fields, Field{
			Name: prefix + name, Type: source(ix.fset, field.Type), Key: key,
			Default: ix.rowDefault(scopes, name), Description: desc, Inline: false,
		})
	}

	return fields
}

// flattened is the rows a squashing field contributes: its type's rows under the
// dotted name, or one Inline row when the type does not resolve or is already on
// onPath.
func flattened(
	ix *structIndex,
	s *goStruct,
	field *ast.Field,
	name string,
	onPath map[string]bool,
	scopes []defaultScope,
	desc string,
) []Field {
	inner, ok := ix.resolve(s, field.Type)
	if !ok || onPath[inner.key()] {
		return []Field{{
			Name: name, Type: source(ix.fset, field.Type), Key: "",
			Default: "", Description: desc, Inline: true,
		}}
	}

	own := fieldName(field)
	nested := make([]defaultScope, 0, len(scopes)+1)

	for _, scope := range scopes {
		nested = append(nested, defaultScope{
			dir: scope.dir, name: scope.name, prefix: scope.prefix + own + ".",
		})
	}

	nested = append(nested, defaultScope{dir: inner.dir, name: inner.name, prefix: ""})

	inPath := maps.Clone(onPath)
	inPath[inner.key()] = true

	return structFields(ix, inner, name+".", inPath, nested)
}

// fieldName is a field's Go name; an embedded field's is its type's identifier, with
// the pointer and the package selector stripped (*relay.Section is Section).
func fieldName(field *ast.Field) string {
	if len(field.Names) > 0 {
		return field.Names[0].Name
	}

	expr := field.Type
	if star, ok := expr.(*ast.StarExpr); ok {
		expr = star.X
	}

	switch typ := expr.(type) {
	case *ast.Ident:
		return typ.Name
	case *ast.SelectorExpr:
		return typ.Sel.Name
	default:
		return ""
	}
}

// docText is a doc comment on one line; empty when there is none.
func docText(doc *ast.CommentGroup) string {
	if doc == nil {
		return ""
	}

	return strings.Join(strings.Fields(doc.Text()), " ")
}

// flattens reports whether mapstructure squashes a field into its parent: its
// mapstructure tag has the squash option, or it has no mapstructure name and its yaml
// tag has the inline option. A field with a mapstructure name and no squash is that
// key, whatever its yaml tag says, because the config decodes through mapstructure.
func flattens(rawTag string) bool {
	name, opts := tagParts(rawTag, tagMapstructure)
	if slices.Contains(opts, optSquash) {
		return true
	}

	if name != "" {
		return false
	}

	_, opts = tagParts(rawTag, tagYAML)

	return slices.Contains(opts, optInline)
}

// tagParts returns key's name and its options (the comma-separated parts after the
// name) in a raw struct tag; both are empty when the tag has no key.
func tagParts(rawTag, key string) (name string, opts []string) {
	val, ok := reflect.StructTag(strings.Trim(rawTag, "`")).Lookup(key)
	if !ok {
		return "", nil
	}

	parts := strings.Split(val, ",")

	return parts[0], parts[1:]
}

// collectDefaults records the keyed fields of a `func Default<X>() X` (or *X)
// constructor's returned composite literal into defaults[X]. A keyed value that is
// itself a composite literal (or &literal) also records its keyed fields under the
// dotted path, so `Relay: relay.Section{Interval: 30}` yields "Relay.Interval" = "30"
// for a flattened row.
func collectDefaults(
	fset *token.FileSet,
	fn *ast.FuncDecl,
	defaults map[string]map[string]string,
) {
	if fn.Recv != nil || fn.Body == nil || !strings.HasPrefix(fn.Name.Name, "Default") {
		return
	}
	for _, stmt := range fn.Body.List {
		ret, ok := stmt.(*ast.ReturnStmt)
		if !ok || len(ret.Results) != 1 {
			continue
		}
		expr := ret.Results[0]
		if u, ok := expr.(*ast.UnaryExpr); ok && u.Op == token.AND {
			expr = u.X
		}
		lit, ok := expr.(*ast.CompositeLit)
		if !ok {
			continue
		}
		name, ok := lit.Type.(*ast.Ident)
		if !ok {
			continue
		}
		if defaults[name.Name] == nil {
			defaults[name.Name] = map[string]string{}
		}
		recordLiteral(fset, defaults[name.Name], "", lit)
	}
}

// recordLiteral records lit's keyed fields into into under prefix, descending into
// each keyed value that is a composite literal or the address of one.
func recordLiteral(
	fset *token.FileSet,
	into map[string]string,
	prefix string,
	lit *ast.CompositeLit,
) {
	for _, elt := range lit.Elts {
		kv, ok := elt.(*ast.KeyValueExpr)
		if !ok {
			continue
		}

		key, ok := kv.Key.(*ast.Ident)
		if !ok {
			continue
		}

		into[prefix+key.Name] = source(fset, kv.Value)

		value := kv.Value
		if u, ok := value.(*ast.UnaryExpr); ok && u.Op == token.AND {
			value = u.X
		}

		if inner, ok := value.(*ast.CompositeLit); ok {
			recordLiteral(fset, into, prefix+key.Name+".", inner)
		}
	}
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
// type's directory in GoDirs to see its keys. A Python class or Kind that cannot be
// introspected is left out.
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
	pySecs, err := pythonSections(ctx, cb, d.cfg, d.deps, false)
	if err != nil {
		return nil, err
	}
	kinds, err := ExtractGoKinds(ctx, cb, d.cfg.GoKinds)
	if err != nil {
		return nil, err
	}
	kinds = append(kinds,
		ExtractPythonKinds(ctx, d.deps.Runner, cb, d.deps.Root, d.cfg.PythonKinds)...)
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
