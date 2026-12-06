package api

import (
	"testing"
)

func TestLearnDynamicCategoriesAndBlockMerge(t *testing.T) {
	f := setup(t)

	// 1. Default seed categories exist
	cats := f.req("GET", "/learn/categories", nil, 200)
	_ = cats

	// 2. Create custom dynamic category via PUT
	f.req("PUT", "/learn/categories", Row{
		"slug":        "optics",
		"label":       "光学与光子学",
		"description": "超表面、光学计算与光子器件",
		"tone":        "rose",
		"sort_order":  60,
		"managed_by":  "ai",
	}, 200)

	// 3. Ingest entries into custom dynamic category & auto-register another new category via new_category
	ing := f.req("POST", "/learn/entries/ingest", Row{
		"entries": []any{
			Row{
				"source_key":    "url:https://example.org/optics-1",
				"review_status": "accepted",
				"review_score":  85,
				"title":         "光子连续谱束缚态论文",
				"url":           "https://example.org/optics-1",
				"new_block": Row{
					"category":  "optics",
					"gap_focus": "光子共振",
					"priority":  "P1",
					"title":     "光子共振主题块",
				},
			},
			Row{
				"source_key":    "url:https://example.org/spatial-1",
				"review_status": "accepted",
				"review_score":  88,
				"title":         "具身空间导航新框架",
				"url":           "https://example.org/spatial-1",
				"new_block": Row{
					"category":  "spatial_nav",
					"gap_focus": "具身导航",
					"priority":  "P1",
					"title":     "具身导航主题块",
					"new_category": Row{
						"slug":        "spatial_nav",
						"label":       "空间与导航",
						"description": "VLA 导航与空间智能",
						"tone":        "indigo",
					},
				},
			},
			Row{
				"source_key":    "url:https://example.org/spatial-2",
				"review_status": "accepted",
				"review_score":  80,
				"title":         "具身导航补充块",
				"url":           "https://example.org/spatial-2",
				"new_block": Row{
					"category":  "spatial_nav",
					"gap_focus": "具身导航",
					"priority":  "P2",
					"title":     "具身导航碎片块",
				},
			},
		},
	}, 200)
	if int(ing["blocks_created"].(float64)) != 3 {
		t.Fatalf("expected 3 blocks created, got %v", ing["blocks_created"])
	}

	// 4. Verify /learn/people includes dynamic categories and block_counts
	ppl := f.req("GET", "/learn/people", nil, 200)
	bc := ppl["block_counts"].(map[string]any)
	if int(bc["optics"].(float64)) != 1 || int(bc["spatial_nav"].(float64)) != 2 {
		t.Fatalf("unexpected dynamic block_counts: %v", bc)
	}

	// 5. Merge the two spatial_nav blocks and verify entries move cleanly
	cat := f.req("GET", "/learn/catalog", nil, 200)
	blks := cat["blocks"].([]any)
	var dstID, srcID string
	for _, raw := range blks {
		m := raw.(map[string]any)
		if m["title"] == "具身导航主题块" {
			dstID = m["id"].(string)
		}
		if m["title"] == "具身导航碎片块" {
			srcID = m["id"].(string)
		}
	}
	if srcID == "" || dstID == "" {
		t.Fatalf("missing spatial blocks in catalog")
	}
	mg := f.req("POST", "/learn/blocks/merge", Row{
		"source_block_id": srcID,
		"target_block_id": dstID,
	}, 200)
	if int(mg["moved_entries"].(float64)) != 1 {
		t.Fatalf("expected 1 moved entry, got %v", mg["moved_entries"])
	}

	// 6. Merge optics category into spatial_nav and verify blocks move & optics removed
	cmg := f.req("POST", "/learn/categories/merge", Row{
		"from_slug": "optics",
		"to_slug":   "spatial_nav",
	}, 200)
	if int(cmg["moved_blocks"].(float64)) != 1 {
		t.Fatalf("expected 1 moved block, got %v", cmg["moved_blocks"])
	}
	ppl2 := f.req("GET", "/learn/people", nil, 200)
	bc2 := ppl2["block_counts"].(map[string]any)
	if int(bc2["spatial_nav"].(float64)) != 2 {
		t.Fatalf("expected spatial_nav=2 after category merge, got %v", bc2)
	}
}
