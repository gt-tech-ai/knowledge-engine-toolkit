package report

import (
	"bytes"
	"strings"
)

// minDiffLineLen is the shortest line that has a diff marker and content.
const minDiffLineLen = 2

// summaryWidth caps one condensed output line.
const summaryWidth = 200

// ActionableLines condenses a failed step's captured output to at most limit lines an
// operator can act on. It keeps the decisive lines first (Go test failures, file:line
// compiler and linter errors, pytest FAILED lines, the files a diff touches,
// govulncheck findings, Terraform `Error:` diagnostics); when there are none it keeps
// the first lines that are not noise (see IsNoiseLine). Each line is trimmed and capped
// at 200 characters. The lines past limit are dropped; the console's failure block
// counts them through condenseOutput.
func ActionableLines(output []byte, limit int) []string {
	kept, _ := condenseOutput(output, limit)

	return kept
}

// condenseOutput is ActionableLines that also counts the actionable lines it dropped
// past limit, so a failure block can say it was cut instead of reading as complete.
func condenseOutput(output []byte, limit int) (kept []string, dropped int) {
	lines := nonEmptyLines(output)

	if priority := priorityLines(lines); len(priority) > 0 {
		return capLines(priority, limit)
	}

	var useful []string

	for _, line := range lines {
		if !IsNoiseLine(line) {
			useful = append(useful, truncate(line))
		}
	}

	return capLines(useful, limit)
}

// capLines keeps the first limit lines (none when limit is not positive) and returns
// how many it dropped.
func capLines(lines []string, limit int) (kept []string, dropped int) {
	limit = max(limit, 0)
	if len(lines) <= limit {
		return lines, 0
	}

	return lines[:limit], len(lines) - limit
}

// priorityLines picks every line that names a failure, truncated.
func priorityLines(lines []string) []string {
	var priority []string

	for _, line := range lines {
		if picked, ok := priorityLine(line); ok {
			priority = append(priority, truncate(picked))
		}
	}

	return priority
}

// priorityLine reports whether a line names a failure, and how to show it.
func priorityLine(line string) (string, bool) {
	switch {
	case strings.HasPrefix(line, "--- FAIL:"),
		strings.HasPrefix(line, "FAIL\t"),
		strings.HasPrefix(line, "FAIL "),
		isSourceError(line),
		strings.HasPrefix(line, "FAILED "),
		strings.HasPrefix(line, "Vulnerability #"),
		isTerraformError(line):
		return line, true
	case strings.HasPrefix(line, "diff --git "):
		return diffFile(line), true
	default:
		return "", false
	}
}

// isTerraformError matches a Terraform diagnostic's `Error:` line: bare, inside its
// `│` box, or behind the log prefix terragrunt puts on each line of a unit's stderr.
// Terraform writes it to stderr, after the plan's stdout, so without this rule the
// first lines of a long plan crowd it out of the failure block.
func isTerraformError(line string) bool {
	return strings.HasPrefix(line, "Error: ") || strings.Contains(line, "│ Error: ")
}

// IsNoiseLine reports whether a trimmed output line carries nothing actionable: a bare
// PASS/FAIL, runner decoration, Go test boilerplate, structured-log and timestamp
// lines, tool chatter, diff hunks and govulncheck's explanatory lines.
func IsNoiseLine(line string) bool {
	if line == "" || line == "FAIL" || line == "PASS" {
		return true
	}

	return isRunnerDecoration(line) ||
		isTestBoilerplate(line) ||
		isToolNoise(line) ||
		isDiffLine(line) ||
		isDiffContent(line) ||
		isVulncheckNoise(line)
}

// nonEmptyLines splits data into trimmed, non-empty lines.
func nonEmptyLines(data []byte) []string {
	var lines []string

	for raw := range bytes.SplitSeq(data, []byte("\n")) {
		if s := strings.TrimSpace(string(raw)); s != "" {
			lines = append(lines, s)
		}
	}

	return lines
}

// diffFile returns the b/ path of a "diff --git a/x b/x" header, or the header itself.
func diffFile(line string) string {
	if _, after, ok := strings.Cut(strings.TrimPrefix(line, "diff --git "), " b/"); ok {
		return after
	}

	return line
}

// truncate caps s at summaryWidth characters, marking a cut with "...".
func truncate(s string) string {
	if len(s) > summaryWidth {
		return s[:summaryWidth-ellipsisLen] + "..."
	}

	return s
}

// isRunnerDecoration matches a task runner's own progress glyph lines.
func isRunnerDecoration(line string) bool {
	return strings.HasPrefix(line, "▶ ") ||
		strings.HasPrefix(line, "✓ ") ||
		strings.HasPrefix(line, "✗ ") ||
		strings.HasPrefix(line, "── ")
}

// isTestBoilerplate matches `go test -v` progress and passing-package lines.
func isTestBoilerplate(line string) bool {
	return strings.HasPrefix(line, "=== RUN") ||
		strings.HasPrefix(line, "=== PAUSE") ||
		strings.HasPrefix(line, "=== CONT") ||
		strings.HasPrefix(line, "--- PASS") ||
		strings.Contains(line, "coverage:") ||
		strings.HasPrefix(line, "ok ") ||
		strings.HasPrefix(line, "ok\t")
}

// isToolNoise matches JSON log lines, RFC 3339-stamped lines, redis chatter, table
// rows, help text, pnpm lifecycle lines and echoed shell commands.
func isToolNoise(line string) bool {
	switch {
	case strings.HasPrefix(line, "{\""):
		return true
	case len(line) > minTimestampLineLen && line[timestampYearDash] == '-' &&
		line[timestampMonthDash] == '-' && line[timestampDateSeparator] == 'T':
		return true
	case strings.HasPrefix(line, "redis:"),
		strings.HasPrefix(line, "|"),
		strings.HasPrefix(line, "help:"),
		strings.HasPrefix(line, "ELIFECYCLE"),
		strings.HasPrefix(line, "$ "):
		return true
	}

	return false
}

// isDiffLine matches unified-diff headers (but not a "--- FAIL" test line).
func isDiffLine(line string) bool {
	return strings.HasPrefix(line, "+++ ") ||
		(strings.HasPrefix(line, "--- ") && !strings.HasPrefix(line, "--- FAIL")) ||
		strings.HasPrefix(line, "@@ ") ||
		strings.HasPrefix(line, "index ")
}

// isDiffContent matches a diff's added or removed line.
func isDiffContent(line string) bool {
	if len(line) < minDiffLineLen {
		return false
	}

	if line == "+" || line == "-" {
		return true
	}

	return (line[0] == '+' && line[1] != '+') || (line[0] == '-' && line[1] != '-')
}

// isVulncheckNoise matches govulncheck's trace frames and explanatory lines.
func isVulncheckNoise(line string) bool {
	if len(line) > minPrefixedLineLen && line[0] == '#' && line[1] >= '0' &&
		line[1] <= '9' {
		return true
	}

	for _, prefix := range []string{
		"More info:", "Standard library", "Found in:", "Fixed in:",
		"Example traces found:", "Your code is affected by", "This scan also found",
		"Use '-show",
	} {
		if strings.HasPrefix(line, prefix) {
			return true
		}
	}

	return false
}

// isSourceError matches a "<file>.<go|py|ts|tsx>:<line>" compiler or linter error,
// excluding call traces and diff lines that mention a file.
func isSourceError(line string) bool {
	if isCallTraceOrDiff(strings.TrimSpace(line)) {
		return false
	}

	for _, ext := range []string{".go:", ".py:", ".ts:", ".tsx:"} {
		if _, after, ok := strings.Cut(line, ext); ok && after != "" &&
			after[0] >= '0' && after[0] <= '9' {
			return true
		}
	}

	return false
}

// isCallTraceOrDiff matches diff lines, govulncheck frames and call-trace prose.
func isCallTraceOrDiff(line string) bool {
	if strings.HasPrefix(line, "+") || strings.HasPrefix(line, "-") ||
		strings.HasPrefix(line, "@@") || strings.HasPrefix(line, "diff --git") {
		return true
	}

	if len(line) > minPrefixedLineLen && line[0] == '#' && line[1] >= '0' &&
		line[1] <= '9' {
		return true
	}

	return strings.Contains(line, " calls ") ||
		strings.Contains(line, "which eventually calls")
}
