package unit_test

import (
	"bytes"
	"encoding/csv"
	"strings"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/csvfile"
)

// TestCSVFileRender tests the one CSV file shape every export writes.
//
// Why this test is important:
//   - A file without a UTF-8 byte-order mark opens in Excel on Windows as the system code
//     page, so every non-ASCII name is garbled; LF line ends and unquoted fields break
//     other readers; and a cell starting with "=" runs as a formula (CSV injection).
//
// What it tests:
//   - The file starts with the byte-order mark and ends each record with CRLF; a line
//     break inside a quoted field is written as CRLF too.
//   - A field holding a comma, a quote or a line break is quoted with its quotes doubled,
//     and the records read back unchanged through encoding/csv.
//   - Non-ASCII text survives as UTF-8.
//   - Formula-like cells are written as text; numbers, negative ones included, are not.
//   - A nil header writes no header record.
func TestCSVFileRender(t *testing.T) {
	t.Parallel()

	header := []string{textName, "note", "delta"}
	rows := [][]string{
		{"Zoë, Ltd.", "said \"hi\"\nthen left", "-1.5"},
		{"=HYPERLINK(\"x\")", "@SUM(A1)", "+3"},
	}

	got, err := csvfile.Render(header, rows)
	require.NoError(t, err)

	text := string(got)
	assert.True(t, strings.HasPrefix(text, csvfile.ByteOrderMark))
	assert.True(t, strings.HasSuffix(text, "\r\n"))
	assert.Contains(t, text, "\"Zoë, Ltd.\"")
	assert.Contains(t, text, "\"said \"\"hi\"\"\r\nthen left\"")

	records, err := csv.NewReader(
		bytes.NewReader(bytes.TrimPrefix(got, []byte(csvfile.ByteOrderMark))),
	).ReadAll()
	require.NoError(t, err)
	assert.Equal(t, [][]string{
		header,
		{"Zoë, Ltd.", "said \"hi\"\nthen left", "-1.5"},
		{"'=HYPERLINK(\"x\")", "'@SUM(A1)", "+3"},
	}, records)

	bare, err := csvfile.Render(nil, [][]string{{"a"}})
	require.NoError(t, err)
	assert.Equal(t, csvfile.ByteOrderMark+"a\r\n", string(bare))
}

// TestCSVFileNeutralizeCell tests the formula neutralization on its own.
//
// Why this test is important:
//   - Exports that build their rows by hand call it directly; a number written as text
//     ("'-3") stops a spreadsheet from summing a column, and a missed lead lets a formula
//     run.
//
// What it tests:
//   - Every formula lead that is not a number gains the quote prefix.
//   - Numbers and plain text are returned unchanged, and the input row is not mutated.
func TestCSVFileNeutralizeCell(t *testing.T) {
	t.Parallel()

	cases := map[string]string{
		"":          "",
		textPlain:   textPlain,
		"-3":        "-3",
		"+2.5e3":    "+2.5e3",
		"=1+1":      "'=1+1",
		"-cmd":      "'-cmd",
		"@x":        "'@x",
		"\tlead":    "'\tlead",
		"\rlead":    "'\rlead",
		"a=b":       "a=b",
		"100%":      "100%",
		"$41.00":    "$41.00",
		"+":         "'+",
		"-Infinity": "-Infinity",
	}
	for in, want := range cases {
		assert.Equal(t, want, csvfile.NeutralizeCell(in), in)
	}

	row := []string{"=x", "1"}
	assert.Equal(t, []string{"'=x", "1"}, csvfile.NeutralizeRow(row))
	assert.Equal(t, []string{"=x", "1"}, row)
}
