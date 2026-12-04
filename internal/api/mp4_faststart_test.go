package api

import (
	"bytes"
	"encoding/binary"
	"io"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"testing"
)

func makeBox(boxType string, payload []byte) []byte {
	out := make([]byte, 8+len(payload))
	binary.BigEndian.PutUint32(out[0:4], uint32(len(out)))
	copy(out[4:8], boxType)
	copy(out[8:], payload)
	return out
}

func makeStcoBox(offsets []uint32) []byte {
	payload := make([]byte, 8+len(offsets)*4)
	// version(1) + flags(3) = 0
	binary.BigEndian.PutUint32(payload[4:8], uint32(len(offsets)))
	for i, off := range offsets {
		binary.BigEndian.PutUint32(payload[8+i*4:12+i*4], off)
	}
	return makeBox("stco", payload)
}

func makeCo64Box(offsets []uint64) []byte {
	payload := make([]byte, 8+len(offsets)*8)
	binary.BigEndian.PutUint32(payload[4:8], uint32(len(offsets)))
	for i, off := range offsets {
		binary.BigEndian.PutUint64(payload[8+i*8:16+i*8], off)
	}
	return makeBox("co64", payload)
}

func buildSyntheticNonFaststartMP4() (raw []byte, ftypLen int, mdatOff int64, moovLen int64) {
	ftyp := makeBox("ftyp", []byte("isom\x00\x00\x02\x00isommp41"))
	free := makeBox("free", []byte("pad0"))
	mdatPayload := bytes.Repeat([]byte{0xAB, 0xCD, 0xEF, 0x12}, 256)
	mdat := makeBox("mdat", mdatPayload)

	ftypLen = len(ftyp) + len(free)
	mdatOff = int64(ftypLen)
	chunk1 := uint32(mdatOff + 8)
	chunk2 := uint32(mdatOff + 8 + 512)

	stco := makeStcoBox([]uint32{chunk1, chunk2})
	co64 := makeCo64Box([]uint64{uint64(chunk1 + 16), uint64(chunk2 + 16)})
	stbl := makeBox("stbl", append(stco, co64...))
	minf := makeBox("minf", stbl)
	mdia := makeBox("mdia", minf)
	trak := makeBox("trak", mdia)
	moov := makeBox("moov", trak)
	moovLen = int64(len(moov))

	raw = append(raw, ftyp...)
	raw = append(raw, free...)
	raw = append(raw, mdat...)
	raw = append(raw, moov...)
	return raw, ftypLen, mdatOff, moovLen
}

func TestFaststartSyntheticAndRanges(t *testing.T) {
	raw, prefixLen, mdatOff, moovLen := buildSyntheticNonFaststartMP4()
	tmpDir := t.TempDir()
	mp4Path := filepath.Join(tmpDir, "nonfast.mp4")
	if err := os.WriteFile(mp4Path, raw, 0o644); err != nil {
		t.Fatal(err)
	}

	f, err := os.Open(mp4Path)
	if err != nil {
		t.Fatal(err)
	}
	defer f.Close()
	st, err := f.Stat()
	if err != nil {
		t.Fatal(err)
	}

	rs, ok := maybeFaststartMP4(f, mp4Path, st.Size(), st.ModTime().UnixNano())
	if !ok {
		t.Fatalf("expected virtual faststart to activate")
	}

	reordered, err := io.ReadAll(rs)
	if err != nil {
		t.Fatal(err)
	}
	if len(reordered) != len(raw) {
		t.Fatalf("size mismatch: got %d, want %d", len(reordered), len(raw))
	}

	// Verify top-level box order is now ftyp, free, moov, mdat
	if string(reordered[4:8]) != "ftyp" {
		t.Fatalf("box 0 want ftyp, got %q", reordered[4:8])
	}
	if string(reordered[prefixLen+4:prefixLen+8]) != "moov" {
		t.Fatalf("box at %d want moov, got %q", prefixLen, reordered[prefixLen+4:prefixLen+8])
	}
	newMdatOff := int64(prefixLen) + moovLen
	if string(reordered[newMdatOff+4:newMdatOff+8]) != "mdat" {
		t.Fatalf("box at %d want mdat, got %q", newMdatOff, reordered[newMdatOff+4:newMdatOff+8])
	}

	// Verify stco and co64 offsets shifted by +moovLen
	stcoIdx := bytes.Index(reordered, []byte("stco"))
	if stcoIdx < 0 {
		t.Fatal("stco not found in reordered output")
	}
	gotChunk1 := binary.BigEndian.Uint32(reordered[stcoIdx+12 : stcoIdx+16])
	wantChunk1 := uint32(mdatOff + 8 + moovLen)
	if gotChunk1 != wantChunk1 {
		t.Fatalf("stco[0] = %d, want %d", gotChunk1, wantChunk1)
	}

	co64Idx := bytes.Index(reordered, []byte("co64"))
	if co64Idx < 0 {
		t.Fatal("co64 not found in reordered output")
	}
	gotCo64 := binary.BigEndian.Uint64(reordered[co64Idx+12 : co64Idx+20])
	wantCo64 := uint64(mdatOff + 8 + 16 + moovLen)
	if gotCo64 != wantCo64 {
		t.Fatalf("co64[0] = %d, want %d", gotCo64, wantCo64)
	}

	// Verify HTTP Range 206 across segment boundaries matches reordered byte-for-byte
	h := Artifact([]string{tmpDir})
	ranges := []struct {
		start, end int
	}{
		{0, prefixLen + 15},                        // crosses ftyp/free -> moov
		{prefixLen - 4, int(newMdatOff) + 16},      // crosses prefix -> moov -> mdat
		{int(newMdatOff) - 8, len(reordered) - 1},  // crosses moov -> mdat -> EOF
	}
	for _, rg := range ranges {
		req := httptest.NewRequest("GET", "/api/v1/artifacts/stream?path="+url.QueryEscape(mp4Path), nil)
		req.Header.Set("Range", "bytes="+strconvItoa(rg.start)+"-"+strconvItoa(rg.end))
		rec := httptest.NewRecorder()
		h.ServeHTTP(rec, req)
		if rec.Code != http.StatusPartialContent {
			t.Fatalf("range %d-%d: status %d, want 206", rg.start, rg.end, rec.Code)
		}
		if rec.Header().Get("X-Drover-Faststart") != "virtual" {
			t.Fatalf("expected X-Drover-Faststart=virtual header")
		}
		wantSlice := reordered[rg.start : rg.end+1]
		if !bytes.Equal(rec.Body.Bytes(), wantSlice) {
			t.Fatalf("range %d-%d body mismatch (got %d bytes, want %d)", rg.start, rg.end, rec.Body.Len(), len(wantSlice))
		}
	}

	// Already-faststart MP4 should NOT activate virtual faststart
	fastPath := filepath.Join(tmpDir, "already_fast.mp4")
	if err := os.WriteFile(fastPath, reordered, 0o644); err != nil {
		t.Fatal(err)
	}
	ff, err := os.Open(fastPath)
	if err != nil {
		t.Fatal(err)
	}
	defer ff.Close()
	fst, _ := ff.Stat()
	if _, fast := maybeFaststartMP4(ff, fastPath, fst.Size(), fst.ModTime().UnixNano()); fast {
		t.Fatalf("already-faststart MP4 should not be rewritten")
	}
}

func strconvItoa(n int) string {
	return string(bytes.TrimSpace([]byte(func() string {
		if n == 0 {
			return "0"
		}
		var b [20]byte
		i := len(b)
		for n > 0 {
			i--
			b[i] = byte('0' + n%10)
			n /= 10
		}
		return string(b[i:])
	}())))
}

func TestFaststartThumbAnd720pWithRealFFmpeg(t *testing.T) {
	ffmpeg := findFFmpegBinary()
	if ffmpeg == "" {
		t.Skip("ffmpeg not installed on test host")
	}

	tmpDir := t.TempDir()
	srcPath := filepath.Join(tmpDir, "nonfast_real.mp4")

	// Generate a real 1.5s non-faststart MP4 (default ffmpeg puts moov at EOF)
	cmd := exec.Command(
		ffmpeg,
		"-hide_banner", "-loglevel", "error", "-y",
		"-f", "lavfi", "-i", "testsrc=duration=1.5:size=640x360:rate=24",
		"-f", "lavfi", "-i", "sine=frequency=440:duration=1.5",
		"-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
		"-c:a", "aac", "-shortest",
		srcPath,
	)
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("ffmpeg generate failed: %v\n%s", err, string(out))
	}

	h := Artifact([]string{tmpDir})

	// 1. Virtual faststart stream
	req := httptest.NewRequest("GET", "/api/v1/artifacts/stream?path="+url.QueryEscape(srcPath), nil)
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("stream status %d: %s", rec.Code, rec.Body.String())
	}
	if rec.Header().Get("X-Drover-Faststart") != "virtual" {
		t.Fatalf("expected X-Drover-Faststart=virtual for real non-faststart mp4")
	}
	virtPath := filepath.Join(tmpDir, "virtual_out.mp4")
	if err := os.WriteFile(virtPath, rec.Body.Bytes(), 0o644); err != nil {
		t.Fatal(err)
	}

	// Verify ffmpeg decodes the virtually faststarted file with zero errors
	decCmd := exec.Command(ffmpeg, "-hide_banner", "-v", "error", "-i", virtPath, "-f", "null", "-")
	if out, err := decCmd.CombinedOutput(); err != nil {
		t.Fatalf("virtual faststart mp4 failed ffmpeg decode: %v\n%s", err, string(out))
	}

	// 2. First-frame JPEG thumbnail (?thumb=1)
	thumbReq := httptest.NewRequest("GET", "/api/v1/artifacts/stream?path="+url.QueryEscape(srcPath)+"&thumb=1", nil)
	thumbRec := httptest.NewRecorder()
	h.ServeHTTP(thumbRec, thumbReq)
	if thumbRec.Code != http.StatusOK {
		t.Fatalf("thumb status %d: %s", thumbRec.Code, thumbRec.Body.String())
	}
	if thumbRec.Header().Get("Content-Type") != "image/jpeg" {
		t.Fatalf("thumb content-type %q", thumbRec.Header().Get("Content-Type"))
	}
	tb := thumbRec.Body.Bytes()
	if len(tb) < 100 || tb[0] != 0xFF || tb[1] != 0xD8 {
		t.Fatalf("thumb body not valid JPEG (len=%d)", len(tb))
	}

	// 3. 720p faststart preview (?preview=720p)
	p720Req := httptest.NewRequest("GET", "/api/v1/artifacts/stream?path="+url.QueryEscape(srcPath)+"&preview=720p", nil)
	p720Rec := httptest.NewRecorder()
	h.ServeHTTP(p720Rec, p720Req)
	if p720Rec.Code != http.StatusOK {
		t.Fatalf("preview 720p status %d: %s", p720Rec.Code, p720Rec.Body.String())
	}
	if p720Rec.Header().Get("X-Drover-Preview") != "720p" {
		t.Fatalf("missing X-Drover-Preview header")
	}
	p720Path := filepath.Join(tmpDir, "p720_out.mp4")
	if err := os.WriteFile(p720Path, p720Rec.Body.Bytes(), 0o644); err != nil {
		t.Fatal(err)
	}
	dec720 := exec.Command(ffmpeg, "-hide_banner", "-v", "error", "-i", p720Path, "-f", "null", "-")
	if out, err := dec720.CombinedOutput(); err != nil {
		t.Fatalf("720p preview mp4 failed ffmpeg decode: %v\n%s", err, string(out))
	}
}
