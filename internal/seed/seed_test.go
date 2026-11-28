package seed

import (
	"drover-v2/internal/db"
	"drover-v2/internal/store"
	"path/filepath"
	"testing"
)

func TestSeedAndFTS(t *testing.T) {
	d, e := db.Open(filepath.Join(t.TempDir(), "data.db"))
	if e != nil {
		t.Fatal(e)
	}
	defer d.Close()
	s, e := store.New(d)
	if e != nil {
		t.Fatal(e)
	}
	for range 2 {
		if e = Load(s); e != nil {
			t.Fatal(e)
		}
	}
	var n int
	for query, want := range map[string]int{"select count(*) from inbox_fts where inbox_fts match 'Paseo'": 1, "select count(*) from ablation_arms": 11, "pragma foreign_keys": 1} {
		if e = d.QueryRow(query).Scan(&n); e != nil || n != want {
			t.Fatal(query, n, e)
		}
	}
}
