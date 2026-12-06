package api

import (
	"crypto/sha1"
	"database/sql"
	"drover-v2/internal/store"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"sort"
	"strconv"
	"strings"
	"time"
)

type learnMention struct {
	Sender    string `json:"sender"`
	Channel   string `json:"channel,omitempty"`
	Source    string `json:"source,omitempty"`
	Platform  string `json:"platform,omitempty"`
	ChatID    string `json:"chat_id,omitempty"`
	MessageID string `json:"message_id,omitempty"`
	SharedAt  string `json:"shared_at,omitempty"`
	Comment   string `json:"comment,omitempty"`
}

type personAliasIndex struct {
	aliasToCanon map[string]string
	rows         []Row
}

func loadPersonAliasIndex(q store.Queryer) personAliasIndex {
	rows, err := store.List(q, "SELECT * FROM learning_people ORDER BY sort_order ASC, name ASC")
	if err != nil {
		return personAliasIndex{aliasToCanon: map[string]string{}}
	}
	idx := personAliasIndex{
		aliasToCanon: map[string]string{},
		rows:         rows,
	}
	for _, r := range rows {
		canon := strings.TrimSpace(r.S("name"))
		if canon == "" {
			continue
		}
		idx.aliasToCanon[strings.ToLower(canon)] = canon
		for _, a := range parseStringSlice(r.S("aliases_json")) {
			al := strings.ToLower(strings.TrimSpace(a))
			if al != "" {
				idx.aliasToCanon[al] = canon
			}
		}
	}
	return idx
}

func (p personAliasIndex) normalize(raw string) string {
	s := strings.TrimSpace(raw)
	if s == "" {
		return ""
	}
	low := strings.ToLower(s)
	if canon, ok := p.aliasToCanon[low]; ok {
		return canon
	}
	// Match prefix like "叶雷 哈工大 上海创智学院" -> "叶雷"
	for alias, canon := range p.aliasToCanon {
		if len([]rune(alias)) >= 2 && strings.HasPrefix(low, alias+" ") {
			return canon
		}
	}
	return s
}

func splitSenderTokens(raw string, idx personAliasIndex) []string {
	raw = strings.TrimSpace(raw)
	if raw == "" {
		return nil
	}
	repl := strings.NewReplacer(" / ", "|", "/", "|", "、", "|", ",", "|", "，", "|")
	parts := strings.Split(repl.Replace(raw), "|")
	seen := map[string]bool{}
	out := []string{}
	for _, part := range parts {
		n := idx.normalize(part)
		if n == "" || seen[n] {
			continue
		}
		seen[n] = true
		out = append(out, n)
	}
	return out
}

func parseStringSlice(raw any) []string {
	switch v := raw.(type) {
	case []string:
		return v
	case []any:
		out := make([]string, 0, len(v))
		for _, x := range v {
			if s := strings.TrimSpace(fmt.Sprint(x)); s != "" {
				out = append(out, s)
			}
		}
		return out
	case string:
		s := strings.TrimSpace(v)
		if s == "" || !strings.HasPrefix(s, "[") {
			return nil
		}
		var arr []string
		if json.Unmarshal([]byte(s), &arr) == nil {
			out := make([]string, 0, len(arr))
			for _, x := range arr {
				if t := strings.TrimSpace(x); t != "" {
					out = append(out, t)
				}
			}
			return out
		}
	}
	return nil
}

func parseMentions(raw any) []learnMention {
	switch v := raw.(type) {
	case string:
		s := strings.TrimSpace(v)
		if s == "" || !strings.HasPrefix(s, "[") {
			return nil
		}
		var out []learnMention
		if json.Unmarshal([]byte(s), &out) == nil {
			return out
		}
	case []any:
		b, err := json.Marshal(v)
		if err != nil {
			return nil
		}
		var out []learnMention
		if json.Unmarshal(b, &out) == nil {
			return out
		}
	}
	return nil
}

func mentionDedupKey(m learnMention) string {
	plat := strings.ToLower(strings.TrimSpace(value(m.Platform, m.Source)))
	chatID := strings.TrimSpace(m.ChatID)
	msgID := strings.TrimSpace(m.MessageID)
	if msgID != "" {
		// Stable event identity: platform + chat + upstream message id
		return "msg:" + plat + "|" + chatID + "|" + msgID
	}
	// Legacy fallback when message_id is unavailable: include full timestamp & comment hash
	// so two distinct comments by the same person in the same minute never collide.
	h := sha1.Sum([]byte(strings.TrimSpace(m.Comment)))
	return "fb:" + plat + "|" + strings.TrimSpace(m.Sender) + "|" + strings.TrimSpace(m.Channel) + "|" + strings.TrimSpace(m.SharedAt) + "|" + hex.EncodeToString(h[:6])
}

func mergeMentions(existing, incoming []learnMention, idx personAliasIndex) []learnMention {
	byKey := map[string]int{}
	out := make([]learnMention, 0, len(existing)+len(incoming))
	add := func(m learnMention) {
		m.Sender = idx.normalize(m.Sender)
		m.Channel = strings.TrimSpace(m.Channel)
		m.Source = strings.TrimSpace(m.Source)
		m.Platform = strings.TrimSpace(value(m.Platform, m.Source))
		m.ChatID = strings.TrimSpace(m.ChatID)
		m.MessageID = strings.TrimSpace(m.MessageID)
		m.SharedAt = strings.TrimSpace(m.SharedAt)
		m.Comment = strings.TrimSpace(m.Comment)
		if m.Sender == "" && m.Channel == "" && m.MessageID == "" {
			return
		}
		k := mentionDedupKey(m)
		if pos, ok := byKey[k]; ok {
			if len(m.Comment) > len(out[pos].Comment) {
				out[pos].Comment = m.Comment
			}
			if m.SharedAt > out[pos].SharedAt {
				out[pos].SharedAt = m.SharedAt
			}
			if out[pos].Sender == "" && m.Sender != "" {
				out[pos].Sender = m.Sender
			}
			if out[pos].Channel == "" && m.Channel != "" {
				out[pos].Channel = m.Channel
			}
			return
		}
		byKey[k] = len(out)
		out = append(out, m)
	}
	for _, m := range existing {
		add(m)
	}
	for _, m := range incoming {
		add(m)
	}
	sort.SliceStable(out, func(i, j int) bool {
		return out[i].SharedAt > out[j].SharedAt
	})
	return out
}

func entryContributors(entry Row, idx personAliasIndex) []string {
	seen := map[string]bool{}
	out := []string{}
	add := func(raw string) {
		for _, n := range splitSenderTokens(raw, idx) {
			if !seen[n] {
				seen[n] = true
				out = append(out, n)
			}
		}
	}
	add(entry.S("sender"))
	for _, m := range parseMentions(entry.S("mentions_json")) {
		add(m.Sender)
	}
	return out
}

func isPlaceholderPerson(name string) bool {
	if name == "" {
		return true
	}
	bad := []string{"未知", "本地学习文档", "用户指定", "群内精选", "群内高频", "运控群", "JEPA群精选", "技术群", "团队分享"}
	for _, b := range bad {
		if name == b {
			return true
		}
	}
	if strings.TrimSpace(strings.ReplaceAll(name, "\u3000", "")) == "" {
		return true
	}
	return false
}

func validReviewStatus(s string) string {
	switch strings.ToLower(strings.TrimSpace(s)) {
	case "pending", "accepted", "needs_review", "rejected":
		return strings.ToLower(strings.TrimSpace(s))
	default:
		return "pending"
	}
}

var defaultLearnCategories = []struct {
	slug        string
	label       string
	description string
	tone        string
	sortOrder   int
}{
	{"foundation", "基础与数学", "数学、优化理论、生成模型与基础方法", "purple", 10},
	{"rl", "强化学习", "RL、MBRL、BPTT 与训推对齐", "blue", 20},
	{"control", "运控与硬件", "WBC 全身控制、灵巧手、仿真与硬件工程", "green", 30},
	{"emerging", "新兴前沿", "世界模型 JEPA/WAM、Agentic、评测与新方向", "amber", 40},
	{"tool", "工具与避坑", "多机 Infra、效率工具、复现审计与工程规范", "teal", 50},
}

var validCategoryTones = map[string]bool{
	"purple": true,
	"blue":   true,
	"green":  true,
	"amber":  true,
	"teal":   true,
	"rose":   true,
	"indigo": true,
	"slate":  true,
}

var toneCycle = []string{"blue", "green", "amber", "purple", "teal", "rose", "indigo", "slate"}

func validCategoryTone(s, seedSlug string) string {
	t := strings.ToLower(strings.TrimSpace(s))
	if validCategoryTones[t] {
		return t
	}
	if seedSlug != "" {
		sum := sha1.Sum([]byte(seedSlug))
		return toneCycle[int(sum[0])%len(toneCycle)]
	}
	return "blue"
}

func validLearnCategory(s string) string {
	raw := strings.ToLower(strings.TrimSpace(s))
	if raw == "" {
		return "emerging"
	}
	var b strings.Builder
	prevSep := false
	for _, r := range raw {
		if (r >= 'a' && r <= 'z') || (r >= '0' && r <= '9') {
			b.WriteRune(r)
			prevSep = false
		} else if (r == '_' || r == '-' || r == ' ' || r == '/') && b.Len() > 0 && !prevSep {
			b.WriteByte('_')
			prevSep = true
		}
		if b.Len() >= 32 {
			break
		}
	}
	slug := strings.Trim(b.String(), "_-")
	if slug == "" {
		return "emerging"
	}
	return slug
}

func ensureDefaultLearnCategories(db *sql.DB) {
	var cnt int
	if err := db.QueryRow("SELECT count(*) FROM learning_categories").Scan(&cnt); err != nil || cnt > 0 {
		return
	}
	now := store.Now()
	for _, c := range defaultLearnCategories {
		_, _ = db.Exec(
			`INSERT OR IGNORE INTO learning_categories (slug, label, description, tone, sort_order, managed_by, created_at, updated_at)
			 VALUES (?, ?, ?, ?, ?, 'seed', ?, ?)`,
			c.slug, c.label, c.description, c.tone, c.sortOrder, now, now,
		)
	}
}

func ensureLearnCategoryTx(tx *sql.Tx, slug string, spec Row) {
	slug = validLearnCategory(slug)
	var exists string
	if tx.QueryRow("SELECT slug FROM learning_categories WHERE slug=?", slug).Scan(&exists) == nil && exists != "" {
		return
	}
	label := strings.TrimSpace(spec.S("label"))
	desc := strings.TrimSpace(spec.S("description"))
	tone := validCategoryTone(spec.S("tone"), slug)
	managedBy := strings.TrimSpace(spec.S("managed_by"))
	if managedBy == "" {
		managedBy = "ai"
	}
	sortOrder := 80
	if so, err := strconv.Atoi(strings.TrimSpace(spec.S("sort_order"))); err == nil && so > 0 {
		sortOrder = so
	}
	if label == "" {
		for _, d := range defaultLearnCategories {
			if d.slug == slug {
				label = d.label
				if desc == "" {
					desc = d.description
				}
				tone = d.tone
				sortOrder = d.sortOrder
				managedBy = "seed"
				break
			}
		}
	}
	if label == "" {
		label = slug
	}
	now := store.Now()
	_, _ = tx.Exec(
		`INSERT OR IGNORE INTO learning_categories (slug, label, description, tone, sort_order, managed_by, created_at, updated_at)
		 VALUES (?, ?, ?, ?, ?, ?, ?, ?)`,
		slug, label, desc, tone, sortOrder, managedBy, now, now,
	)
}

func validLearnPriority(s string) string {
	switch strings.ToUpper(strings.TrimSpace(s)) {
	case "P0", "P1", "P2":
		return strings.ToUpper(strings.TrimSpace(s))
	default:
		return "P1"
	}
}

func (s *Server) learnRoutes() {
	ensureDefaultLearnCategories(s.S.DB)
	s.route("GET "+prefix+"/learn", s.learnBlocksList)
	s.route("GET "+prefix+"/learn/catalog", s.learnCatalog)
	s.route("GET "+prefix+"/learn/categories", s.learnCategoriesList)
	s.route("PUT "+prefix+"/learn/categories", s.learnCategoriesUpsert)
	s.route("POST "+prefix+"/learn/categories/merge", s.learnCategoriesMerge)
	s.route("DELETE "+prefix+"/learn/categories/{slug}", s.learnCategoriesDelete)
	s.route("POST "+prefix+"/learn/blocks/merge", s.learnBlocksMerge)
	s.route("GET "+prefix+"/learn/entries", s.learnEntriesList)
	s.route("POST "+prefix+"/learn/entries/ingest", s.learnEntriesIngest)
	s.route("PATCH "+prefix+"/learn/entries/{id}", s.learnEntryPatch)
	s.route("POST "+prefix+"/learn/entries/{id}/split", s.learnEntrySplit)
	s.route("DELETE "+prefix+"/learn/entries/{id}", s.learnEntryDelete)
	s.route("GET "+prefix+"/learn/people", s.learnPeopleList)
	s.route("PUT "+prefix+"/learn/people", s.learnPeopleUpsert)
	s.route("DELETE "+prefix+"/learn/people/{id}", s.learnPeopleDelete)
	s.route("POST "+prefix+"/learn/ingest", s.learnIngest)
	s.route("GET "+prefix+"/learn/{id}", s.learnBlockDetail)
	s.route("POST "+prefix+"/learn", func(r *http.Request, b Row) (any, error) {
		v := b.Pick("source", "source_key", "category", "gap_focus", "status", "priority", "title", "summary", "notes", "url", "channel", "sender", "tags_json", "meta_json", "occurred_at")
		if c := v.S("category"); c != "" {
			v["category"] = validLearnCategory(c)
		}
		var row Row
		e := s.S.Tx(func(tx *sql.Tx) error {
			if c := v.S("category"); c != "" {
				var catSpec Row
				if m, ok := b["new_category"].(map[string]any); ok {
					catSpec = Row(m)
				}
				ensureLearnCategoryTx(tx, c, catSpec)
			}
			var err error
			row, err = s.S.Write(tx, "learning_items", "", v)
			return err
		})
		if e == nil {
			s.H.Event("learn.updated", row)
		}
		return row, e
	})
	s.route("PATCH "+prefix+"/learn/{id}", s.learnBlockPatch)
	s.route("DELETE "+prefix+"/learn/{id}", func(r *http.Request, b Row) (any, error) {
		id := r.PathValue("id")
		res, e := s.S.DB.Exec("DELETE FROM learning_items WHERE id=?", id)
		if e == nil {
			n, _ := res.RowsAffected()
			if n == 0 {
				return nil, sql.ErrNoRows
			}
			s.H.Event("learn.updated", Row{"id": id})
		}
		return Row{"id": id}, e
	})
}

func (s *Server) learnBlocksList(r *http.Request, b Row) (any, error) {
	q := r.URL.Query()
	idx := loadPersonAliasIndex(s.S.DB)

	query := "SELECT * FROM learning_items WHERE 1=1"
	args := []any{}
	for _, k := range []string{"source", "category", "gap_focus", "status", "priority", "sender", "channel"} {
		if v := strings.TrimSpace(q.Get(k)); v != "" {
			query += " AND " + k + "=?"
			args = append(args, v)
		}
	}
	query += " ORDER BY CASE status WHEN 'learning' THEN 0 WHEN 'to_learn' THEN 1 WHEN 'learned' THEN 2 ELSE 3 END, priority, occurred_at DESC"
	blocks, err := store.List(s.S.DB, query, args...)
	if err != nil {
		return nil, err
	}

	entries, err := store.List(s.S.DB, "SELECT * FROM learning_entries WHERE review_status='accepted' ORDER BY occurred_at DESC")
	if err != nil {
		return nil, err
	}

	type agg struct {
		count        int
		recentNew    int
		latestAt     string
		contributors map[string]bool
		tags         map[string]bool
		searchBlob   strings.Builder
	}
	cutoff7d := time.Now().UTC().Add(-7 * 24 * time.Hour).Format("2006-01-02T15:04:05Z")
	byBlock := map[string]*agg{}
	for _, e := range entries {
		bid := strings.TrimSpace(e.S("block_id"))
		if bid == "" {
			continue
		}
		a := byBlock[bid]
		if a == nil {
			a = &agg{contributors: map[string]bool{}, tags: map[string]bool{}}
			byBlock[bid] = a
		}
		a.count++
		occ := e.S("occurred_at")
		if occ > a.latestAt {
			a.latestAt = occ
		}
		if occ >= cutoff7d {
			a.recentNew++
		}
		for _, p := range entryContributors(e, idx) {
			a.contributors[p] = true
		}
		for _, tg := range parseStringSlice(e.S("tags_json")) {
			a.tags[tg] = true
		}
		a.searchBlob.WriteString(" ")
		a.searchBlob.WriteString(e.S("title"))
		a.searchBlob.WriteString(" ")
		a.searchBlob.WriteString(e.S("summary"))
		a.searchBlob.WriteString(" ")
		a.searchBlob.WriteString(e.S("sender"))
		a.searchBlob.WriteString(" ")
		a.searchBlob.WriteString(e.S("channel"))
	}

	personFilter := idx.normalize(q.Get("person"))
	tagFilter := strings.TrimSpace(q.Get("tag"))
	searchQ := strings.ToLower(strings.TrimSpace(q.Get("q")))
	limit, _ := strconv.Atoi(q.Get("limit"))
	if limit <= 0 || limit > 2000 {
		limit = 600
	}
	offset, _ := strconv.Atoi(q.Get("offset"))
	if offset < 0 {
		offset = 0
	}

	matched := make([]Row, 0, len(blocks))
	for _, blk := range blocks {
		bid := blk.S("id")
		a := byBlock[bid]
		contribSet := map[string]bool{}
		for _, p := range splitSenderTokens(blk.S("sender"), idx) {
			contribSet[p] = true
		}
		tagSet := map[string]bool{}
		for _, tg := range parseStringSlice(blk.S("tags_json")) {
			tagSet[tg] = true
		}
		entryCount := 0
		recentNew := 0
		latestEntryAt := blk.S("occurred_at")
		extraSearch := ""
		if a != nil {
			entryCount = a.count
			recentNew = a.recentNew
			if a.latestAt > latestEntryAt {
				latestEntryAt = a.latestAt
			}
			for p := range a.contributors {
				contribSet[p] = true
			}
			for tg := range a.tags {
				tagSet[tg] = true
			}
			extraSearch = a.searchBlob.String()
		}

		if personFilter != "" {
			ok := contribSet[personFilter]
			if !ok {
				for tg := range tagSet {
					if strings.Contains(tg, personFilter) {
						ok = true
						break
					}
				}
			}
			if !ok {
				continue
			}
		}

		if tagFilter != "" && !tagSet[tagFilter] {
			continue
		}

		if searchQ != "" {
			blob := strings.ToLower(strings.Join([]string{
				blk.S("title"), blk.S("summary"), blk.S("notes"),
				blk.S("gap_focus"), blk.S("channel"), blk.S("sender"),
				blk.S("tags_json"), extraSearch,
			}, " "))
			if !strings.Contains(blob, searchQ) {
				continue
			}
		}

		contribs := make([]string, 0, len(contribSet))
		for p := range contribSet {
			if !isPlaceholderPerson(p) {
				contribs = append(contribs, p)
			}
		}
		sort.Strings(contribs)
		allTags := make([]string, 0, len(tagSet))
		for tg := range tagSet {
			allTags = append(allTags, tg)
		}
		sort.Strings(allTags)

		blk["entry_count"] = entryCount
		blk["recent_new_count"] = recentNew
		blk["latest_entry_at"] = latestEntryAt
		blk["contributors"] = contribs
		blk["all_tags"] = allTags
		matched = append(matched, blk)
	}

	if offset >= len(matched) {
		return []Row{}, nil
	}
	end := offset + limit
	if end > len(matched) {
		end = len(matched)
	}
	return matched[offset:end], nil
}

func (s *Server) learnBlockDetail(r *http.Request, b Row) (any, error) {
	id := r.PathValue("id")
	blk, err := store.Get(s.S.DB, "learning_items", id)
	if err != nil {
		return nil, err
	}
	entries, err := store.List(s.S.DB, "SELECT * FROM learning_entries WHERE block_id=? AND review_status='accepted' ORDER BY occurred_at DESC", id)
	if err != nil {
		return nil, err
	}
	idx := loadPersonAliasIndex(s.S.DB)
	contribSet := map[string]bool{}
	for _, p := range splitSenderTokens(blk.S("sender"), idx) {
		if !isPlaceholderPerson(p) {
			contribSet[p] = true
		}
	}
	for _, e := range entries {
		for _, p := range entryContributors(e, idx) {
			if !isPlaceholderPerson(p) {
				contribSet[p] = true
			}
		}
	}
	contribs := make([]string, 0, len(contribSet))
	for p := range contribSet {
		contribs = append(contribs, p)
	}
	sort.Strings(contribs)
	blk["entries"] = entries
	blk["entry_count"] = len(entries)
	blk["contributors"] = contribs
	return blk, nil
}

func (s *Server) learnEntriesList(r *http.Request, b Row) (any, error) {
	q := r.URL.Query()
	idx := loadPersonAliasIndex(s.S.DB)

	query := `
		SELECT e.*,
		       COALESCE(b.title, '') AS block_title,
		       COALESCE(b.category, '') AS block_category,
		       COALESCE(b.gap_focus, '') AS block_gap_focus,
		       COALESCE(b.status, '') AS block_status,
		       CASE WHEN COALESCE(e.block_id, '') = '' THEN 0
		            ELSE (SELECT count(*) FROM learning_entries e2 WHERE e2.block_id = e.block_id AND e2.review_status = 'accepted')
		       END AS block_entry_count
		FROM learning_entries e
		LEFT JOIN learning_items b ON b.id = e.block_id
		WHERE 1=1
	`
	args := []any{}
	status := strings.TrimSpace(q.Get("review_status"))
	if status == "" {
		status = "accepted"
	}
	if status == "review_queue" {
		query += " AND e.review_status IN ('needs_review', 'pending')"
	} else if status != "all" {
		query += " AND e.review_status=?"
		args = append(args, status)
	}
	if src := strings.TrimSpace(q.Get("source")); src != "" {
		query += " AND e.source=?"
		args = append(args, src)
	}
	if kind := strings.TrimSpace(q.Get("kind")); kind != "" {
		query += " AND e.kind=?"
		args = append(args, kind)
	}
	if bid := strings.TrimSpace(q.Get("block_id")); bid != "" {
		query += " AND e.block_id=?"
		args = append(args, bid)
	}
	if cat := strings.TrimSpace(q.Get("category")); cat != "" {
		query += " AND b.category=?"
		args = append(args, cat)
	}
	query += " ORDER BY e.occurred_at DESC, e.ingested_at DESC"

	personFilter := idx.normalize(q.Get("person"))
	tagFilter := strings.TrimSpace(q.Get("tag"))
	searchQ := strings.ToLower(strings.TrimSpace(q.Get("q")))
	limit, _ := strconv.Atoi(q.Get("limit"))
	if limit <= 0 || limit > 1000 {
		limit = 300
	}
	offset, _ := strconv.Atoi(q.Get("offset"))
	if offset < 0 {
		offset = 0
	}
	if personFilter == "" && tagFilter == "" && searchQ == "" {
		query += " LIMIT ? OFFSET ?"
		args = append(args, limit, offset)
	}

	rows, err := store.List(s.S.DB, query, args...)
	if err != nil {
		return nil, err
	}

	out := make([]Row, 0, len(rows))
	skipped := 0
	for _, row := range rows {
		contribs := entryContributors(row, idx)
		if personFilter != "" {
			ok := false
			for _, c := range contribs {
				if c == personFilter {
					ok = true
					break
				}
			}
			if !ok {
				continue
			}
		}
		if tagFilter != "" {
			ok := false
			for _, tg := range parseStringSlice(row.S("tags_json")) {
				if tg == tagFilter {
					ok = true
					break
				}
			}
			if !ok {
				continue
			}
		}
		if searchQ != "" {
			blob := strings.ToLower(strings.Join([]string{
				row.S("title"), row.S("summary"), row.S("raw_text"),
				row.S("url"), row.S("sender"), row.S("channel"),
				row.S("tags_json"), row.S("block_title"), row.S("mentions_json"),
			}, " "))
			if !strings.Contains(blob, searchQ) {
				continue
			}
		}
		if (personFilter != "" || tagFilter != "" || searchQ != "") && skipped < offset {
			skipped++
			continue
		}
		row["contributors"] = contribs
		out = append(out, row)
		if len(out) >= limit {
			break
		}
	}
	return out, nil
}

func (s *Server) createBlockForEntry(tx *sql.Tx, entry Row, nb Row, idx personAliasIndex, reuseExistingKey bool) (Row, bool, error) {
	sourceKey := strings.TrimSpace(nb.S("source_key"))
	if sourceKey == "" {
		sourceKey = "blk:" + entry.S("source_key")
	}
	var existingID string
	if tx.QueryRow("SELECT id FROM learning_items WHERE source_key=?", sourceKey).Scan(&existingID) == nil && existingID != "" {
		if reuseExistingKey {
			blk, err := store.Get(tx, "learning_items", existingID)
			return blk, false, err
		}
		sourceKey = sourceKey + ":" + store.ID()[:6]
	}

	title := strings.TrimSpace(nb.S("title"))
	if title == "" {
		title = strings.TrimSpace(entry.S("title"))
	}
	if title == "" {
		title = strings.TrimSpace(entry.S("url"))
	}
	summary := strings.TrimSpace(nb.S("summary"))
	if summary == "" {
		summary = strings.TrimSpace(entry.S("summary"))
	}
	cat := validLearnCategory(value(nb.S("category"), "emerging"))
	var catSpec Row
	if m, ok := nb["new_category"].(map[string]any); ok {
		catSpec = Row(m)
		if cs := strings.TrimSpace(catSpec.S("slug")); cs != "" {
			cat = validLearnCategory(cs)
		}
	}
	ensureLearnCategoryTx(tx, cat, catSpec)
	gap := strings.TrimSpace(nb.S("gap_focus"))
	prio := validLearnPriority(nb.S("priority"))
	tags := parseStringSlice(nb["tags"])
	if len(tags) == 0 {
		tags = parseStringSlice(entry["tags_json"])
	}
	sender := idx.normalize(entry.S("sender"))
	channel := strings.TrimSpace(entry.S("channel"))
	src := value(entry.S("source"), "wechat")
	occ := entry.S("occurred_at")
	if occ == "" {
		occ = store.Now()
	}

	notes := strings.TrimSpace(nb.S("notes"))
	if notes == "" {
		parts := []string{}
		if sender != "" || channel != "" {
			parts = append(parts, fmt.Sprintf("来源：%s（%s）", value(channel, src), value(sender, "未知")))
		}
		if summary != "" {
			parts = append(parts, summary)
		}
		if raw := strings.TrimSpace(entry.S("raw_text")); raw != "" && raw != summary {
			parts = append(parts, raw)
		}
		notes = strings.Join(parts, "\n\n")
	}
	blk := Row{
		"source":      src,
		"source_key":  sourceKey,
		"category":    cat,
		"gap_focus":   gap,
		"status":      "to_learn",
		"priority":    prio,
		"title":       title,
		"summary":     summary,
		"notes":       notes,
		"url":         entry.S("url"),
		"channel":     channel,
		"sender":      sender,
		"tags_json":   tags,
		"meta_json":   Row{"auto_created": true},
		"occurred_at": occ,
	}
	written, err := s.S.Write(tx, "learning_items", "", blk)
	return written, true, err
}

func (s *Server) learnEntriesIngest(r *http.Request, b Row) (any, error) {
	rawList, ok := b["entries"].([]any)
	if !ok {
		return nil, errors.New("entries must be an array")
	}
	force := b["force"] == true
	inserted, updated, mergedMentions, skipped, blocksCreated := 0, 0, 0, 0, 0
	hasAutoSource := false
	ids := []string{}

	err := s.S.Tx(func(tx *sql.Tx) error {
		idx := loadPersonAliasIndex(tx)
		// Share newly created blocks within the same batch by `new_block_group`
		groupToBlockID := map[string]string{}

		for _, item := range rawList {
			m, ok := item.(map[string]any)
			if !ok {
				return errors.New("invalid learning entry")
			}
			row := Row(m)
			sk := strings.TrimSpace(row.S("source_key"))
			if sk == "" {
				return errors.New("missing source_key")
			}
			prevSK := strings.TrimSpace(row.S("previous_source_key"))
			mentionsOnly := row["mentions_only"] == true

			src := value(strings.TrimSpace(row.S("source")), "wechat")
			if src != "manual" {
				hasAutoSource = true
			}
			sender := idx.normalize(row.S("sender"))
			channel := strings.TrimSpace(row.S("channel"))
			occ := strings.TrimSpace(row.S("occurred_at"))
			if occ == "" {
				occ = store.Now()
			}
			incomingMentions := parseMentions(row["mentions"])
			if len(incomingMentions) == 0 {
				incomingMentions = parseMentions(row.S("mentions_json"))
			}
			if len(incomingMentions) == 0 && (sender != "" || channel != "") {
				incomingMentions = []learnMention{{
					Sender:   sender,
					Channel:  channel,
					Source:   src,
					Platform: src,
					SharedAt: occ,
					Comment:  strings.TrimSpace(row.S("raw_text")),
				}}
			}

			// Handle short-link expansion key migration safely inside transaction
			if prevSK != "" && prevSK != sk {
				var prevID, prevStatus, prevBlockID, prevMentions string
				prevErr := tx.QueryRow(
					"SELECT id, review_status, COALESCE(block_id,''), mentions_json FROM learning_entries WHERE source_key=?",
					prevSK,
				).Scan(&prevID, &prevStatus, &prevBlockID, &prevMentions)
				if prevErr == nil && prevID != "" {
					// Protect concurrent user edits: never delete or overwrite a short-link entry that was already
					// manually reviewed/assigned after the collector took its pending snapshot.
					if prevStatus != "pending" || prevBlockID != "" {
						mergedPrev := mergeMentions(parseMentions(prevMentions), incomingMentions, idx)
						if _, werr := s.S.Write(tx, "learning_entries", prevID, Row{"mentions_json": mergedPrev}); werr != nil {
							return werr
						}
						mergedMentions++
						ids = append(ids, prevID)
						continue
					}
					incomingMentions = mergeMentions(parseMentions(prevMentions), incomingMentions, idx)
					var targetID string
					tErr := tx.QueryRow("SELECT id FROM learning_entries WHERE source_key=?", sk).Scan(&targetID)
					if tErr == nil && targetID != "" {
						if _, derr := tx.Exec("DELETE FROM learning_entries WHERE id=?", prevID); derr != nil {
							return derr
						}
					} else if tErr == sql.ErrNoRows {
						if _, uerr := tx.Exec("UPDATE learning_entries SET source_key=?, url=?, updated_at=? WHERE id=?", sk, strings.TrimSpace(row.S("url")), store.Now(), prevID); uerr != nil {
							return uerr
						}
					} else {
						return tErr
					}
				} else if prevErr != nil && prevErr != sql.ErrNoRows {
					return prevErr
				}
			}

			newStatus := validReviewStatus(row.S("review_status"))
			blockID := strings.TrimSpace(row.S("block_id"))
			if blockID != "" {
				var check string
				if tx.QueryRow("SELECT id FROM learning_items WHERE id=?", blockID).Scan(&check) != nil {
					blockID = ""
				}
			}
			groupKey := strings.TrimSpace(row.S("new_block_group"))
			if blockID == "" && groupKey != "" {
				if gid, ok := groupToBlockID[groupKey]; ok {
					blockID = gid
				}
			}
			var newBlockSpec Row
			if nb, ok := row["new_block"].(map[string]any); ok {
				newBlockSpec = Row(nb)
			}

			var existID, existStatus, existBlockID, existMentions, existOcc string
			qErr := tx.QueryRow(
				"SELECT id, review_status, COALESCE(block_id,''), mentions_json, occurred_at FROM learning_entries WHERE source_key=?",
				sk,
			).Scan(&existID, &existStatus, &existBlockID, &existMentions, &existOcc)

			if qErr == sql.ErrNoRows {
				if mentionsOnly {
					skipped++
					continue
				}
				v := Row{
					"source_key":    sk,
					"review_status": newStatus,
					"review_score":  row["review_score"],
					"review_reason": strings.TrimSpace(row.S("review_reason")),
					"kind":          value(strings.TrimSpace(row.S("kind")), "article"),
					"title":         strings.TrimSpace(row.S("title")),
					"summary":       strings.TrimSpace(row.S("summary")),
					"url":           strings.TrimSpace(row.S("url")),
					"source":        src,
					"channel":       channel,
					"sender":        sender,
					"raw_text":      strings.TrimSpace(row.S("raw_text")),
					"tags_json":     parseStringSlice(row["tags"]),
					"mentions_json": mergeMentions(nil, incomingMentions, idx),
					"occurred_at":   occ,
				}
				if len(parseStringSlice(row["tags"])) == 0 && row.S("tags_json") != "" {
					v["tags_json"] = parseStringSlice(row.S("tags_json"))
				}
				if meta, ok := row["meta"]; ok {
					v["meta_json"] = meta
				} else if row.S("meta_json") != "" {
					v["meta_json"] = row.S("meta_json")
				}
				if v["review_score"] == nil {
					v["review_score"] = 0
				}

				if newStatus == "accepted" {
					if blockID == "" {
						blk, created, err := s.createBlockForEntry(tx, v, newBlockSpec, idx, false)
						if err != nil {
							return err
						}
						blockID = blk.S("id")
						if created {
							blocksCreated++
						}
						if groupKey != "" {
							groupToBlockID[groupKey] = blockID
						}
					} else {
						_, _ = tx.Exec(
							"UPDATE learning_items SET occurred_at=CASE WHEN occurred_at < ? THEN ? ELSE occurred_at END, updated_at=? WHERE id=?",
							occ, occ, store.Now(), blockID,
						)
					}
					v["block_id"] = blockID
				} else if blockID != "" {
					v["block_id"] = blockID
				}

				written, err := s.S.Write(tx, "learning_entries", "", v)
				if err != nil {
					return err
				}
				inserted++
				ids = append(ids, written.S("id"))
				continue
			} else if qErr != nil {
				return qErr
			}

			ids = append(ids, existID)
			oldParsed := parseMentions(existMentions)
			merged := mergeMentions(oldParsed, incomingMentions, idx)
			mentionChanged := len(merged) != len(oldParsed)
			if !mentionChanged {
				oldB, _ := json.Marshal(oldParsed)
				newB, _ := json.Marshal(merged)
				mentionChanged = string(oldB) != string(newB)
			}
			nextOcc := existOcc
			if occ > nextOcc {
				nextOcc = occ
			}

			canUpgradeReview := !mentionsOnly && (force ||
				(existStatus == "pending" && newStatus != "pending") ||
				(existStatus == "needs_review" && (newStatus == "accepted" || newStatus == "rejected")))

			if !canUpgradeReview {
				if mentionChanged || nextOcc > existOcc {
					patch := Row{
						"mentions_json": merged,
						"occurred_at":   nextOcc,
					}
					if _, err := s.S.Write(tx, "learning_entries", existID, patch); err != nil {
						return err
					}
					if existStatus == "accepted" && existBlockID != "" && nextOcc > existOcc {
						_, _ = tx.Exec(
							"UPDATE learning_items SET occurred_at=CASE WHEN occurred_at < ? THEN ? ELSE occurred_at END, updated_at=? WHERE id=?",
							nextOcc, nextOcc, store.Now(), existBlockID,
						)
					}
					mergedMentions++
				} else {
					skipped++
				}
				continue
			}

			patch := Row{
				"review_status": newStatus,
				"review_reason": strings.TrimSpace(row.S("review_reason")),
				"mentions_json": merged,
				"occurred_at":   nextOcc,
			}
			if row["review_score"] != nil {
				patch["review_score"] = row["review_score"]
			}
			if t := strings.TrimSpace(row.S("title")); t != "" {
				patch["title"] = t
			}
			if sm := strings.TrimSpace(row.S("summary")); sm != "" {
				patch["summary"] = sm
			}
			if k := strings.TrimSpace(row.S("kind")); k != "" {
				patch["kind"] = k
			}
			if u := strings.TrimSpace(row.S("url")); u != "" {
				patch["url"] = u
			}
			if tags := parseStringSlice(row["tags"]); len(tags) > 0 {
				patch["tags_json"] = tags
			} else if tags := parseStringSlice(row.S("tags_json")); len(tags) > 0 {
				patch["tags_json"] = tags
			}
			if newStatus == "accepted" {
				targetBlock := blockID
				if targetBlock == "" {
					targetBlock = existBlockID
				}
				if targetBlock == "" {
					fullEntry, err := store.Get(tx, "learning_entries", existID)
					if err != nil {
						return err
					}
					for k, v := range patch {
						fullEntry[k] = v
					}
					blk, created, err := s.createBlockForEntry(tx, fullEntry, newBlockSpec, idx, false)
					if err != nil {
						return err
					}
					targetBlock = blk.S("id")
					if created {
						blocksCreated++
					}
					if groupKey != "" {
						groupToBlockID[groupKey] = targetBlock
					}
				} else {
					_, _ = tx.Exec(
						"UPDATE learning_items SET occurred_at=CASE WHEN occurred_at < ? THEN ? ELSE occurred_at END, updated_at=? WHERE id=?",
						nextOcc, nextOcc, store.Now(), targetBlock,
					)
				}
				patch["block_id"] = targetBlock
			}
			if _, err := s.S.Write(tx, "learning_entries", existID, patch); err != nil {
				return err
			}
			updated++
		}
		return nil
	})
	if err != nil {
		return nil, err
	}
	if hasAutoSource {
		s.recordExternalCollection("learn")
	}
	s.H.Event("learn.updated", Row{
		"inserted":        inserted,
		"updated":         updated,
		"merged_mentions": mergedMentions,
		"skipped":         skipped,
		"blocks_created":  blocksCreated,
	})
	return Row{
		"inserted":        inserted,
		"updated":         updated,
		"merged_mentions": mergedMentions,
		"skipped":         skipped,
		"blocks_created":  blocksCreated,
		"ids":             ids,
	}, nil
}

func (s *Server) learnEntrySplit(r *http.Request, b Row) (any, error) {
	entryID := r.PathValue("id")
	var blockRow, entryRow Row
	err := s.S.Tx(func(tx *sql.Tx) error {
		entry, err := store.Get(tx, "learning_entries", entryID)
		if err != nil {
			return err
		}
		idx := loadPersonAliasIndex(tx)
		oldBid := strings.TrimSpace(entry.S("block_id"))
		expectedBid := strings.TrimSpace(b.S("expected_block_id"))
		opID := strings.TrimSpace(b.S("op_id"))

		// Deterministic source_key derived from stable op_id or expected_block_id (never mutated by retry)
		detKey := "split:" + entryID
		if opID != "" {
			detKey = "split:" + entryID + ":" + opID
		} else if expectedBid != "" {
			detKey = "split:" + entryID + ":from:" + expectedBid
		}

		// If entry already stands alone in its own block, return it idempotently instead of creating an empty block
		if oldBid != "" {
			var siblingCnt int
			if err := tx.QueryRow("SELECT count(*) FROM learning_entries WHERE block_id=? AND review_status='accepted'", oldBid).Scan(&siblingCnt); err == nil && siblingCnt <= 1 {
				if expectedBid == "" || expectedBid == oldBid {
					blk, err := store.Get(tx, "learning_items", oldBid)
					if err != nil {
						return err
					}
					blockRow = blk
					entryRow = entry
					return nil
				}
			}
		}

		if expectedBid != "" && oldBid != expectedBid {
			// Check if this is an idempotent replay of an already-completed split
			var existingBlkID string
			if tx.QueryRow("SELECT id FROM learning_items WHERE source_key=?", detKey).Scan(&existingBlkID) == nil && existingBlkID == oldBid {
				blk, err := store.Get(tx, "learning_items", existingBlkID)
				if err != nil {
					return err
				}
				blockRow = blk
				entryRow = entry
				return nil
			}
			return errors.New("entry has already been moved or split from expected block")
		}

		nb := b.Pick("title", "summary", "category", "gap_focus", "priority", "notes", "tags")
		if oldBid != "" {
			if oldBlk, err := store.Get(tx, "learning_items", oldBid); err == nil {
				if nb.S("category") == "" {
					nb["category"] = oldBlk.S("category")
				}
				if nb.S("gap_focus") == "" {
					nb["gap_focus"] = oldBlk.S("gap_focus")
				}
				if nb.S("priority") == "" {
					nb["priority"] = oldBlk.S("priority")
				}
			}
		}
		nb["source_key"] = detKey
		blk, _, err := s.createBlockForEntry(tx, entry, nb, idx, true)
		if err != nil {
			return err
		}
		upd, err := s.S.Write(tx, "learning_entries", entryID, Row{
			"block_id":      blk.S("id"),
			"review_status": "accepted",
		})
		if err != nil {
			return err
		}
		blockRow = blk
		entryRow = upd
		return nil
	})
	if err != nil {
		return nil, err
	}
	s.H.Event("learn.updated", Row{"split_entry_id": entryID, "block_id": blockRow.S("id")})
	return Row{"block": blockRow, "entry": entryRow}, nil
}

func (s *Server) learnEntryPatch(r *http.Request, b Row) (any, error) {
	entryID := r.PathValue("id")
	var updatedEntry Row
	err := s.S.Tx(func(tx *sql.Tx) error {
		exist, err := store.Get(tx, "learning_entries", entryID)
		if err != nil {
			return err
		}
		if rawExpBlk, hasExpBlk := b["expected_block_id"]; hasExpBlk {
			expBlk := ""
			if rawExpBlk != nil {
				expBlk = strings.TrimSpace(fmt.Sprint(rawExpBlk))
			}
			if strings.TrimSpace(exist.S("block_id")) != expBlk {
				return fmt.Errorf("conflict: entry block changed (current=%s)", strings.TrimSpace(exist.S("block_id")))
			}
		}
		if rawExpSt, hasExpSt := b["expected_review_status"]; hasExpSt {
			expSt := strings.TrimSpace(fmt.Sprint(rawExpSt))
			if strings.TrimSpace(exist.S("review_status")) != expSt {
				return fmt.Errorf("conflict: entry review_status changed (current=%s)", strings.TrimSpace(exist.S("review_status")))
			}
		}
		idx := loadPersonAliasIndex(tx)
		patch := b.Pick("block_id", "review_status", "review_score", "review_reason", "kind", "title", "summary", "tags_json", "tags", "meta_json", "meta")
		if rs := patch.S("review_status"); rs != "" {
			patch["review_status"] = validReviewStatus(rs)
		}
		if bid, hasBid := patch["block_id"]; hasBid {
			bidStr := strings.TrimSpace(fmt.Sprint(bid))
			if bidStr != "" && bid != nil {
				var chk string
				if tx.QueryRow("SELECT id FROM learning_items WHERE id=?", bidStr).Scan(&chk) != nil {
					return errors.New("target block_id not found")
				}
				patch["block_id"] = bidStr
			} else {
				patch["block_id"] = ""
			}
		}

		createBlock := b["create_block"] == true
		nextStatus := value(patch.S("review_status"), exist.S("review_status"))
		nextBlockID := strings.TrimSpace(exist.S("block_id"))
		if _, hasBid := patch["block_id"]; hasBid {
			nextBlockID = strings.TrimSpace(patch.S("block_id"))
		}

		if nextStatus == "accepted" && (createBlock || nextBlockID == "") {
			merged := Row{}
			for k, v := range exist {
				merged[k] = v
			}
			for k, v := range patch {
				merged[k] = v
			}
			nb := Row{}
			if m, ok := b["new_block"].(map[string]any); ok {
				nb = Row(m)
			}
			// Deterministic source_key prevents duplicate blocks on retry/double-click
			if nb.S("source_key") == "" {
				nb["source_key"] = "manualblk:" + entryID
			}
			blk, _, err := s.createBlockForEntry(tx, merged, nb, idx, true)
			if err != nil {
				return err
			}
			patch["block_id"] = blk.S("id")
			nextBlockID = blk.S("id")
		} else if nextStatus == "accepted" && nextBlockID != "" {
			occ := exist.S("occurred_at")
			_, _ = tx.Exec(
				"UPDATE learning_items SET occurred_at=CASE WHEN occurred_at < ? THEN ? ELSE occurred_at END, updated_at=? WHERE id=?",
				occ, occ, store.Now(), nextBlockID,
			)
		}

		upd, err := s.S.Write(tx, "learning_entries", entryID, patch)
		if err != nil {
			return err
		}
		updatedEntry = upd
		return nil
	})
	if err != nil {
		return nil, err
	}
	s.H.Event("learn.updated", Row{"entry_id": entryID})
	return updatedEntry, nil
}

func (s *Server) learnEntryDelete(r *http.Request, b Row) (any, error) {
	id := r.PathValue("id")
	res, err := s.S.DB.Exec("DELETE FROM learning_entries WHERE id=?", id)
	if err != nil {
		return nil, err
	}
	n, _ := res.RowsAffected()
	if n == 0 {
		return nil, sql.ErrNoRows
	}
	s.H.Event("learn.updated", Row{"deleted_entry_id": id})
	return Row{"id": id}, nil
}

func (s *Server) learnPeopleList(r *http.Request, b Row) (any, error) {
	idx := loadPersonAliasIndex(s.S.DB)
	entries, err := store.List(s.S.DB, "SELECT id, block_id, source, channel, sender, mentions_json, review_score, occurred_at FROM learning_entries WHERE review_status='accepted'")
	if err != nil {
		return nil, err
	}
	blocks, err := store.List(s.S.DB, "SELECT id, source, channel, sender, tags_json, occurred_at FROM learning_items WHERE status != 'archived'")
	if err != nil {
		return nil, err
	}

	type stat struct {
		name      string
		entryIDs  map[string]bool
		blockIDs  map[string]bool
		scoreSum  int
		scoreCnt  int
		latestAt  string
		configRow Row
	}
	stats := map[string]*stat{}
	getStat := func(name string) *stat {
		st := stats[name]
		if st == nil {
			st = &stat{name: name, entryIDs: map[string]bool{}, blockIDs: map[string]bool{}}
			stats[name] = st
		}
		return st
	}

	for _, pr := range idx.rows {
		name := strings.TrimSpace(pr.S("name"))
		if name != "" {
			getStat(name).configRow = pr
		}
	}

	for _, e := range entries {
		eid := e.S("id")
		bid := strings.TrimSpace(e.S("block_id"))
		occ := e.S("occurred_at")
		sc, _ := strconv.Atoi(e.S("review_score"))
		if sc <= 0 {
			sc = 80
		}
		people := entryContributors(e, idx)
		for _, p := range people {
			if isPlaceholderPerson(p) {
				continue
			}
			st := getStat(p)
			if !st.entryIDs[eid] {
				st.entryIDs[eid] = true
				st.scoreSum += sc
				st.scoreCnt++
			}
			if bid != "" {
				st.blockIDs[bid] = true
			}
			if occ > st.latestAt {
				st.latestAt = occ
			}
		}
	}
	for _, blk := range blocks {
		bid := blk.S("id")
		occ := blk.S("occurred_at")
		people := splitSenderTokens(blk.S("sender"), idx)
		for _, p := range people {
			if isPlaceholderPerson(p) {
				continue
			}
			st := getStat(p)
			st.blockIDs[bid] = true
			if occ > st.latestAt {
				st.latestAt = occ
			}
		}
	}

	pinned := []Row{}
	recommended := []Row{}
	all := []Row{}

	for _, st := range stats {
		avg := 0
		if st.scoreCnt > 0 {
			avg = st.scoreSum / st.scoreCnt
		} else if len(st.blockIDs) > 0 {
			avg = 80
		}
		entryCount := len(st.entryIDs)
		blockCount := len(st.blockIDs)
		effectiveCount := entryCount
		if blockCount > effectiveCount {
			effectiveCount = blockCount
		}
		row := Row{
			"name":          st.name,
			"aliases":       []string{},
			"pinned":        false,
			"pinned_by":     "user",
			"note":          "",
			"sort_order":    100,
			"entry_count":   entryCount,
			"block_count":   blockCount,
			"avg_score":     avg,
			"quality_index": effectiveCount * avg,
			"latest_at":     st.latestAt,
		}
		if st.configRow != nil {
			row["id"] = st.configRow.S("id")
			row["aliases"] = parseStringSlice(st.configRow.S("aliases_json"))
			row["pinned"] = st.configRow.S("pinned") == "1" || st.configRow["pinned"] == int64(1)
			row["pinned_by"] = st.configRow.S("pinned_by")
			row["note"] = st.configRow.S("note")
			if so, err := strconv.Atoi(st.configRow.S("sort_order")); err == nil {
				row["sort_order"] = so
			}
		}
		all = append(all, row)
		if row["pinned"] == true {
			pinned = append(pinned, row)
		} else if !isPlaceholderPerson(st.name) && ((entryCount >= 2 && avg >= 72) || blockCount >= 2) {
			recommended = append(recommended, row)
		}
	}

	sort.Slice(pinned, func(i, j int) bool {
		si, _ := pinned[i]["sort_order"].(int)
		sj, _ := pinned[j]["sort_order"].(int)
		if si != sj {
			return si < sj
		}
		ci, _ := pinned[i]["block_count"].(int)
		cj, _ := pinned[j]["block_count"].(int)
		if ci != cj {
			return ci > cj
		}
		return pinned[i].S("name") < pinned[j].S("name")
	})
	sort.Slice(recommended, func(i, j int) bool {
		qi, _ := recommended[i]["quality_index"].(int)
		qj, _ := recommended[j]["quality_index"].(int)
		if qi != qj {
			return qi > qj
		}
		return recommended[i].S("name") < recommended[j].S("name")
	})
	sort.Slice(all, func(i, j int) bool {
		ci, _ := all[i]["block_count"].(int)
		cj, _ := all[j]["block_count"].(int)
		if ci != cj {
			return ci > cj
		}
		ei, _ := all[i]["entry_count"].(int)
		ej, _ := all[j]["entry_count"].(int)
		if ei != ej {
			return ei > ej
		}
		return all[i].S("name") < all[j].S("name")
	})

	var pendingCnt, needsReviewCnt, acceptedCnt, rejectedCnt int
	_ = s.S.DB.QueryRow("SELECT count(*) FROM learning_entries WHERE review_status='pending'").Scan(&pendingCnt)
	_ = s.S.DB.QueryRow("SELECT count(*) FROM learning_entries WHERE review_status='needs_review'").Scan(&needsReviewCnt)
	_ = s.S.DB.QueryRow("SELECT count(*) FROM learning_entries WHERE review_status='accepted'").Scan(&acceptedCnt)
	_ = s.S.DB.QueryRow("SELECT count(*) FROM learning_entries WHERE review_status='rejected'").Scan(&rejectedCnt)

	// Server-side global block counts so UI stats never truncate at page limits
	blockCounts := Row{
		"to_learn": 0,
		"learning": 0,
		"learned":  0,
		"archived": 0,
		"active":   0,
	}
	if bRows, err := store.List(s.S.DB, "SELECT status, category, count(*) AS cnt FROM learning_items GROUP BY status, category"); err == nil {
		for _, br := range bRows {
			st := br.S("status")
			cat := validLearnCategory(br.S("category"))
			cnt, _ := strconv.Atoi(br.S("cnt"))
			if v, ok := blockCounts[st].(int); ok {
				blockCounts[st] = v + cnt
			}
			if st == "to_learn" || st == "learning" {
				blockCounts["active"] = blockCounts["active"].(int) + cnt
				cur, _ := blockCounts[cat].(int)
				blockCounts[cat] = cur + cnt
			}
		}
	}

	categories, _ := s.loadLearnCategories()

	return Row{
		"pinned":       pinned,
		"recommended":  recommended,
		"all":          all,
		"categories":   categories,
		"block_counts": blockCounts,
		"entry_counts": Row{
			"accepted":     acceptedCnt,
			"needs_review": needsReviewCnt,
			"pending":      pendingCnt,
			"rejected":     rejectedCnt,
		},
	}, nil
}

func (s *Server) learnPeopleUpsert(r *http.Request, b Row) (any, error) {
	name := strings.TrimSpace(b.S("name"))
	if name == "" {
		return nil, errors.New("missing name")
	}
	// Atomic ON CONFLICT(name) DO UPDATE avoids concurrent first-upsert race conditions
	now := store.Now()
	newID := strings.TrimSpace(b.S("id"))
	if newID == "" {
		newID = store.ID()
	}

	aliasesJSON := "[]"
	hasAliases := false
	if aliases, ok := b["aliases"]; ok {
		bb, _ := json.Marshal(parseStringSlice(aliases))
		aliasesJSON = string(bb)
		hasAliases = true
	} else if b.S("aliases_json") != "" {
		bb, _ := json.Marshal(parseStringSlice(b.S("aliases_json")))
		aliasesJSON = string(bb)
		hasAliases = true
	}

	pinnedVal := 0
	hasPinned := false
	if p, ok := b["pinned"]; ok {
		hasPinned = true
		switch pv := p.(type) {
		case bool:
			if pv {
				pinnedVal = 1
			}
		case float64:
			if pv != 0 {
				pinnedVal = 1
			}
		default:
			if strings.TrimSpace(fmt.Sprint(p)) == "1" || strings.EqualFold(strings.TrimSpace(fmt.Sprint(p)), "true") {
				pinnedVal = 1
			}
		}
	}

	pinnedBy := strings.TrimSpace(b.S("pinned_by"))
	hasPinnedBy := pinnedBy != ""
	if !hasPinnedBy {
		pinnedBy = "user"
	}

	noteVal := ""
	hasNote := false
	if _, ok := b["note"]; ok {
		noteVal = strings.TrimSpace(b.S("note"))
		hasNote = true
	}

	sortOrder := 100
	hasSort := false
	if so, ok := b["sort_order"]; ok {
		hasSort = true
		if parsed, err := strconv.Atoi(strings.TrimSpace(fmt.Sprint(so))); err == nil {
			sortOrder = parsed
		}
	}

	ifNotExists := b["if_not_exists"] == true
	var result Row
	err := s.S.Tx(func(tx *sql.Tx) error {
		if ifNotExists {
			stmt := `
				INSERT INTO learning_people (id, name, aliases_json, pinned, pinned_by, note, sort_order, created_at, updated_at)
				VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
				ON CONFLICT(name) DO NOTHING
			`
			if _, err := tx.Exec(stmt, newID, name, aliasesJSON, pinnedVal, pinnedBy, noteVal, sortOrder, now, now); err != nil {
				return err
			}
		} else {
			updates := []string{"updated_at=excluded.updated_at"}
			if hasAliases {
				updates = append(updates, "aliases_json=excluded.aliases_json")
			}
			if hasPinned {
				updates = append(updates, "pinned=excluded.pinned")
			}
			if hasPinnedBy {
				updates = append(updates, "pinned_by=excluded.pinned_by")
			}
			if hasNote {
				updates = append(updates, "note=excluded.note")
			}
			if hasSort {
				updates = append(updates, "sort_order=excluded.sort_order")
			}
			stmt := fmt.Sprintf(`
				INSERT INTO learning_people (id, name, aliases_json, pinned, pinned_by, note, sort_order, created_at, updated_at)
				VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
				ON CONFLICT(name) DO UPDATE SET %s
			`, strings.Join(updates, ", "))
			if _, err := tx.Exec(stmt, newID, name, aliasesJSON, pinnedVal, pinnedBy, noteVal, sortOrder, now, now); err != nil {
				return err
			}
		}
		rows, err := store.List(tx, "SELECT * FROM learning_people WHERE name=?", name)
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
	s.H.Event("learn.updated", Row{"person": name})
	return result, nil
}

func (s *Server) learnPeopleDelete(r *http.Request, b Row) (any, error) {
	key := strings.TrimSpace(r.PathValue("id"))
	res, err := s.S.DB.Exec("DELETE FROM learning_people WHERE id=? OR name=?", key, key)
	if err != nil {
		return nil, err
	}
	n, _ := res.RowsAffected()
	if n == 0 {
		return nil, sql.ErrNoRows
	}
	s.H.Event("learn.updated", Row{"deleted_person": key})
	return Row{"id": key}, nil
}

func (s *Server) learnCatalog(r *http.Request, b Row) (any, error) {
	// Return all active blocks with entry counts so LLM clustering & dynamic taxonomy organizer have full context
	blocks, err := store.List(s.S.DB, `
		SELECT li.id, li.category, li.gap_focus, li.status, li.priority, li.title, li.summary, li.sender, li.tags_json, li.meta_json, li.url, li.occurred_at,
		       (SELECT count(*) FROM learning_entries e WHERE e.block_id = li.id AND e.review_status = 'accepted') AS entry_count
		FROM learning_items li
		WHERE li.status != 'archived'
		ORDER BY li.occurred_at DESC
	`)
	if err != nil {
		return nil, err
	}
	entries, err := store.List(s.S.DB, "SELECT id, source_key, review_status, COALESCE(block_id,'') AS block_id, title FROM learning_entries")
	if err != nil {
		return nil, err
	}
	known := map[string]Row{}
	for _, e := range entries {
		known[e.S("source_key")] = Row{
			"id":            e.S("id"),
			"review_status": e.S("review_status"),
			"block_id":      e.S("block_id"),
			"title":         e.S("title"),
		}
	}
	pendLimit, _ := strconv.Atoi(r.URL.Query().Get("pending_limit"))
	if pendLimit <= 0 || pendLimit > 2000 {
		pendLimit = 500
	}
	pendOffset, _ := strconv.Atoi(r.URL.Query().Get("pending_offset"))
	if pendOffset < 0 {
		pendOffset = 0
	}
	// Order by updated_at ASC first so entries that recently failed review rotate to the back
	// and never starve older pending entries.
	pending, err := store.List(s.S.DB, "SELECT * FROM learning_entries WHERE review_status='pending' ORDER BY updated_at ASC, occurred_at DESC LIMIT ? OFFSET ?", pendLimit, pendOffset)
	if err != nil {
		return nil, err
	}
	var totalPending int
	_ = s.S.DB.QueryRow("SELECT count(*) FROM learning_entries WHERE review_status='pending'").Scan(&totalPending)
	people, err := store.List(s.S.DB, "SELECT id, name, aliases_json, pinned, pinned_by, note, sort_order FROM learning_people ORDER BY sort_order ASC, name ASC")
	if err != nil {
		return nil, err
	}
	categories, err := s.loadLearnCategories()
	if err != nil {
		return nil, err
	}
	return Row{
		"blocks":          blocks,
		"categories":      categories,
		"known_keys":      known,
		"pending_entries": pending,
		"pending_total":   totalPending,
		"people":          people,
	}, nil
}

// learnBlockPatch updates a learning block transactionally with optimistic concurrency
// (`expected_updated_at`) and atomic server-side metadata merging (`mark_user_edited`,
// `merge_migrated_extra_urls`) so concurrent edits or migration writes never clobber each other.
func (s *Server) learnBlockPatch(r *http.Request, b Row) (any, error) {
	id := r.PathValue("id")
	var updated Row
	err := s.S.Tx(func(tx *sql.Tx) error {
		cur, err := store.Get(tx, "learning_items", id)
		if err != nil {
			return err
		}
		if exp := strings.TrimSpace(b.S("expected_updated_at")); exp != "" && strings.TrimSpace(cur.S("updated_at")) != exp {
			return fmt.Errorf("conflict: block was updated elsewhere (server_updated_at=%s)", cur.S("updated_at"))
		}
		v := b.Pick("source", "source_key", "category", "gap_focus", "status", "priority", "title", "summary", "notes", "url", "channel", "sender", "tags_json", "tags", "occurred_at")
		if c := v.S("category"); c != "" {
			c = validLearnCategory(c)
			v["category"] = c
			var catSpec Row
			if m, ok := b["new_category"].(map[string]any); ok {
				catSpec = Row(m)
			}
			ensureLearnCategoryTx(tx, c, catSpec)
		}
		markEdited := b["mark_user_edited"] == true
		mergeMig, hasMergeMig := b["merge_migrated_extra_urls"].(map[string]any)
		if markEdited || hasMergeMig {
			meta := map[string]any{}
			if rawMeta := strings.TrimSpace(cur.S("meta_json")); strings.HasPrefix(rawMeta, "{") {
				_ = json.Unmarshal([]byte(rawMeta), &meta)
			}
			if markEdited {
				meta["user_edited"] = true
			}
			if hasMergeMig {
				migMap, _ := meta["migrated_extra_urls"].(map[string]any)
				if migMap == nil {
					migMap = map[string]any{}
				}
				for k, val := range mergeMig {
					kt := strings.TrimSpace(k)
					if kt != "" {
						migMap[kt] = val
					}
				}
				meta["migrated_extra_urls"] = migMap
			}
			v["meta_json"] = meta
		} else if _, hasMeta := b["meta_json"]; hasMeta {
			v["meta_json"] = b["meta_json"]
		}
		row, err := s.S.Write(tx, "learning_items", id, v)
		if err != nil {
			return err
		}
		updated = row
		return nil
	})
	if err != nil {
		return nil, err
	}
	s.H.Event("learn.updated", updated)
	return updated, nil
}
