package api

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestResolvePaseoCwd(t *testing.T) {
	root := t.TempDir()
	must := func(err error) {
		if err != nil {
			t.Fatal(err)
		}
	}
	must(os.MkdirAll(filepath.Join(root, "docs", "sub"), 0o755))
	must(os.WriteFile(filepath.Join(root, "docs", "REPORT.md"), []byte("x"), 0o644))
	other := t.TempDir()

	cases := []struct {
		raw, want string
		noted     bool
	}{
		{"", root, false},
		{root, root, false},
		{other, other, false},
		{`D:\embodied`, root, true},
		{`d:\embodied\docs\sub`, filepath.Join(root, "docs", "sub"), true},
		{`D:/embodied/docs`, filepath.Join(root, "docs"), true},
		{`D:\embodied\docs\REPORT.md`, filepath.Join(root, "docs"), true},
		{`D:\embodied\20261127_T-0021-missing\x`, root, true},
		{`"D:\embodied\docs"`, filepath.Join(root, "docs"), true},
		{`C:\Users\someone\proj`, root, true},
		{"docs/sub", filepath.Join(root, "docs", "sub"), true},
		{filepath.Join(root, "docs", "nope", "deeper"), filepath.Join(root, "docs"), true},
		{"/definitely/not/here/xyz", root, true},
	}
	for _, c := range cases {
		got, note := resolvePaseoCwd(c.raw, root)
		if got != c.want {
			t.Errorf("resolvePaseoCwd(%q) = %q, want %q (note %q)", c.raw, got, c.want, note)
		}
		if (note != "") != c.noted {
			t.Errorf("resolvePaseoCwd(%q) note = %q, want noted=%v", c.raw, note, c.noted)
		}
		if strings.Contains(got, `\`) {
			t.Errorf("resolvePaseoCwd(%q) leaked a backslash: %q", c.raw, got)
		}
	}
}
