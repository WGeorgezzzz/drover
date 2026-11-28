package process

import (
	"context"
	"errors"
	"io"
	"log"
	"net"
	"net/http"
	"os"
	"os/signal"
	"syscall"
	"time"
)

// Serve publishes the actual listener (including an OS-assigned test port).
// A supervising parent may use stdin EOF for portable graceful shutdown.
func Serve(addr string, handler http.Handler, supervised bool) error {
	l, e := net.Listen("tcp", addr)
	if e != nil {
		return e
	}
	return ServeListener(l, handler, supervised)
}
func ServeListener(l net.Listener, handler http.Handler, supervised bool) error {
	srv := http.Server{Handler: handler, ReadHeaderTimeout: 5 * time.Second}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	if supervised {
		go func() { _, _ = io.Copy(io.Discard, os.Stdin); stop() }()
	}
	done := make(chan struct{})
	go func() {
		defer close(done)
		<-ctx.Done()
		deadline, cancel := context.WithTimeout(context.Background(), 3*time.Second)
		defer cancel()
		if srv.Shutdown(deadline) != nil {
			srv.Close()
		}
	}()
	log.Printf("listening on %s", l.Addr())
	e := srv.Serve(l)
	stop()
	<-done
	if errors.Is(e, http.ErrServerClosed) {
		return nil
	}
	return e
}
