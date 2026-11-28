package db_test

import (
	"database/sql"
	"path/filepath"
	"testing"

	"drover-v2/internal/db"
	"drover-v2/internal/store"
)

func TestOpenLegacyDatabasePreservesSessionAndQueue(t *testing.T) {
	path := filepath.Join(t.TempDir(), "legacy.db")
	old, err := sql.Open("sqlite", path)
	if err != nil {
		t.Fatal(err)
	}
	// The session and queue tables predate the workspace and schedule catalog.
	_, err = old.Exec("CREATE TABLE sessions(id TEXT PRIMARY KEY,title TEXT,status TEXT,updated_at TEXT); CREATE TABLE session_queue(id TEXT PRIMARY KEY,session_id TEXT,status TEXT,position INTEGER); INSERT INTO sessions VALUES('legacy','existing','idle','2025'); INSERT INTO session_queue VALUES('pending','legacy','pending',1)")
	if err != nil {
		t.Fatal(err)
	}
	if err = old.Close(); err != nil {
		t.Fatal(err)
	}
	for range 2 {
		d, err := db.Open(path)
		if err != nil {
			t.Fatal(err)
		}
		for _, item := range []struct{ table, id, field, want string }{{"sessions", "legacy", "title", "existing"}, {"session_queue", "pending", "status", "pending"}} {
			got, e := store.Get(d, item.table, item.id)
			if e != nil || got.S(item.field) != item.want {
				t.Fatal(item, got, e)
			}
		}
		for _, table := range []string{"workspaces", "schedules"} {
			var count int
			if err = d.QueryRow("SELECT count(*) FROM " + table).Scan(&count); err != nil || count != 0 {
				t.Fatal(table, count, err)
			}
		}
		if err = d.Close(); err != nil {
			t.Fatal(err)
		}
	}
}
