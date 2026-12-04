package api

import (
	"encoding/binary"
	"errors"
	"io"
	"math"
	"os"
	"sync"
)

const (
	maxFaststartMoovBytes = 16 << 20 // 16 MiB cap for in-memory moov relocation
	maxTopLevelBoxes      = 1024
	maxMoovCacheEntries   = 64
	maxMoovCacheTotalMem  = 32 << 20 // 32 MiB total RAM cap across cached moov atoms
)

type mp4TopBox struct {
	boxType string
	offset  int64
	size    int64
	hdrSize int64
}

type faststartPlan struct {
	fileSize    int64
	insertAt    int64 // original offset of first mdat (where patched moov is virtually inserted)
	moovOrigOff int64 // original offset of moov box in file
	moovSize    int64 // byte length of moov box
	patchedMoov []byte
}

type moovCacheKey struct {
	path      string
	size      int64
	mtimeNano int64
}

type moovCacheEntry struct {
	plan *faststartPlan // nil means checked and no faststart needed / unsupported
	mem  int64
}

var (
	moovCacheMu    sync.Mutex
	moovCache      = make(map[moovCacheKey]moovCacheEntry)
	moovCacheOrder []moovCacheKey
	moovCacheMem   int64
)

func getCachedFaststartPlan(key moovCacheKey) (*faststartPlan, bool) {
	moovCacheMu.Lock()
	defer moovCacheMu.Unlock()
	ent, ok := moovCache[key]
	if !ok {
		return nil, false
	}
	return ent.plan, true
}

func putCachedFaststartPlan(key moovCacheKey, plan *faststartPlan) {
	var mem int64
	if plan != nil {
		mem = int64(len(plan.patchedMoov))
	}
	moovCacheMu.Lock()
	defer moovCacheMu.Unlock()
	if _, exists := moovCache[key]; exists {
		return
	}
	for len(moovCacheOrder) >= maxMoovCacheEntries || (mem > 0 && moovCacheMem+mem > maxMoovCacheTotalMem && len(moovCacheOrder) > 0) {
		oldest := moovCacheOrder[0]
		moovCacheOrder = moovCacheOrder[1:]
		if ent, ok := moovCache[oldest]; ok {
			moovCacheMem -= ent.mem
			delete(moovCache, oldest)
		}
	}
	if mem <= maxMoovCacheTotalMem {
		moovCache[key] = moovCacheEntry{plan: plan, mem: mem}
		moovCacheOrder = append(moovCacheOrder, key)
		moovCacheMem += mem
	}
}

// maybeFaststartMP4 inspects an open MP4/M4V/MOV file. If its `moov` atom sits
// after `mdat` (non-faststart), it returns an io.ReadSeeker that virtually
// places a chunk-offset-patched `moov` immediately before the first `mdat`,
// enabling instant HTTP Range startup without modifying the file on disk.
// On already-faststart, fragmented, malformed, or >4GB-stco-overflow files,
// it transparently returns (f, false).
func maybeFaststartMP4(f *os.File, cachePath string, size int64, mtimeNano int64) (io.ReadSeeker, bool) {
	if size < 32 {
		return f, false
	}
	key := moovCacheKey{path: cachePath, size: size, mtimeNano: mtimeNano}
	if cachePath != "" {
		if plan, hit := getCachedFaststartPlan(key); hit {
			if plan == nil {
				return f, false
			}
			return &faststartReader{f: f, plan: plan}, true
		}
	}

	plan, err := buildFaststartPlan(f, size)
	if err != nil {
		plan = nil
	}
	if cachePath != "" {
		putCachedFaststartPlan(key, plan)
	}
	if plan == nil {
		return f, false
	}
	return &faststartReader{f: f, plan: plan}, true
}

func buildFaststartPlan(ra io.ReaderAt, fileSize int64) (*faststartPlan, error) {
	var boxes []mp4TopBox
	var offset int64
	var hdr [16]byte

	for i := 0; i < maxTopLevelBoxes && offset < fileSize; i++ {
		if fileSize-offset < 8 {
			return nil, errors.New("truncated top-level box header")
		}
		if _, err := ra.ReadAt(hdr[:8], offset); err != nil {
			return nil, err
		}
		size32 := binary.BigEndian.Uint32(hdr[0:4])
		boxType := string(hdr[4:8])
		var boxSize int64
		var hdrSize int64 = 8

		switch size32 {
		case 0:
			boxSize = fileSize - offset
		case 1:
			if fileSize-offset < 16 {
				return nil, errors.New("truncated 64-bit box header")
			}
			if _, err := ra.ReadAt(hdr[8:16], offset+8); err != nil {
				return nil, err
			}
			size64 := binary.BigEndian.Uint64(hdr[8:16])
			if size64 < 16 || size64 > uint64(fileSize-offset) {
				return nil, errors.New("invalid 64-bit box size")
			}
			boxSize = int64(size64)
			hdrSize = 16
		default:
			if int64(size32) < 8 || int64(size32) > fileSize-offset {
				return nil, errors.New("invalid box size")
			}
			boxSize = int64(size32)
		}

		boxes = append(boxes, mp4TopBox{
			boxType: boxType,
			offset:  offset,
			size:    boxSize,
			hdrSize: hdrSize,
		})
		offset += boxSize
	}

	if offset != fileSize {
		return nil, errors.New("top-level boxes did not cover file")
	}

	var firstMdat *mp4TopBox
	var moovBox *mp4TopBox
	moovCount := 0
	for i := range boxes {
		b := &boxes[i]
		if b.boxType == "mdat" && firstMdat == nil {
			firstMdat = b
		} else if b.boxType == "moov" {
			moovCount++
			moovBox = b
		}
	}

	if firstMdat == nil || moovBox == nil || moovCount != 1 {
		return nil, nil
	}
	if moovBox.offset < firstMdat.offset {
		// Already faststart.
		return nil, nil
	}
	if moovBox.size < 16 || moovBox.size > maxFaststartMoovBytes {
		return nil, nil
	}

	moovData := make([]byte, moovBox.size)
	if _, err := ra.ReadAt(moovData, moovBox.offset); err != nil {
		return nil, err
	}

	insertAt := firstMdat.offset
	patchedCount, hasMvex, err := patchMoovChunkOffsets(moovData, moovBox.hdrSize, insertAt, moovBox.offset, moovBox.size)
	if err != nil || hasMvex || patchedCount == 0 {
		return nil, err
	}

	return &faststartPlan{
		fileSize:    fileSize,
		insertAt:    insertAt,
		moovOrigOff: moovBox.offset,
		moovSize:    moovBox.size,
		patchedMoov: moovData,
	}, nil
}

func isMP4Container(boxType string) bool {
	switch boxType {
	case "moov", "trak", "mdia", "minf", "stbl":
		return true
	default:
		return false
	}
}

func patchMoovChunkOffsets(
	moov []byte,
	startOffset int64,
	insertAt int64,
	moovOrigOff int64,
	moovSize int64,
) (patched int, hasMvex bool, err error) {
	return walkAndPatchBoxes(moov, startOffset, int64(len(moov)), insertAt, moovOrigOff, moovSize, 0)
}

func walkAndPatchBoxes(
	buf []byte,
	start int64,
	end int64,
	insertAt int64,
	moovOrigOff int64,
	moovSize int64,
	depth int,
) (patched int, hasMvex bool, err error) {
	if depth > 12 {
		return 0, false, errors.New("moov nesting too deep")
	}
	pos := start
	for pos+8 <= end {
		size32 := binary.BigEndian.Uint32(buf[pos : pos+4])
		boxType := string(buf[pos+4 : pos+8])
		var boxSize int64
		var hdrSize int64 = 8
		switch size32 {
		case 0:
			boxSize = end - pos
		case 1:
			if pos+16 > end {
				return 0, false, errors.New("truncated nested 64-bit box")
			}
			size64 := binary.BigEndian.Uint64(buf[pos+8 : pos+16])
			if size64 < 16 || size64 > uint64(end-pos) {
				return 0, false, errors.New("invalid nested 64-bit box size")
			}
			boxSize = int64(size64)
			hdrSize = 16
		default:
			if int64(size32) < 8 || int64(size32) > end-pos {
				return 0, false, errors.New("invalid nested box size")
			}
			boxSize = int64(size32)
		}

		boxEnd := pos + boxSize
		switch boxType {
		case "mvex":
			hasMvex = true
		case "stco":
			// FullBox: 4 bytes version/flags + 4 bytes entry_count + entry_count * 4 bytes
			payload := pos + hdrSize
			if payload+8 > boxEnd {
				return 0, false, errors.New("truncated stco box")
			}
			entryCount := int64(binary.BigEndian.Uint32(buf[payload+4 : payload+8]))
			entriesStart := payload + 8
			if entryCount < 0 || entriesStart+entryCount*4 > boxEnd {
				return 0, false, errors.New("invalid stco entry count")
			}
			for i := int64(0); i < entryCount; i++ {
				off := entriesStart + i*4
				orig := int64(binary.BigEndian.Uint32(buf[off : off+4]))
				if orig >= insertAt && orig < moovOrigOff {
					shifted := orig + moovSize
					if shifted > math.MaxUint32 {
						return 0, false, errors.New("stco 32-bit offset overflow")
					}
					binary.BigEndian.PutUint32(buf[off:off+4], uint32(shifted))
					patched++
				}
			}
		case "co64":
			// FullBox: 4 bytes version/flags + 4 bytes entry_count + entry_count * 8 bytes
			payload := pos + hdrSize
			if payload+8 > boxEnd {
				return 0, false, errors.New("truncated co64 box")
			}
			entryCount := int64(binary.BigEndian.Uint32(buf[payload+4 : payload+8]))
			entriesStart := payload + 8
			if entryCount < 0 || entriesStart+entryCount*8 > boxEnd {
				return 0, false, errors.New("invalid co64 entry count")
			}
			for i := int64(0); i < entryCount; i++ {
				off := entriesStart + i*8
				orig := binary.BigEndian.Uint64(buf[off : off+8])
				if orig >= uint64(insertAt) && orig < uint64(moovOrigOff) {
					binary.BigEndian.PutUint64(buf[off:off+8], orig+uint64(moovSize))
					patched++
				}
			}
		default:
			if isMP4Container(boxType) {
				subPatched, subMvex, subErr := walkAndPatchBoxes(buf, pos+hdrSize, boxEnd, insertAt, moovOrigOff, moovSize, depth+1)
				if subErr != nil {
					return 0, false, subErr
				}
				patched += subPatched
				if subMvex {
					hasMvex = true
				}
			}
		}
		pos = boxEnd
	}
	return patched, hasMvex, nil
}

// faststartReader implements io.ReadSeeker presenting the virtually reordered MP4:
//   [0, insertAt)                            -> file [0, insertAt)
//   [insertAt, insertAt + moovSize)          -> patchedMoov [0, moovSize)
//   [insertAt + moovSize, moovOrigOff + moovSize) -> file [insertAt, moovOrigOff)
//   [moovOrigOff + moovSize, fileSize)       -> file [moovOrigOff + moovSize, fileSize)
type faststartReader struct {
	f    io.ReaderAt
	plan *faststartPlan
	pos  int64
}

func (r *faststartReader) Seek(offset int64, whence int) (int64, error) {
	var next int64
	switch whence {
	case io.SeekStart:
		next = offset
	case io.SeekCurrent:
		next = r.pos + offset
	case io.SeekEnd:
		next = r.plan.fileSize + offset
	default:
		return 0, errors.New("invalid whence")
	}
	if next < 0 {
		return 0, errors.New("negative seek position")
	}
	r.pos = next
	return next, nil
}

func (r *faststartReader) Read(p []byte) (int, error) {
	if len(p) == 0 {
		return 0, nil
	}
	if r.pos >= r.plan.fileSize {
		return 0, io.EOF
	}

	p1 := r.plan.insertAt
	p2 := p1 + r.plan.moovSize
	p3 := r.plan.moovOrigOff + r.plan.moovSize
	totalRead := 0

	for totalRead < len(p) && r.pos < r.plan.fileSize {
		dst := p[totalRead:]
		var n int
		var err error

		switch {
		case r.pos < p1:
			avail := p1 - r.pos
			if int64(len(dst)) > avail {
				dst = dst[:avail]
			}
			n, err = r.f.ReadAt(dst, r.pos)
		case r.pos < p2:
			moovOff := r.pos - p1
			n = copy(dst, r.plan.patchedMoov[moovOff:])
		case r.pos < p3:
			avail := p3 - r.pos
			if int64(len(dst)) > avail {
				dst = dst[:avail]
			}
			fileOff := r.pos - r.plan.moovSize
			n, err = r.f.ReadAt(dst, fileOff)
		default:
			avail := r.plan.fileSize - r.pos
			if int64(len(dst)) > avail {
				dst = dst[:avail]
			}
			n, err = r.f.ReadAt(dst, r.pos)
		}

		r.pos += int64(n)
		totalRead += n
		if err != nil {
			if errors.Is(err, io.EOF) && totalRead > 0 {
				return totalRead, nil
			}
			return totalRead, err
		}
		if n == 0 {
			break
		}
	}

	if totalRead == 0 {
		return 0, io.EOF
	}
	return totalRead, nil
}
