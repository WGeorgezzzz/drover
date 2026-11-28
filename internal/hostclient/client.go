// Package hostclient connects to an operator-registered host daemon.
package hostclient

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"strings"
	"time"
)

var client = &http.Client{Transport: &http.Transport{Proxy: http.ProxyFromEnvironment, ResponseHeaderTimeout: 35 * time.Second, IdleConnTimeout: 60 * time.Second}, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}

func Do(ctx context.Context, endpoint, method, route string, params url.Values, data any, rangeHeader string) (*http.Response, error) {
	u, e := url.Parse(endpoint)
	if e != nil || u.Host == "" || u.User != nil || (u.Scheme != "http" && u.Scheme != "https") {
		return nil, fmt.Errorf("invalid hostd endpoint")
	}
	u.Path = strings.TrimRight(u.Path, "/") + route
	u.RawQuery = params.Encode()
	var body io.Reader
	if data != nil {
		b, e := json.Marshal(data)
		if e != nil {
			return nil, e
		}
		body = bytes.NewReader(b)
	}
	r, e := http.NewRequestWithContext(ctx, method, u.String(), body)
	if e != nil {
		return nil, e
	}
	r.Header.Set("Authorization", "Bearer "+os.Getenv("DROVER_HOSTD_TOKEN"))
	r.Header.Set("Content-Type", "application/json")
	if rangeHeader != "" {
		r.Header.Set("Range", rangeHeader)
	}
	return client.Do(r)
}
func Worktree(ctx context.Context, endpoint, op string, body map[string]any) (map[string]string, error) {
	res, e := Do(ctx, endpoint, "POST", "/worktree/"+op, nil, body, "")
	if e != nil {
		return nil, e
	}
	defer res.Body.Close()
	if res.StatusCode != 200 {
		raw, _ := io.ReadAll(io.LimitReader(res.Body, 1024))
		return nil, fmt.Errorf("hostd worktree %s: HTTP %d: %s", op, res.StatusCode, strings.TrimSpace(string(raw)))
	}
	var v map[string]string
	e = json.NewDecoder(res.Body).Decode(&v)
	return v, e
}
