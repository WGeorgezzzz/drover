package db

import (
	"database/sql"
	"drover-v2/schema"
	"fmt"
	_ "modernc.org/sqlite"
)

func Open(path string) (*sql.DB, error) {
	d, e := sql.Open("sqlite", path)
	if e != nil {
		return nil, e
	}
	d.SetMaxOpenConns(1)
	if _, e = d.Exec("PRAGMA busy_timeout=5000; PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON;" + schema.DDL); e != nil {
		d.Close()
		return nil, fmt.Errorf("initialize sqlite: %w", e)
	}
	for _, mig := range [][3]string{
		{"tracks", "meta_json", "TEXT NOT NULL DEFAULT '{}'"},
		{"tasks", "meta_json", "TEXT NOT NULL DEFAULT '{}'"},
		{"inbox_items", "kind", "TEXT NOT NULL DEFAULT 'note'"},
		{"inbox_items", "priority", "TEXT NOT NULL DEFAULT 'P2'"},
		{"inbox_items", "ai_organized", "INTEGER NOT NULL DEFAULT 0"},
		{"inbox_items", "tags_json", "TEXT NOT NULL DEFAULT '[]'"},
		{"inbox_items", "meta_json", "TEXT NOT NULL DEFAULT '{}'"},
	} {
		var exists int
		if err := d.QueryRow("SELECT COUNT(*) FROM pragma_table_info(?) WHERE name=?", mig[0], mig[1]).Scan(&exists); err == nil && exists == 0 {
			if _, err = d.Exec("ALTER TABLE " + mig[0] + " ADD COLUMN " + mig[1] + " " + mig[2]); err != nil {
				d.Close()
				return nil, fmt.Errorf("migrate %s.%s: %w", mig[0], mig[1], err)
			}
		}
	}
	_, _ = d.Exec("CREATE INDEX IF NOT EXISTS idx_inbox_ai_prio ON inbox_items(ai_organized, triage_status, occurred_at DESC)")
	return d, nil
}
