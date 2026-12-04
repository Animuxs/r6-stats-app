// Package format reads the file model of decompressed Y11S1 replays (prelude +
// sections, H-300a) and the two streams the analyzer relies on since RE pass 2:
// the HUDChannel property-operation stream (0x0BDD8FA9, H-301..H-306) and the
// ControllerChannel player table (0x35C4A4AC, H-326). See docs/BINARY_FORMAT.md.
//
// Every parser here is exact: a payload that does not read to its last byte is
// rejected, never half-read.
package recformat

import (
	"encoding/binary"
	"errors"
)

// Section hashes = crc32("<Name>Channel") (H-110, validated).
const (
	EntityChannel       uint32 = 0xE3C4A520
	SoundChannel        uint32 = 0xD354FE63
	HUDChannel          uint32 = 0x0BDD8FA9
	FXChannel           uint32 = 0x3D6AEEF5
	ControllerChannel   uint32 = 0x35C4A4AC
	DecalChannel        uint32 = 0x6F97875F
	TimelineChannel     uint32 = 0x832DE4EE
	MarkerChannel       uint32 = 0xC1C2B926
	WorldChannel        uint32 = 0x1C78F6E3
	DeferredChannel     uint32 = 0x67425EBE
	CameraEffectChannel uint32 = 0xF43A4E01
)

// SectionName returns the channel name of a section hash ("" if unknown).
func SectionName(h uint32) string {
	switch h {
	case EntityChannel:
		return "EntityChannel"
	case SoundChannel:
		return "SoundChannel"
	case HUDChannel:
		return "HUDChannel"
	case FXChannel:
		return "FXChannel"
	case ControllerChannel:
		return "ControllerChannel"
	case DecalChannel:
		return "DecalChannel"
	case TimelineChannel:
		return "TimelineChannel"
	case MarkerChannel:
		return "MarkerChannel"
	case WorldChannel:
		return "WorldChannel"
	case DeferredChannel:
		return "DeferredChannel"
	case CameraEffectChannel:
		return "CameraEffectChannel"
	}
	return ""
}

// Block is one prelude block payload [Off, Off+Len).
type Block struct{ Off, Len int }

// Entry is one section entry: payload [Off, Off+Len) written at Tick.
type Entry struct{ Off, Tick, Len int }

// Section is one section of the file: [hash][a][b][u8 0][cnt][u32 0] + entries.
type Section struct {
	Hash     uint32
	Off, End int
	Entries  []Entry
}

// File is the framed layout of a decompressed replay.
type File struct {
	Blocks   []Block
	Sections []Section
}

// Section returns the first section with hash h, or nil.
func (f *File) Section(h uint32) *Section {
	for i := range f.Sections {
		if f.Sections[i].Hash == h {
			return &f.Sections[i]
		}
	}
	return nil
}

var errShort = errors.New("stream: payload does not read exactly")

func u32(b []byte, i int) uint32 { return binary.LittleEndian.Uint32(b[i:]) }

// Frame finds the prelude block count x such that the prelude reads as x blocks
// [len u32][u32 0][payload], then u32 0 and (N, x, 0), and the sections read
// exactly to the end of the buffer (H-300a, validated 79/79).
func Frame(b []byte) (*File, bool) {
	n := len(b)
	for x := 1; x <= 40; x++ {
		p := 0
		var blocks []Block
		ok := true
		for i := 0; i < x; i++ {
			if p+8 > n || u32(b, p+4) != 0 {
				ok = false
				break
			}
			l := int(u32(b, p))
			if l < 0 || p+8+l > n {
				ok = false
				break
			}
			blocks = append(blocks, Block{p + 8, l})
			p += 8 + l
		}
		if !ok || p+16 > n || u32(b, p) != 0 || int(u32(b, p+8)) != x || u32(b, p+12) != 0 {
			continue
		}
		secs, ok := walkSections(b, p+16)
		if !ok {
			continue
		}
		return &File{Blocks: blocks, Sections: secs}, true
	}
	return nil, false
}

func walkSections(b []byte, p int) ([]Section, bool) {
	n := len(b)
	var secs []Section
	for p < n {
		if p+21 > n || b[p+12] != 0 || u32(b, p+17) != 0 {
			return nil, false
		}
		cnt := int(u32(b, p+13))
		sc := Section{Hash: u32(b, p), Off: p}
		q := p + 21
		for i := 0; i < cnt; i++ {
			if q+12 > n {
				return nil, false
			}
			l := int(u32(b, q+4))
			if l < 0 || q+12+l > n {
				return nil, false
			}
			sc.Entries = append(sc.Entries, Entry{Off: q + 12, Tick: int(u32(b, q)), Len: l})
			q += 12 + l
		}
		sc.End = q
		secs = append(secs, sc)
		p = q
	}
	return secs, len(secs) > 0
}

// cursor is a bounds-checked little-endian reader over b[p:e].
type cursor struct {
	b    []byte
	p, e int
	bad  bool
}

func (c *cursor) need(n int) bool {
	if c.bad || n < 0 || c.p+n > c.e {
		c.bad = true
		return false
	}
	return true
}

func (c *cursor) u8() int {
	if !c.need(1) {
		return 0
	}
	c.p++
	return int(c.b[c.p-1])
}

func (c *cursor) u32() uint32 {
	if !c.need(4) {
		return 0
	}
	c.p += 4
	return binary.LittleEndian.Uint32(c.b[c.p-4:])
}

func (c *cursor) u64() uint64 {
	if !c.need(8) {
		return 0
	}
	c.p += 8
	return binary.LittleEndian.Uint64(c.b[c.p-8:])
}

func (c *cursor) bytes(n int) []byte {
	if !c.need(n) {
		return nil
	}
	c.p += n
	return c.b[c.p-n : c.p]
}
