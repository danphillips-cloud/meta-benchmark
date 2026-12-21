package server

import "testing"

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
