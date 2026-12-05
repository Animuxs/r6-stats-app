package recformat

import "encoding/binary"

// ControllerLayout identifies the seasonal ControllerChannel bitmask schema.
type ControllerLayout int

const (
	ControllerLayoutUnknown ControllerLayout = iota
	// ControllerLayoutY11S1 (H-326): 4 one-byte fields (0x0008..0x0040),
	// observed 0x0080, 2xf32 0x0800 (wire-before 0x0200), pawn 0x0200,
	// spectated 0x0400, variable list 0x1000. Bit 0x0100 (g&0x01) never occurs
	// in 79 Y11S1 rounds and is rejected so Y11S1 cannot mis-parse Y11S4 pawns.
	ControllerLayoutY11S1
	// ControllerLayoutY11S3 (H-411): inserts a 5th one-byte field at 0x0080,
	// shifting higher bits left by 1: observed 0x0100, 2xf32 0x1000 (wire-before
	// 0x0200/0x0400), optional 8 B 0x0200 (binary E+0x28, unobserved on wire),
	// pawn 0x0400, spectated 0x0800, variable list 0x2000.
	// Verified on 34 Y11S3_Alpha04 rounds (32,630/32,630 exact, 304/304 pawns).
	ControllerLayoutY11S3
	// ControllerLayoutY11S4: removes two one-byte fields relative to Y11S3
	// (3 one-byte fields: 0x0008..0x0020), shifting higher bits right by 2
	// relative to Y11S3 (1 right relative to Y11S1): observed 0x0040,
	// 2xf32 0x0400 (wire-before 0x0100), pawn 0x0100, spectated 0x0200,
	// variable list 0x0800.
	ControllerLayoutY11S4
	// controllerLayoutShifted + n is a season not listed above with n one-byte fields (see shifted.go).
	controllerLayoutShifted ControllerLayout = 100
)

// String returns the human-readable season tag for the layout.
func (l ControllerLayout) String() string {
	switch l {
	case ControllerLayoutY11S1:
		return "Y11S1"
	case ControllerLayoutY11S3:
		return "Y11S3"
	case ControllerLayoutY11S4:
		return "Y11S4"
	default:
		return "unknown"
	}
}

// ControllerListItem is one 9-byte (id, tag) entry in the ControllerChannel
// variable-length list (Y11S1 0x1000 / Y11S3 0x2000 / Y11S4 0x0800).
type ControllerListItem struct {
	ID  uint64
	Tag byte
}

// ControllerElem is one element of a ControllerChannel payload (H-326, H-411).
//
// Seasonal bit layouts (16-bit LE flags = f | g<<8):
//
//	Field             | Y11S1   | Y11S3   | Y11S4
//	------------------+---------+---------+--------
//	one-byte fields   | 08..40  | 08..80  | 08..20
//	observed entity   | 0x0080  | 0x0100  | 0x0040
//	(unobserved gap)  | 0x0100  | 0x0200  | 0x0080
//	pawn ref          | 0x0200  | 0x0400  | 0x0100
//	spectated account | 0x0400  | 0x0800  | 0x0200
//	2 x f32 (8 B)     | 0x0800  | 0x1000  | 0x0400   (serialized before pawn)
//	list (4 + 9*n B)  | 0x1000  | 0x2000  | 0x0800
type ControllerElem struct {
	Tick             int // -1 for the prelude block
	AccountID        uint64
	F, G             byte
	Observed         uint64 // entity observed by this player
	Pawn             uint64 // entity ref of the player's pawn
	SpectatedAccount uint64 // spectated player's account id64
	ListItems        []ControllerListItem
	Layout           ControllerLayout
	hasPawn          bool
	hasSpectated     bool
	hasObserved      bool
}

// HasPawn reports whether the element carries the pawn reference.
func (e *ControllerElem) HasPawn() bool { return e.hasPawn }

// HasObserved reports whether the element carries the observed entity.
func (e *ControllerElem) HasObserved() bool { return e.hasObserved }

// HasSpectated reports whether the element carries the spectated account id64.
func (e *ControllerElem) HasSpectated() bool { return e.hasSpectated }

// ParseControllerLayout reads one ControllerChannel payload under an explicit
// seasonal layout; exact to the last byte or rejected.
func ParseControllerLayout(b []byte, tick int, layout ControllerLayout) ([]ControllerElem, bool) {
	return parseControllerLayout(b, 0, len(b), tick, layout, nil)
}

// ParseControllerY11S1 reads one Y11S1 ControllerChannel payload.
func ParseControllerY11S1(b []byte, tick int) ([]ControllerElem, bool) {
	return parseControllerLayout(b, 0, len(b), tick, ControllerLayoutY11S1, nil)
}

// ParseControllerY11S3 reads one Y11S3 ControllerChannel payload.
func ParseControllerY11S3(b []byte, tick int) ([]ControllerElem, bool) {
	return parseControllerLayout(b, 0, len(b), tick, ControllerLayoutY11S3, nil)
}

// ParseControllerY11S4 reads one Y11S4 ControllerChannel payload.
func ParseControllerY11S4(b []byte, tick int) ([]ControllerElem, bool) {
	return parseControllerLayout(b, 0, len(b), tick, ControllerLayoutY11S4, nil)
}

func parseControllerLayout(b []byte, p, e, tick int, layout ControllerLayout, out []ControllerElem) ([]ControllerElem, bool) {
	n0 := len(out)
	c := &cursor{b: b, p: p, e: e}
	n := c.u8()
	for i := 0; i < n && !c.bad; i++ {
		el := ControllerElem{Tick: tick, Layout: layout}
		el.AccountID = c.u64()
		el.F = byte(c.u8())
		el.G = byte(c.u8())
		if c.bad {
			break
		}
		flags := uint16(el.F) | uint16(el.G)<<8
		switch layout {
		case ControllerLayoutY11S1:
			// g&0xE0 are unused; g&0x01 never occurs in 79 Y11S1 rounds and rejecting
			// it prevents Y11S1 from falsely accepting Y11S4 pawn-bearing records.
			if el.G&0xE1 != 0 {
				c.bad = true
				break
			}
			if el.F&0x08 != 0 {
				c.u8()
			}
			if el.F&0x10 != 0 {
				c.u8()
			}
			if el.F&0x20 != 0 {
				c.u8()
			}
			if el.F&0x40 != 0 {
				c.u8()
			}
			if el.F&0x80 != 0 {
				el.Observed = c.u64()
				el.hasObserved = true
			}
			if el.G&0x08 != 0 {
				c.bytes(8)
			}
			if el.G&0x02 != 0 {
				el.Pawn = c.u64()
				el.hasPawn = true
			}
			if el.G&0x04 != 0 {
				el.SpectatedAccount = c.u64()
				el.hasSpectated = true
			}
			if el.G&0x10 != 0 {
				el.ListItems = readControllerList(c)
			}

		case ControllerLayoutY11S3:
			if flags&0xC000 != 0 {
				c.bad = true
				break
			}
			if flags&0x0008 != 0 {
				c.u8()
			}
			if flags&0x0010 != 0 {
				c.u8()
			}
			if flags&0x0020 != 0 {
				c.u8()
			}
			if flags&0x0040 != 0 {
				c.u8()
			}
			if flags&0x0080 != 0 {
				c.u8()
			}
			if flags&0x0100 != 0 {
				el.Observed = c.u64()
				el.hasObserved = true
			}
			if flags&0x1000 != 0 {
				c.bytes(8)
			}
			if flags&0x0200 != 0 {
				c.bytes(8)
			}
			if flags&0x0400 != 0 {
				el.Pawn = c.u64()
				el.hasPawn = true
			}
			if flags&0x0800 != 0 {
				el.SpectatedAccount = c.u64()
				el.hasSpectated = true
			}
			if flags&0x2000 != 0 {
				el.ListItems = readControllerList(c)
			}

		case ControllerLayoutY11S4:
			if el.F&0x80 != 0 || el.G&0xF0 != 0 {
				c.bad = true
				break
			}
			if el.F&0x08 != 0 {
				c.u8()
			}
			if el.F&0x10 != 0 {
				c.u8()
			}
			if el.F&0x20 != 0 {
				c.u8()
			}
			if el.F&0x40 != 0 {
				el.Observed = c.u64()
				el.hasObserved = true
			}
			if el.G&0x04 != 0 {
				c.bytes(8)
			}
			if el.G&0x01 != 0 {
				el.Pawn = c.u64()
				el.hasPawn = true
			}
			if el.G&0x02 != 0 {
				el.SpectatedAccount = c.u64()
				el.hasSpectated = true
			}
			if el.G&0x08 != 0 {
				el.ListItems = readControllerList(c)
			}

		default:
			readShifted(c, &el, flags, int(layout-controllerLayoutShifted))
		}
		if !c.bad {
			out = append(out, el)
		}
	}
	if c.bad || c.p != e {
		return out[:n0], false
	}
	return out, true
}

func readControllerList(c *cursor) []ControllerListItem {
	cnt := int(c.u32())
	if c.bad || cnt < 0 || cnt > (c.e-c.p)/9 {
		c.bad = true
		return nil
	}
	items := make([]ControllerListItem, cnt)
	for k := 0; k < cnt; k++ {
		id := c.u64()
		tag := byte(c.u8())
		items[k] = ControllerListItem{ID: id, Tag: tag}
	}
	return items
}

// minPlayerSlots is the minimum number of loadout slots (m) of a player SPAWN.
// Players have 23 or 24; some deployed objects (e.g. Flores drones, m = 3) end
// their class chain with the same player hash.
const minPlayerSlots = 10

// playerSpawnRefs collects EntityChannel SPAWN refs whose final class hash is
// the player archetype (0x8FC28A7A), without the deployed objects that share it. Used to disambiguate seasonal
// ControllerChannel bit layouts without false positives.
func playerSpawnRefs(b []byte, f *File) map[uint64]bool {
	out := map[uint64]bool{}
	scanBuf := func(p, e int) {
		if p+2 > e {
			return
		}
		n := int(binary.LittleEndian.Uint16(b[p:]))
		q := p + 2
		for i := 0; i < n && q+16 <= e; i++ {
			ref := binary.LittleEndian.Uint64(b[q:])
			sz := int(binary.LittleEndian.Uint32(b[q+8:]))
			arch := binary.LittleEndian.Uint32(b[q+12:])
			if sz < 4 || q+12+sz > e {
				break
			}
			if arch == 0xFE857361 {
				body := b[q+16 : q+12+sz]
				if len(body) >= 53 {
					cn := int(binary.LittleEndian.Uint32(body[49:]))
					if cn > 0 && 53+4*cn <= len(body) {
						last := binary.LittleEndian.Uint32(body[53+4*(cn-1):])
						mOff := 53 + 4*cn + 12 // asset id u64, u32 0, then [u32 m]
						if last == 0x8FC28A7A && mOff+4 <= len(body) && binary.LittleEndian.Uint32(body[mOff:]) >= minPlayerSlots {
							out[ref] = true
						}
					}
				}
			}
			q += 12 + sz
		}
	}
	for _, bl := range f.Blocks {
		if bl.Len > 0 {
			scanBuf(bl.Off, bl.Off+bl.Len)
		}
	}
	if sc := f.Section(EntityChannel); sc != nil {
		for _, en := range sc.Entries {
			if en.Len > 0 {
				scanBuf(en.Off, en.Off+en.Len)
			}
		}
	}
	return out
}

// DetectControllerLayout selects the single seasonal ControllerChannel layout
// for a framed file. It scores Y11S1, Y11S3, and Y11S4 file-wide by
// (distinct accounts whose pawn ref hits an EntityChannel player SPAWN,
// exact entries read), avoiding per-entry ambiguity across seasons. When none of them finds a
// player's pawn (a newer season), the shifted layouts are tried too.
func DetectControllerLayout(b []byte, f *File) ControllerLayout {
	sc := f.Section(ControllerChannel)
	if sc == nil {
		return ControllerLayoutUnknown
	}
	spawns := playerSpawnRefs(b, f)
	best, pawns := bestLayout(b, f, sc, spawns, []ControllerLayout{
		ControllerLayoutY11S1,
		ControllerLayoutY11S3,
		ControllerLayoutY11S4,
	})
	if pawns <= 0 && len(spawns) > 0 {
		if shifted, n := bestLayout(b, f, sc, spawns, shiftedLayouts()); n > 0 {
			return shifted
		}
	}
	return best
}

// bestLayout returns the candidate that reads the file best, and how many accounts' pawns it finds.
func bestLayout(b []byte, f *File, sc *Section, spawns map[uint64]bool, candidates []ControllerLayout) (ControllerLayout, int) {
	best := ControllerLayoutUnknown
	bestPawns := -1
	bestExact := 0
	var tmp []ControllerElem
	for _, layout := range candidates {
		exact := 0
		accts := map[uint64]bool{}
		pawnAccts := map[uint64]bool{}
		for _, en := range sc.Entries {
			if en.Len == 0 {
				continue
			}
			els, ok := parseControllerLayout(b, en.Off, en.Off+en.Len, en.Tick, layout, tmp[:0])
			if !ok {
				continue
			}
			exact++
			for _, el := range els {
				if el.AccountID != 0 {
					accts[el.AccountID] = true
				}
				if el.hasPawn && spawns[el.Pawn] {
					pawnAccts[el.AccountID] = true
				}
			}
		}
		for _, bl := range f.Blocks {
			if bl.Len == 0 {
				continue
			}
			els, ok := parseControllerLayout(b, bl.Off, bl.Off+bl.Len, preludeTick, layout, tmp[:0])
			if !ok || len(els) == 0 {
				continue
			}
			// Only count a prelude block if its first account matches an account
			// seen in the ControllerChannel stream (or has a direct player SPAWN hit).
			matched := accts[els[0].AccountID]
			if !matched {
				for _, el := range els {
					if el.hasPawn && spawns[el.Pawn] {
						matched = true
						break
					}
				}
			}
			if !matched {
				continue
			}
			exact++
			for _, el := range els {
				if el.hasPawn && spawns[el.Pawn] {
					pawnAccts[el.AccountID] = true
				}
			}
		}
		if exact == 0 {
			continue
		}
		if len(pawnAccts) > bestPawns || (len(pawnAccts) == bestPawns && exact > bestExact) {
			best = layout
			bestPawns = len(pawnAccts)
			bestExact = exact
		}
	}
	return best, bestPawns
}

// ControllerElems returns the ControllerChannel elements of the prelude block
// (Tick = -1) and of every section entry that reads exactly under the file's
// detected seasonal layout (Y11S1, Y11S3, Y11S4, or a shifted one).
func ControllerElems(b []byte, f *File) []ControllerElem {
	sc := f.Section(ControllerChannel)
	if sc == nil {
		return nil
	}
	layout := DetectControllerLayout(b, f)
	if layout == ControllerLayoutUnknown {
		return nil
	}
	var out []ControllerElem
	for _, bl := range f.Blocks {
		if bl.Len == 0 {
			continue
		}
		out, _ = parseControllerLayout(b, bl.Off, bl.Off+bl.Len, preludeTick, layout, out)
	}
	for _, en := range sc.Entries {
		if en.Len == 0 {
			continue
		}
		out, _ = parseControllerLayout(b, en.Off, en.Off+en.Len, en.Tick, layout, out)
	}
	return out
}
