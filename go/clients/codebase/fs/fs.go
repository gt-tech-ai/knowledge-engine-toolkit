// Package fs is the plain-directory CodebaseSource: every file under a root, except the
// `.git` directory, with no version control.
package fs

import (
	"context"
	iofs "io/fs"
	"os"
	"path/filepath"
	"slices"
	"strings"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
)

// Source serves the files under a root directory.
type Source struct {
	// root is the absolute or working-directory-relative repository root.
	root string
}

// Compile-time assertion that Source satisfies CodebaseSource.
var _ interfaces.CodebaseSource = (*Source)(nil)

// New returns a Source rooted at root. It does no I/O.
func New(root string) *Source {
	return &Source{root: root}
}

// List walks root, skipping `.git`, and returns every regular file, sorted.
func (s *Source) List(ctx context.Context) ([]types.File, error) {
	var out []types.File

	err := filepath.WalkDir(s.root, func(p string, d iofs.DirEntry, err error) error {
		return s.visit(ctx, &out, p, d, err)
	})
	if err != nil {
		return nil, apperr.Wrap(err, apperr.ContextCode(err, apperr.CodeInternal),
			"walk "+s.root)
	}

	// A walk orders by entry name, so "a/x" would precede "a-b/x"; the contract is
	// sorted by path.
	slices.SortFunc(
		out,
		func(a, b types.File) int { return strings.Compare(a.Path, b.Path) },
	)

	return out, nil
}

// Read reads one file through an os.Root, so a path can never escape the root; a
// missing file is CodeNotFound.
func (s *Source) Read(_ context.Context, p string) ([]byte, error) {
	return ReadFile(s.root, p)
}

// Changed returns an empty set: the source has no version control.
func (*Source) Changed(context.Context, string) (map[string]bool, error) {
	return map[string]bool{}, nil
}

// visit records one regular file, skipping the .git directory and stopping on cancel. A
// path under the root that vanished mid-walk (a generator deleting what it wrote) is
// skipped; a missing root, or any other error, fails the walk.
func (s *Source) visit(
	ctx context.Context,
	out *[]types.File,
	text string,
	dirEntry iofs.DirEntry,
	err error,
) error {
	if err != nil {
		return s.walkErr(text, err)
	}

	err = ctx.Err()
	if err != nil {
		return apperr.Wrap(err, apperr.ContextCode(err, apperr.CodeCanceled), "walk")
	}

	if dirEntry.IsDir() && dirEntry.Name() == ".git" {
		return filepath.SkipDir
	}

	if !dirEntry.Type().IsRegular() {
		return nil
	}

	rel, err := filepath.Rel(s.root, text)
	if err != nil {
		return apperr.Wrap(err, apperr.CodeInternal, "relative path of "+text)
	}

	*out = append(
		*out,
		types.File{Path: filepath.ToSlash(rel), Untracked: false, Ignored: false},
	)

	return nil
}

// walkErr is the walk's answer to err at text: nil for a path under the root that no
// longer exists, so the walk goes on without it; err itself otherwise.
func (s *Source) walkErr(text string, err error) error {
	if apperr.StdIs(err, iofs.ErrNotExist) && text != s.root {
		return nil
	}

	return err
}

// ReadFile reads the repository-relative path p under root through an os.Root; a
// missing file is CodeNotFound and a path escaping the root CodeInvalidInput.
func ReadFile(root, text string) ([]byte, error) {
	currentRoot, err := os.OpenRoot(root)
	if err != nil {
		return nil, apperr.Wrap(err, apperr.CodeInternal, "open "+root)
	}

	defer func() { _ = currentRoot.Close() }()

	data, err := currentRoot.ReadFile(filepath.FromSlash(text))
	switch {
	case err == nil:
		return data, nil
	case os.IsNotExist(err):
		return nil, apperr.Wrap(err, apperr.CodeNotFound, "no file "+text)
	default:
		return nil, apperr.Wrap(err, apperr.CodeInvalidInput, "read "+text)
	}
}
