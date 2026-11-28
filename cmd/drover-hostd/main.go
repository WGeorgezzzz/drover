package main

import (
	"drover-v2/internal/api"
	"drover-v2/internal/process"
	"drover-v2/internal/runner"
	"drover-v2/internal/store"
	"drover-v2/internal/worktree"
	"encoding/csv"
	"encoding/json"
	"flag"
	"log"
	"net/http"
	"os"
	"path/filepath"
	"strings"
)

func main() {
	addr := flag.String("listen", "127.0.0.1:3021", "listen")
	token := flag.String("token", os.Getenv("DROVER_HOSTD_TOKEN"), "hostd bearer token")
	root := flag.String("allowed-roots", ".", "artifact roots")
	parentPipe := flag.Bool("shutdown-on-eof", false, "exit when supervisor closes stdin")
	flag.Parse()
	if *token == "" {
		log.Fatal("set DROVER_HOSTD_TOKEN")
	}
	name, _ := os.Hostname()
	host := store.Row{"name": name}
	mux := http.NewServeMux()
	mux.HandleFunc("GET /health", func(w http.ResponseWriter, r *http.Request) {
		json.NewEncoder(w).Encode(store.Row{"ok": true, "host": name})
	})
	mux.HandleFunc("GET /gpus", func(w http.ResponseWriter, r *http.Request) {
		if runner.Guard(host) != nil {
			http.Error(w, "restricted", 403)
			return
		}
		out, e := process.Command(r.Context(), "nvidia-smi", "--query-gpu=index,name,memory.used,memory.total,utilization.gpu,temperature.gpu", "--format=csv,noheader,nounits").Output()
		if e != nil {
			http.Error(w, e.Error(), 503)
			return
		}
		rows, e := csv.NewReader(strings.NewReader(string(out))).ReadAll()
		if e != nil {
			http.Error(w, e.Error(), 500)
			return
		}
		json.NewEncoder(w).Encode(rows)
	})
	mux.HandleFunc("POST /terminal", func(w http.ResponseWriter, r *http.Request) {
		var input store.Row
		if json.NewDecoder(http.MaxBytesReader(w, r.Body, 1<<20)).Decode(&input) != nil {
			http.Error(w, "invalid input", 400)
			return
		}
		if runner.Guard(host) != nil {
			http.Error(w, "restricted", 403)
			return
		}
		result, e := runner.Terminal(r.Context(), host, input.S("cwd"), input.S("command"))
		if e != nil {
			http.Error(w, e.Error(), 400)
			return
		}
		json.NewEncoder(w).Encode(result)
	})
	mux.HandleFunc("GET /files", func(w http.ResponseWriter, r *http.Request) {
		if runner.Guard(host) != nil {
			http.Error(w, "restricted", 403)
			return
		}
		api.WorkspaceFiles(w, r, r.URL.Query().Get("cwd"))
	})
	jobs := &turns{host: host, byID: map[string]*turn{}}
	mux.HandleFunc("POST /exec/stream", jobs.stream)
	mux.HandleFunc("POST /exec/{id}/stop", jobs.stop)
	mux.HandleFunc("POST /worktree/{op}", func(w http.ResponseWriter, r *http.Request) {
		if runner.Guard(host) != nil {
			http.Error(w, "restricted", 403)
			return
		}
		var s store.Row
		if e := json.NewDecoder(http.MaxBytesReader(w, r.Body, 65536)).Decode(&s); e != nil {
			http.Error(w, "invalid worktree request", 400)
			return
		}
		v, e := worktree.Operation(r.Context(), r.PathValue("op"), s.S("cwd"), s.S("worktree_path"), s.S("worktree_branch"), s.S("base_branch"))
		if e != nil {
			http.Error(w, e.Error(), 400)
			return
		}
		json.NewEncoder(w).Encode(v)
	})
	mux.Handle("GET /artifacts/stream", api.Artifact(filepath.SplitList(*root)))
	if e := process.Serve(*addr, api.Protect(*token, mux), *parentPipe); e != nil {
		log.Fatal(e)
	}
	jobs.shutdown()
}
