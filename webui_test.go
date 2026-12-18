package webui

import (
	"bytes"
	"io/fs"
	"os"
	"testing"
)

func TestEmbeddedPageAndSuiteMatchTheRepo(t *testing.T) {
	for _, name := range []string{"index.html", "app.js", "style.css"} {
		got, err := fs.ReadFile(Files(), name)
		if err != nil || len(got) == 0 {
			t.Fatalf("%s from Files() = %d bytes, %v", name, len(got), err)
		}
		want, err := os.ReadFile("web/" + name)
		if err != nil || !bytes.Equal(got, want) {
			t.Errorf("%s embedded copy differs from web/ (%v)", name, err)
		}
	}
	want, err := os.ReadFile("golden-prompts.json")
	if err != nil || !bytes.Equal(DefaultSuite(), want) {
		t.Errorf("embedded suite differs from golden-prompts.json (%v)", err)
	}
	// Callers get a copy, so one can't corrupt the embed.
	DefaultSuite()[0] = 'x'
	if !bytes.Equal(DefaultSuite(), want) {
		t.Error("DefaultSuite must return a copy")
	}
}
