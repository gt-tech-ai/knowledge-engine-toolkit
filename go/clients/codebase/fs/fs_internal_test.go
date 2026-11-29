package fs

import (
	"context"
	iofs "io/fs"
	"path/filepath"
	"testing"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
)

// TestSource_VisitSkipsAPathThatVanished tests the walk callback when an entry is
// deleted while the walk runs.
//
// Why this test is important:
//   - Generators running beside a walk create and delete files under the root; a
//     directory removed between its listing and its read must drop out of the file
//     list, not fail every caller's walk. It is white-box because the window between
//     WalkDir's listing and its read cannot be opened on demand through List.
//
// What it tests:
//   - A not-exist error on a path under the root is skipped and records nothing.
//   - The same error on the root itself, and any other error, still fails the walk.
func TestSource_VisitSkipsAPathThatVanished(t *testing.T) {
	t.Parallel()

	root := t.TempDir()
	source := New(root)

	var out []types.File

	gone := filepath.Join(root, "gen", "tmp")

	err := source.visit(context.Background(), &out, gone, nil, iofs.ErrNotExist)
	if err != nil {
		t.Fatalf("a vanished path failed the walk: %v", err)
	}

	if len(out) != 0 {
		t.Fatalf("a vanished path was recorded: %v", out)
	}

	err = source.visit(context.Background(), &out, root, nil, iofs.ErrNotExist)
	if err == nil {
		t.Fatal("a missing root did not fail the walk")
	}

	err = source.visit(context.Background(), &out, gone, nil, iofs.ErrPermission)
	if err == nil {
		t.Fatal("a permission error did not fail the walk")
	}
}
