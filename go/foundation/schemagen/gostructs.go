package schemagen

import (
	"context"
	"go/ast"
	"go/token"
	"maps"
	"path"
	"reflect"
	"slices"
	"sort"
	"strconv"
	"strings"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
)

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

	// literalMark suffixes a recorded default's dotted path when its value is a
	// composite literal; no Go identifier contains it.
	literalMark = "{}"
)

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

// fileImports maps each of file's imports to its local name: its alias, else the
// package name its path implies (importName). A blank or dot import has no name a
// selector can use.
func fileImports(file *ast.File) map[string]string {
	out := map[string]string{}

	for _, imp := range file.Imports {
		importPath, err := strconv.Unquote(imp.Path.Value)
		if err != nil {
			continue
		}

		local := importName(importPath)
		if imp.Name != nil {
			local = imp.Name.Name
		}

		if local != "_" && local != "." {
			out[local] = importPath
		}
	}

	return out
}

// importName is the package name an unaliased import path implies: its last element,
// skipping a /vN major-version element and dropping a .vN suffix
// (example.com/lib/v2 is lib, gopkg.in/yaml.v3 is yaml).
func importName(importPath string) string {
	base := path.Base(importPath)
	if majorVersion(base) && path.Dir(importPath) != "." {
		base = path.Base(path.Dir(importPath))
	}

	if name, suffix, ok := strings.Cut(base, "."); ok && majorVersion(suffix) {
		return name
	}

	return base
}

// majorVersion reports whether s is a major-version element: v followed by digits.
func majorVersion(s string) bool {
	digits, ok := strings.CutPrefix(s, "v")
	if !ok || digits == "" {
		return false
	}

	_, err := strconv.Atoi(digits)

	return err == nil
}

// resolve finds the struct a field's type names: an identifier in the field's own
// directory, or a selector x.T resolved through the file's imports (byImport). It
// reports false for anything else.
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

// byImport is the one struct named name whose codebase-relative directory ends
// importPath (example.com/schema/relay ends with schema/relay). An import path with no
// slash (a module named by one element) matches a directory by its last element
// instead. Anything but exactly one candidate reports false, so a type from another
// module never resolves to a documented directory that merely shares its last element.
func (ix *structIndex) byImport(importPath, name string) (*goStruct, bool) {
	var candidates []*goStruct

	for _, s := range ix.byName[name] {
		if importPath == s.dir || strings.HasSuffix(importPath, "/"+s.dir) ||
			!strings.Contains(importPath, "/") && path.Base(s.dir) == importPath {
			candidates = append(candidates, s)
		}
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
// parent's literal overrides the inner type's own constructor. flattened leaves the
// inner constructor out when a parent's literal sets the squashed field, since a key
// that literal omits is the zero value at run time.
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
		if name == "" || key == "" {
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
	setByLiteral := false

	for _, scope := range scopes {
		if _, ok := ix.defaults[scope.dir][scope.name][scope.prefix+own+literalMark]; ok {
			setByLiteral = true
		}

		nested = append(nested, defaultScope{
			dir: scope.dir, name: scope.name, prefix: scope.prefix + own + ".",
		})
	}

	if !setByLiteral {
		nested = append(nested, defaultScope{
			dir: inner.dir, name: inner.name, prefix: "",
		})
	}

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
// name) in a raw struct tag, written as a raw or an interpreted string literal; both
// are empty when the tag has no key.
func tagParts(rawTag, key string) (name string, opts []string) {
	tag, err := strconv.Unquote(rawTag)
	if err != nil {
		tag = strings.Trim(rawTag, "`")
	}

	val, ok := reflect.StructTag(tag).Lookup(key)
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
// each keyed value that is a composite literal or the address of one; such a value
// also records its path plus literalMark, so a flattened row knows the parent's
// literal set the squashed field.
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
			into[prefix+key.Name+literalMark] = ""
			recordLiteral(fset, into, prefix+key.Name+".", inner)
		}
	}
}
