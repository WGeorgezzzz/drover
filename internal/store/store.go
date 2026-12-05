package store

import (
	"crypto/rand"
	"database/sql"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"sort"
	"strings"
	"time"
)

type Row map[string]any

func (r Row) S(k string) string {
	if v := r[k]; v != nil {
		return fmt.Sprint(v)
	}
	return ""
}
func (r Row) Pick(keys ...string) Row {
	out := Row{}
	for _, k := range keys {
		if v, ok := r[k]; ok {
			out[k] = v
		}
	}
	return out
}
func Now() string { return time.Now().UTC().Format("2006-01-02T15:04:05.000000000Z") }
func ID() string  { var b [12]byte; rand.Read(b[:]); return hex.EncodeToString(b[:]) }

type Queryer interface {
	Exec(string, ...any) (sql.Result, error)
	Query(string, ...any) (*sql.Rows, error)
	QueryRow(string, ...any) *sql.Row
}
type Store struct {
	DB      *sql.DB
	columns map[string]map[string]bool
}

func New(db *sql.DB) (*Store, error) {
	s := &Store{db, map[string]map[string]bool{}}
	for _, t := range strings.Fields("hosts workspaces schedules tracks sessions session_messages session_queue approvals tasks inbox_items learning_items learning_entries learning_people ablation_studies ablation_arms quota_snapshots") {
		rows, e := List(db, "SELECT name FROM pragma_table_info(?)", t)
		if e != nil {
			return nil, e
		}
		s.columns[t] = map[string]bool{}
		for _, r := range rows {
			s.columns[t][r.S("name")] = true
		}
	}
	return s, nil
}
func List(q Queryer, query string, args ...any) ([]Row, error) {
	rs, e := q.Query(query, args...)
	if e != nil {
		return nil, e
	}
	defer rs.Close()
	cols, e := rs.Columns()
	if e != nil {
		return nil, e
	}
	out := []Row{}
	for rs.Next() {
		r := Row{}
		vals := make([]any, len(cols))
		ptr := make([]any, len(cols))
		for i := range vals {
			ptr[i] = &vals[i]
		}
		if e = rs.Scan(ptr...); e != nil {
			return nil, e
		}
		for i, c := range cols {
			r[c] = vals[i]
		}
		out = append(out, r)
	}
	return out, rs.Err()
}
func Get(q Queryer, t, id string) (Row, error) {
	rs, e := List(q, "SELECT * FROM "+t+" WHERE id=?", id)
	if e != nil {
		return nil, e
	}
	if len(rs) == 0 {
		return nil, sql.ErrNoRows
	}
	return rs[0], nil
}
func (s *Store) Tx(f func(*sql.Tx) error) error {
	tx, e := s.DB.Begin()
	if e != nil {
		return e
	}
	defer tx.Rollback()
	if e = f(tx); e != nil {
		return e
	}
	return tx.Commit()
}

// Write only accepts identifiers known to the embedded schema. Values are bound parameters.
func (s *Store) Write(q Queryer, t, id string, input Row) (Row, error) {
	cols := s.columns[t]
	if cols == nil {
		return nil, fmt.Errorf("unknown resource")
	}
	r := Row{}
	for k, v := range input {
		if !cols[k] && cols[k+"_json"] {
			k += "_json"
		}
		if !cols[k] || k == "id" {
			continue
		}
		if strings.HasSuffix(k, "_json") {
			if _, ok := v.(string); !ok {
				b, e := json.Marshal(v)
				if e != nil {
					return nil, e
				}
				v = string(b)
			} else if !json.Valid([]byte(v.(string))) {
				return nil, fmt.Errorf("invalid JSON for %s", k)
			}
		}
		if strings.HasSuffix(k, "_id") && v == "" && k != "provider_session_id" && k != "source_session_id" {
			v = nil
		}
		r[k] = v
	}
	insert := id == ""
	if insert {
		id = input.S("id")
		if id == "" {
			id = ID()
		}
		r["id"] = id
		for _, k := range []string{"created_at", "occurred_at", "captured_at", "ingested_at"} {
			if cols[k] && r[k] == nil {
				r[k] = Now()
			}
		}
	}
	if cols["updated_at"] {
		r["updated_at"] = Now()
	}
	keys := []string{}
	for k := range r {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	args := []any{}
	parts := []string{}
	for _, k := range keys {
		args = append(args, r[k])
		if insert {
			parts = append(parts, "?")
		} else {
			parts = append(parts, k+"=?")
		}
	}
	var e error
	if insert {
		_, e = q.Exec("INSERT INTO "+t+" ("+strings.Join(keys, ",")+") VALUES ("+strings.Join(parts, ",")+")", args...)
	} else if len(parts) > 0 {
		_, e = q.Exec("UPDATE "+t+" SET "+strings.Join(parts, ",")+" WHERE id=?", append(args, id)...)
	}
	if e != nil {
		return nil, e
	}
	return Get(q, t, id)
}
func (s *Store) Upsert(q Queryer, t string, r Row, skip bool) (Row, error) {
	old, e := Get(q, t, r.S("id"))
	if e == sql.ErrNoRows {
		return s.Write(q, t, "", r)
	}
	if e != nil || skip {
		return old, e
	}
	return s.Write(q, t, r.S("id"), r)
}
