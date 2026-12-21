package server

import (
	"os"
	"path/filepath"
	"testing"
)

// A long-lived server that has opened many runs mustn't keep
// them all. The bound is the point of the cache, so it's worth
// asserting directly rather than only through stamp checks.
func TestLRUStaysBoundedAndEvictsLeastRecent(t *testing.T) {
	c := newLRU[string, int](3)
	for i, k := range []string{"a", "b", "c"} {
		c.put(k, i)
	}
	if _, ok := c.get("a"); !ok {
		t.Fatal("a should still be cached")
	}
	c.put("d", 3)
	if len(c.items) != 3 {
		t.Fatalf("cache holds %d entries, want 3", len(c.items))
	}
	if _, ok := c.get("b"); ok {
		t.Error("b was least recent and should have gone")
	}
	for _, k := range []string{"a", "c", "d"} {
		if _, ok := c.get(k); !ok {
			t.Errorf("%s should still be cached", k)
		}
	}
	c.put("d", 9)
	if len(c.items) != 3 {
		t.Errorf("rewriting a key grew the cache to %d", len(c.items))
	}
	if v, _ := c.get("d"); v != 9 {
		t.Errorf("d = %d, want the new value", v)
	}
	c.delete("d")
	c.delete("d")
	if len(c.items) != 2 || len(c.order) != 2 {
		t.Errorf("after delete, %d items and %d ordered keys", len(c.items), len(c.order))
	}
}

func TestIndexCacheSeesAppendsAndDeletes(t *testing.T) {
	dir := t.TempDir()
	t.Setenv("MUSE_SESSIONS_DIR", t.TempDir())
	srv := New(Config{DataDir: dir, WebFS: testWebFS()})
	line := func(id string) string {
		return `{"run_id":"` + id + `","at":"2026-01-01T00:00:00+00:00","prompt":"p","reply":"r","model":"m","provider":"meta","status":"completed","wall_ms":1,"calls":[]}` + "\n"
	}
	index := filepath.Join(dir, "index.jsonl")
	writeFile(t, index, line("run-a"))
	if got := len(srv.ReadLogs("")["sessions"].([]any)); got != 1 {
		t.Fatalf("sessions = %d, want 1", got)
	}
	f, err := os.OpenFile(index, os.O_APPEND|os.O_WRONLY, 0o644)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := f.WriteString(line("run-b")); err != nil {
		t.Fatal(err)
	}
	_ = f.Close()
	if got := len(srv.ReadLogs("")["sessions"].([]any)); got != 2 {
		t.Fatalf("append hid behind the cache, sessions = %d", got)
	}
	if ok, reason := srv.DeleteRun("run-b"); !ok {
		t.Fatalf("delete: %s", reason)
	}
	if got := len(srv.ReadLogs("")["sessions"].([]any)); got != 1 {
		t.Fatalf("delete hid behind the cache, sessions = %d", got)
	}
	// A vanished index reads as empty rather than as history.
	if err := os.Remove(index); err != nil {
		t.Fatal(err)
	}
	if got := len(srv.ReadLogs("")["sessions"].([]any)); got != 0 {
		t.Fatalf("sessions = %d after the index went away", got)
	}
}

func TestIndexCacheIsNotMutatedByStatusFixes(t *testing.T) {
	dir := t.TempDir()
	t.Setenv("MUSE_SESSIONS_DIR", t.TempDir())
	srv := New(Config{DataDir: dir, WebFS: testWebFS()})
	// An unrecorded retro turn displays as unknown. That fix
	// clones the run, so the cached record must keep saying
	// completed or a later repair could never show through.
	writeFile(t, filepath.Join(dir, "index.jsonl"),
		`{"run_id":"run-r","at":"2026-01-01T00:00:00+00:00","prompt":"p","reply":"r","model":"m","provider":"muse-retro","status":"completed","wall_ms":1,"calls":[]}`+"\n")
	for i := 0; i < 3; i++ {
		if got := srv.ReadLogs("")["status"]; got != "unknown" {
			t.Fatalf("read %d status = %v", i, got)
		}
	}
	if got := srv.parsedIndex()[0]["status"]; got != "completed" {
		t.Errorf("cached record mutated to %v", got)
	}
}
