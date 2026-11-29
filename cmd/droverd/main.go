package main

import (
	"drover-v2/internal/api"
	"drover-v2/internal/db"
	"drover-v2/internal/hub"
	"drover-v2/internal/process"
	"drover-v2/internal/seed"
	"drover-v2/internal/store"
	"drover-v2/web"
	"flag"

	"log"
	"net"
	"net/http"
	"os"

	"path/filepath"
)

func main() {
	addr := flag.String("listen", "127.0.0.1:3020", "listen address")
	path := flag.String("db", "drover.db", "SQLite database")
	demo := flag.Bool("seed", false, "load demo fixture")
	parentPipe := flag.Bool("shutdown-on-eof", false, "shut down when the supervising parent's stdin pipe closes")
	roots := flag.String("allowed-roots", os.Getenv("DROVER_ALLOWED_ROOTS"), "artifact roots separated by OS path separator")
	flag.Parse()
	token := os.Getenv("DROVER_TOKEN")
	host, _, e := net.SplitHostPort(*addr)
	allowTrustedProxy := os.Getenv("DROVER_TRUSTED_PROXIES") != "" && os.Getenv("DROVER_ALLOWED_EMAILS") != ""
	if e != nil || (!net.ParseIP(host).IsLoopback() && host != "localhost" && token == "" && !allowTrustedProxy) {
		log.Fatal("non-loopback listener requires DROVER_TOKEN or DROVER_TRUSTED_PROXIES+DROVER_ALLOWED_EMAILS")
	}
	listener, e := net.Listen("tcp", *addr)
	if e != nil {
		log.Fatal(e)
	}
	if os.Getenv("DROVER_ADDR") == "" {
		name, port, _ := net.SplitHostPort(listener.Addr().String())
		if net.ParseIP(name).IsUnspecified() {
			name = "127.0.0.1"
		}
		os.Setenv("DROVER_ADDR", "http://"+net.JoinHostPort(name, port))
	}
	d, e := db.Open(*path)
	if e != nil {
		log.Fatal(e)
	}
	defer d.Close()
	s, e := store.New(d)
	if e != nil {
		log.Fatal(e)
	}
	if *demo {
		if e = seed.Load(s); e != nil {
			log.Fatal(e)
		}
	}
	h, e := hub.New(s)
	if e != nil {
		log.Fatal(e)
	}
	defer h.Close()
	if *roots == "" {
		*roots, _ = os.Getwd()
	}
	a := api.New(s, h, *path, token, filepath.SplitList(*roots))
	mux := http.NewServeMux()
	mux.Handle("/api/", api.Protect(token, api.GzipMiddleware(a.Mux)))
	api.MountPaseo(mux, token)
	mux.Handle("/sw.js", api.ServiceWorkerHandler(web.AssetPaths()))
	mux.Handle("/", web.Handler())
	if e = process.ServeListener(listener, mux, *parentPipe); e != nil {
		log.Fatal(e)
	}
}
