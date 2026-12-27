// Package csvfile writes a table as a CSV file that a spreadsheet opens as it was meant:
// UTF-8 with a byte-order mark (so Excel on Windows reads non-ASCII text as UTF-8, not as
// the system code page), CRLF line ends and RFC 4180 quoting. Every cell is neutralized
// first: a cell a spreadsheet would run as a formula ("=HYPERLINK(…)") is written as
// text, while a number, negative ones included, stays a number.
package csvfile

import (
	"bytes"
	"encoding/csv"
	"io"
	"strconv"
	"strings"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
)

// ContentType is the media type of every file this package writes.
const ContentType = "text/csv; charset=utf-8"

// ByteOrderMark is the UTF-8 byte-order mark each file starts with.
const ByteOrderMark = "\uFEFF"

// formulaLeads are the first characters a spreadsheet reads a cell as a formula from
// (the OWASP CSV-injection list).
const formulaLeads = "=+-@\t\r"

// formulaEscape is prefixed to a formula-like cell so a spreadsheet shows it as text.
const formulaEscape = "'"

// floatBits is the precision a numeric cell is parsed at.
const floatBits = 64

// Render returns header and rows as one CSV file (see Encode).
func Render(header []string, rows [][]string) ([]byte, error) {
	var buf bytes.Buffer

	err := Encode(&buf, header, rows)
	if err != nil {
		return nil, err
	}

	return buf.Bytes(), nil
}

// Encode writes to out the byte-order mark, then header and each row as RFC 4180 records
// with CRLF line ends, every cell neutralized (NeutralizeCell). A nil header writes no
// header record. A write failure returns an internal coded error.
func Encode(out io.Writer, header []string, rows [][]string) error {
	_, err := io.WriteString(out, ByteOrderMark)
	if err != nil {
		return apperr.Wrap(err, apperr.CodeInternal, "write the CSV byte-order mark")
	}

	writer := csv.NewWriter(out)

	writer.UseCRLF = true

	if header != nil {
		err = writer.Write(NeutralizeRow(header))
	}

	for i := 0; err == nil && i < len(rows); i++ {
		err = writer.Write(NeutralizeRow(rows[i]))
	}

	if err == nil {
		writer.Flush()

		err = writer.Error()
	}

	if err != nil {
		return apperr.Wrap(err, apperr.CodeInternal, "write the CSV records")
	}

	return nil
}

// NeutralizeRow returns row with every cell neutralized; row itself is left unchanged.
func NeutralizeRow(row []string) []string {
	out := make([]string, len(row))
	for i, cell := range row {
		out[i] = NeutralizeCell(cell)
	}

	return out
}

// NeutralizeCell returns cell, prefixed with a quote mark when it starts with a formula
// lead and is not a number: "=HYPERLINK(…)" and "@SUM(A1)" are shown as text, while a
// negative amount such as "-1.5" stays a number.
func NeutralizeCell(cell string) string {
	if cell == "" || !strings.ContainsRune(formulaLeads, rune(cell[0])) {
		return cell
	}

	_, err := strconv.ParseFloat(cell, floatBits)
	if err == nil {
		return cell
	}

	return formulaEscape + cell
}
