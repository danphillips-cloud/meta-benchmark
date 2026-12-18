// Package webui embeds the committed dashboard files and the
// default suite. It lives at the repo root because //go:embed
// patterns cannot reach ../web from a cmd directory.
package webui

import (
	"embed"
	"io/fs"
)

//go:embed web/index.html web/app.js web/style.css
var embedded embed.FS

//go:embed golden-prompts.json
var goldenPrompts []byte

// Files returns the dashboard files at its root.
func Files() fs.FS {
	sub, err := fs.Sub(embedded, "web")
	if err != nil {
		panic(err)
	}
	return sub
}

// DefaultSuite returns a copy of the embedded
// golden-prompts.json, so an installed binary still finds its
// default suite outside a checkout.
func DefaultSuite() []byte {
	return append([]byte(nil), goldenPrompts...)
}
