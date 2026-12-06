package api

import (
	"database/sql"
	"drover-v2/internal/store"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"sort"
	"strconv"
	"strings"
)

func (s *Server) loadLearnCategories() ([]Row, error) {
	ensureDefaultLearnCategories(s.S.DB)
	catRows, err := store.List(s.S.DB, "SELECT slug, label, description, tone, sort_order, managed_by, created_at, updated_at FROM learning_categories ORDER BY sort_order ASC, slug ASC")
	if err != nil {
		return nil, err
	}

	type catAgg struct {
		slug          string
		label         string
		description   string
		tone          string
		sortOrder     int
		managedBy     string
		activeBlocks  int
		totalBlocks   int
		learnedBlocks int
		entryCount    int
		gapCounts     map[string]int
		persisted     bool
	}
	bySlug := map[string]*catAgg{}
	getAgg := func(slug string) *catAgg {
		slug = validLearnCategory(slug)
		a := bySlug[slug]
		if a == nil {
			a = &catAgg{
				slug:      slug,
				label:     slug,
				tone:      validCategoryTone("", slug),
				sortOrder: 90,
				managedBy: "ai",
				gapCounts: map[string]int{},
			}
			for _, d := range defaultLearnCategories {
				if d.slug == slug {
					a.label = d.label
					a.description = d.description
					a.tone = d.tone
					a.sortOrder = d.sortOrder
					a.managedBy = "seed"
					break
				}
			}
			bySlug[slug] = a
		}
		return a
	}

	for _, r := range catRows {
		slug := validLearnCategory(r.S("slug"))
		a := getAgg(slug)
		a.persisted = true
		if lbl := strings.TrimSpace(r.S("label")); lbl != "" {
			a.label = lbl
		}
		a.description = strings.TrimSpace(r.S("description"))
		a.tone = validCategoryTone(r.S("tone"), slug)
		if so, err := strconv.Atoi(strings.TrimSpace(r.S("sort_order"))); err == nil {
			a.sortOrder = so
		}
		if mb := strings.TrimSpace(r.S("managed_by")); mb != "" {
			a.managedBy = mb
		}
	}

	if blkRows, err := store.List(s.S.DB, "SELECT category, status, gap_focus, count(*) AS cnt FROM learning_items GROUP BY category, status, gap_focus"); err == nil {
		for _, br := range blkRows {
			cat := validLearnCategory(br.S("category"))
			st := br.S("status")
			gf := strings.TrimSpace(br.S("gap_focus"))
			cnt, _ := strconv.Atoi(br.S("cnt"))
			a := getAgg(cat)
			if st != "archived" {
				a.totalBlocks += cnt
			}
			if st == "to_learn" || st == "learning" {
				a.activeBlocks += cnt
				if gf != "" {
					a.gapCounts[gf] += cnt
				}
			} else if st == "learned" {
				a.learnedBlocks += cnt
			}
		}
	}

	if entRows, err := store.List(s.S.DB, `
		SELECT li.category, count(*) AS cnt
		FROM learning_entries e
		JOIN learning_items li ON li.id = e.block_id
		WHERE e.review_status = 'accepted' AND li.status != 'archived'
		GROUP BY li.category
	`); err == nil {
		for _, er := range entRows {
			cat := validLearnCategory(er.S("category"))
			cnt, _ := strconv.Atoi(er.S("cnt"))
			getAgg(cat).entryCount += cnt
		}
	}

	out := make([]Row, 0, len(bySlug))
	for _, a := range bySlug {
		type gfItem struct {
			name  string
			count int
		}
		gfs := make([]gfItem, 0, len(a.gapCounts))
		for k, v := range a.gapCounts {
			gfs = append(gfs, gfItem{name: k, count: v})
		}
		sort.Slice(gfs, func(i, j int) bool {
			if gfs[i].count != gfs[j].count {
				return gfs[i].count > gfs[j].count
			}
			return gfs[i].name < gfs[j].name
		})
		gfRows := make([]Row, 0, len(gfs))
		for _, g := range gfs {
			gfRows = append(gfRows, Row{"name": g.name, "count": g.count})
		}
		out = append(out, Row{
			"slug":           a.slug,
			"label":          a.label,
			"description":    a.description,
			"tone":           a.tone,
			"sort_order":     a.sortOrder,
			"managed_by":     a.managedBy,
			"active_blocks":  a.activeBlocks,
			"total_blocks":   a.totalBlocks,
			"learned_blocks": a.learnedBlocks,
			"entry_count":    a.entryCount,
			"gap_focuses":    gfRows,
		})
	}
	sort.Slice(out, func(i, j int) bool {
		si, _ := out[i]["sort_order"].(int)
		sj, _ := out[j]["sort_order"].(int)
		if si != sj {
			return si < sj
		}
		ai, _ := out[i]["active_blocks"].(int)
		aj, _ := out[j]["active_blocks"].(int)
		if ai != aj {
			return ai > aj
		}
		return out[i].S("slug") < out[j].S("slug")
	})
	return out, nil
}

func (s *Server) learnCategoriesList(r *http.Request, b Row) (any, error) {
	cats, err := s.loadLearnCategories()
	if err != nil {
		return nil, err
	}
	return Row{"categories": cats}, nil
}

func (s *Server) learnCategoriesUpsert(r *http.Request, b Row) (any, error) {
	rawSlug := strings.TrimSpace(b.S("slug"))
	if rawSlug == "" {
		return nil, errors.New("missing slug")
	}
	slug := validLearnCategory(rawSlug)
	label := strings.TrimSpace(b.S("label"))
	if label == "" {
		label = slug
	}
	desc := strings.TrimSpace(b.S("description"))
	hasDesc := false
	if _, ok := b["description"]; ok {
		hasDesc = true
	}
	tone := validCategoryTone(b.S("tone"), slug)
	hasTone := strings.TrimSpace(b.S("tone")) != ""
	managedBy := strings.TrimSpace(b.S("managed_by"))
	hasManagedBy := managedBy != ""
	if !hasManagedBy {
		managedBy = "user"
	}
	sortOrder := 80
	hasSort := false
	if so, ok := b["sort_order"]; ok {
		if parsed, err := strconv.Atoi(strings.TrimSpace(fmt.Sprint(so))); err == nil {
			sortOrder = parsed
			hasSort = true
		}
	}
	ifNotExists := b["if_not_exists"] == true
	now := store.Now()

	var result Row
	err := s.S.Tx(func(tx *sql.Tx) error {
		if ifNotExists {
			_, err := tx.Exec(
				`INSERT INTO learning_categories (slug, label, description, tone, sort_order, managed_by, created_at, updated_at)
				 VALUES (?, ?, ?, ?, ?, ?, ?, ?)
				 ON CONFLICT(slug) DO NOTHING`,
				slug, label, desc, tone, sortOrder, managedBy, now, now,
			)
			if err != nil {
				return err
			}
		} else {
			updates := []string{"label=excluded.label", "updated_at=excluded.updated_at"}
			if hasDesc {
				updates = append(updates, "description=excluded.description")
			}
			if hasTone {
				updates = append(updates, "tone=excluded.tone")
			}
			if hasSort {
				updates = append(updates, "sort_order=excluded.sort_order")
			}
			if hasManagedBy {
				updates = append(updates, "managed_by=excluded.managed_by")
			}
			stmt := fmt.Sprintf(
				`INSERT INTO learning_categories (slug, label, description, tone, sort_order, managed_by, created_at, updated_at)
				 VALUES (?, ?, ?, ?, ?, ?, ?, ?)
				 ON CONFLICT(slug) DO UPDATE SET %s`,
				strings.Join(updates, ", "),
			)
			if _, err := tx.Exec(stmt, slug, label, desc, tone, sortOrder, managedBy, now, now); err != nil {
				return err
			}
		}
		rows, err := store.List(tx, "SELECT * FROM learning_categories WHERE slug=?", slug)
		if err != nil {
			return err
		}
		if len(rows) == 0 {
			return sql.ErrNoRows
		}
		result = rows[0]
		return nil
	})
	if err != nil {
		return nil, err
	}
	s.H.Event("learn.updated", Row{"category": slug})
	return result, nil
}

func (s *Server) learnCategoriesDelete(r *http.Request, b Row) (any, error) {
	slug := validLearnCategory(r.PathValue("slug"))
	reassignTo := strings.TrimSpace(r.URL.Query().Get("reassign_to"))
	if reassignTo == "" && b != nil {
		reassignTo = strings.TrimSpace(b.S("reassign_to"))
	}
	var moved int64
	err := s.S.Tx(func(tx *sql.Tx) error {
		var blkCnt int
		if err := tx.QueryRow("SELECT count(*) FROM learning_items WHERE category=?", slug).Scan(&blkCnt); err != nil {
			return err
		}
		if blkCnt > 0 {
			if reassignTo == "" {
				return fmt.Errorf("category %s still has %d blocks; specify reassign_to or merge first", slug, blkCnt)
			}
			target := validLearnCategory(reassignTo)
			if target == slug {
				return errors.New("reassign_to must differ from deleted category")
			}
			ensureLearnCategoryTx(tx, target, nil)
			res, err := tx.Exec("UPDATE learning_items SET category=?, updated_at=? WHERE category=?", target, store.Now(), slug)
			if err != nil {
				return err
			}
			moved, _ = res.RowsAffected()
		}
		res, err := tx.Exec("DELETE FROM learning_categories WHERE slug=?", slug)
		if err != nil {
			return err
		}
		n, _ := res.RowsAffected()
		if n == 0 && moved == 0 {
			return sql.ErrNoRows
		}
		return nil
	})
	if err != nil {
		return nil, err
	}
	s.H.Event("learn.updated", Row{"deleted_category": slug, "moved_blocks": moved})
	return Row{"slug": slug, "moved_blocks": moved}, nil
}

func (s *Server) learnCategoriesMerge(r *http.Request, b Row) (any, error) {
	fromSlug := strings.TrimSpace(b.S("from_slug"))
	toSlug := strings.TrimSpace(b.S("to_slug"))
	if fromSlug == "" || toSlug == "" {
		return nil, errors.New("missing from_slug or to_slug")
	}
	fromSlug = validLearnCategory(fromSlug)
	toSlug = validLearnCategory(toSlug)
	if fromSlug == toSlug {
		return nil, errors.New("from_slug and to_slug must differ")
	}
	var moved int64
	err := s.S.Tx(func(tx *sql.Tx) error {
		ensureLearnCategoryTx(tx, toSlug, nil)
		res, err := tx.Exec("UPDATE learning_items SET category=?, updated_at=? WHERE category=?", toSlug, store.Now(), fromSlug)
		if err != nil {
			return err
		}
		moved, _ = res.RowsAffected()
		_, err = tx.Exec("DELETE FROM learning_categories WHERE slug=?", fromSlug)
		return err
	})
	if err != nil {
		return nil, err
	}
	s.H.Event("learn.updated", Row{"merged_category": fromSlug, "to_category": toSlug, "moved_blocks": moved})
	return Row{"from_slug": fromSlug, "to_slug": toSlug, "moved_blocks": moved}, nil
}

func (s *Server) learnBlocksMerge(r *http.Request, b Row) (any, error) {
	srcID := strings.TrimSpace(b.S("source_block_id"))
	dstID := strings.TrimSpace(b.S("target_block_id"))
	if srcID == "" || dstID == "" {
		return nil, errors.New("missing source_block_id or target_block_id")
	}
	if srcID == dstID {
		return nil, errors.New("source_block_id and target_block_id must differ")
	}
	var movedEntries int64
	err := s.S.Tx(func(tx *sql.Tx) error {
		src, err := store.Get(tx, "learning_items", srcID)
		if err != nil {
			return fmt.Errorf("source block not found: %w", err)
		}
		dst, err := store.Get(tx, "learning_items", dstID)
		if err != nil {
			return fmt.Errorf("target block not found: %w", err)
		}
		res, err := tx.Exec("UPDATE learning_entries SET block_id=?, updated_at=? WHERE block_id=?", dstID, store.Now(), srcID)
		if err != nil {
			return err
		}
		movedEntries, _ = res.RowsAffected()

		// Merge unique tags and preserve latest occurred_at
		tagSet := map[string]bool{}
		mergedTags := []string{}
		for _, t := range append(parseStringSlice(dst.S("tags_json")), parseStringSlice(src.S("tags_json"))...) {
			if !tagSet[t] {
				tagSet[t] = true
				mergedTags = append(mergedTags, t)
			}
		}
		if len(mergedTags) > 8 {
			mergedTags = mergedTags[:8]
		}
		tagsBytes, _ := json.Marshal(mergedTags)
		nextOcc := dst.S("occurred_at")
		if src.S("occurred_at") > nextOcc {
			nextOcc = src.S("occurred_at")
		}
		if _, err := tx.Exec(
			"UPDATE learning_items SET tags_json=?, occurred_at=?, updated_at=? WHERE id=?",
			string(tagsBytes), nextOcc, store.Now(), dstID,
		); err != nil {
			return err
		}
		_, err = tx.Exec("DELETE FROM learning_items WHERE id=?", srcID)
		return err
	})
	if err != nil {
		return nil, err
	}
	s.H.Event("learn.updated", Row{"merged_block_id": srcID, "target_block_id": dstID, "moved_entries": movedEntries})
	return Row{"source_block_id": srcID, "target_block_id": dstID, "moved_entries": movedEntries}, nil
}
