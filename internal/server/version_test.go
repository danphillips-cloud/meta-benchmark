package server

import (
	"os"
	"regexp"
	"strconv"
	"testing"
)

// AGENTS.md says bump both servers together, or one launcher
// stops restarting the other's stale server. Nothing else ties
// the constants, since the UI tests derive from Version itself.
func TestVersionMatchesPython(t *testing.T) {
	src, err := os.ReadFile("../../lib/server.py")
	if err != nil {
		t.Fatal(err)
	}
	m := regexp.MustCompile(`(?m)^VERSION = (\d+)$`).FindSubmatch(src)
	if m == nil {
		t.Fatal("no VERSION assignment in lib/server.py")
	}
	python, err := strconv.Atoi(string(m[1]))
	if err != nil || python != Version {
		t.Errorf("Python VERSION %q, Go Version %d. Bump both together", m[1], Version)
	}
}
