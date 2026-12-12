package unit_test

import (
	"go/scanner"
	"go/token"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"testing"

	"github.com/stretchr/testify/require"

	fscodebase "github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/codebase/fs"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/codebase"
)

const (
	// docstringQuote opens and closes a Python docstring.
	docstringQuote = `"""`

	// quotesPerDocstring is how many docstringQuote marks one docstring has.
	quotesPerDocstring = 2
)

// recordIDRules are the patterns the guard refuses: a decision-record id anywhere,
// and, in comment text, a ticket id (an uppercase tracker key, a hyphen and a number)
// or a story id (the word story and a dotted number).
type recordIDRules struct {
	// anywhere matches a decision-record id.
	anywhere *regexp.Regexp

	// inComment matches a ticket or story id; group 1 is a ticket's key.
	inComment *regexp.Regexp
}

// newRecordIDRules compiles the guard's patterns.
func newRecordIDRules() recordIDRules {
	return recordIDRules{
		anywhere:  regexp.MustCompile(`\bADR-\d{4}\b`),
		inComment: regexp.MustCompile(`\b([A-Z][A-Z0-9]+)-\d+\b|\b[Ss]tory \d+\.\d+\b`),
	}
}

// readsPast reports whether a ticket-shaped key is not a ticket: the spelling of a
// standard (SHA-256, UTF-8, AES-256), or a record id the anywhere rule already
// reports.
func readsPast(key string) bool {
	return slices.Contains([]string{"ADR", "AES", "SHA", "UTF"}, key)
}

// commentIDs returns the ticket and story ids in one line of comment text.
func (r recordIDRules) commentIDs(text string) []string {
	var ids []string

	for _, match := range r.inComment.FindAllStringSubmatch(text, -1) {
		if !readsPast(match[1]) {
			ids = append(ids, match[0])
		}
	}

	return ids
}

// hit renders one finding as path:line: id.
func hit(path string, line int, id string) string {
	return path + ":" + strconv.Itoa(line) + ": " + id
}

// goComments returns each Go comment line with its 1-based line number, read by the Go
// scanner so a "//" inside a string literal is not a comment.
func goComments(src []byte) map[int]string {
	fset := token.NewFileSet()
	file := fset.AddFile("", fset.Base(), len(src))
	lines := map[int]string{}

	var scan scanner.Scanner

	scan.Init(file, src, nil, scanner.ScanComments)

	for {
		pos, tok, lit := scan.Scan()
		if tok == token.EOF {
			return lines
		}

		if tok == token.COMMENT {
			addCommentLines(lines, fset.Position(pos).Line, lit)
		}
	}
}

// addCommentLines records each line of one comment, starting at line start.
func addCommentLines(lines map[int]string, start int, comment string) {
	for offset, text := range strings.Split(comment, textNewline) {
		lines[start+offset] = text
	}
}

// pyComments returns each Python comment or docstring line with its 1-based line
// number.
func pyComments(src []byte) map[int]string {
	lines := map[int]string{}
	inDocstring := false

	for index, line := range strings.Split(string(src), textNewline) {
		quoted := strings.Contains(line, docstringQuote)
		if inDocstring || quoted {
			lines[index+1] = line
		} else if _, comment, found := strings.Cut(line, "#"); found {
			lines[index+1] = comment
		}

		if strings.Count(line, docstringQuote)%quotesPerDocstring == 1 {
			inDocstring = !inDocstring
		}
	}

	return lines
}

// fileHits returns every id the guard refuses in one source file.
func (r recordIDRules) fileHits(path string, src []byte) []string {
	var hits []string

	for index, line := range strings.Split(string(src), textNewline) {
		for _, id := range r.anywhere.FindAllString(line, -1) {
			hits = append(hits, hit(path, index+1, id))
		}
	}

	comments := pyComments(src)
	if strings.HasSuffix(path, ".go") {
		comments = goComments(src)
	}

	for line, text := range comments {
		for _, id := range r.commentIDs(text) {
			hits = append(hits, hit(path, line, id))
		}
	}

	return hits
}

// TestTools_SourceCitesNoRecordIDs tests that no source cites a record or ticket id.
//
// Why this test is important:
//   - The repository is self-contained: a decision-record, ticket or story id in code
//     points a reader at a document that is not here and rots when the tracker
//     moves. The code says what the rule is instead.
//
// What it tests:
//   - no .go or .py file under go/ and python/techai_webutils/{src,tests} contains a
//     decision-record id anywhere
//   - no comment (a Go comment, a Python # comment or docstring line) contains a ticket
//     id or a story id; string data is not a comment, and the spelling of a standard
//     (SHA-256, UTF-8, AES-256) is not a ticket
func TestTools_SourceCitesNoRecordIDs(t *testing.T) {
	t.Parallel()

	source := codebase.New(
		fscodebase.New(filepath.FromSlash(repoRoot)),
		codebase.NewSnapshot("record-ids"),
		nil,
	)

	selector := new(types.FileSelector)

	selector.Roots = []string{
		"go",
		"python/techai_webutils/src",
		"python/techai_webutils/tests",
	}
	selector.Exts = []string{".go", ".py"}

	files, err := source.Files(t.Context(), selector)
	require.NoError(t, err)
	require.NotEmpty(t, files)

	rules := newRecordIDRules()

	hits := make([]string, 0, len(files))

	for _, file := range files {
		text, err := source.Text(t.Context(), file.Path)
		require.NoError(t, err)

		hits = append(hits, rules.fileHits(file.Path, text.Bytes)...)
	}

	slices.Sort(hits)
	require.Empty(t, hits, "cite the rule in words, not a record or ticket id")
}
