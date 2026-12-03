package recformat

import "encoding/binary"

// EntityRecord is one record of EntityChannel: 0x61 / 0x62 create an entity,
// 0x60 updates it, 0x63 removes it.
type EntityRecord struct {
	Tick    int // -1 for the prelude
	Ref     uint64
	Kind    byte   // low byte of the archetype: 0x60, 0x61, 0x62, 0x63
	Payload []byte // starts at the 4-byte archetype
}

// WalkEntities calls fn for each record, in file order.
func WalkEntities(b []byte, f *File, fn func(EntityRecord)) {
	scan := func(p, e, tick int) {
		if p+2 > e {
			return
		}
		n := int(binary.LittleEndian.Uint16(b[p:]))
		q := p + 2
		for i := 0; i < n && q+16 <= e; i++ {
			size := int(binary.LittleEndian.Uint32(b[q+8:]))
			arch := binary.LittleEndian.Uint32(b[q+12:])
			end := q + 12 + size
			if arch&0xFFFFFF00 != 0xFE857300 || size < 4 || end > e {
				return
			}
			fn(EntityRecord{Tick: tick, Ref: binary.LittleEndian.Uint64(b[q:]), Kind: byte(arch), Payload: b[q+12 : end]})
			q = end
		}
	}
	for _, bl := range f.Blocks {
		scan(bl.Off, bl.Off+bl.Len, preludeTick)
	}
	if sc := f.Section(EntityChannel); sc != nil {
		for _, en := range sc.Entries {
			scan(en.Off, en.Off+en.Len, en.Tick)
		}
	}
}

// EntityTransform is the transform group (M&0x80) of an update (H-201, H-202, H-232).
type EntityTransform struct {
	HasPos  bool
	Pos     [3]float32
	HasQuat bool
	Quat    [4]float32
	HasFlag bool
	Flag    byte // S&4. On objects: 1 = placed, 0 = not (or no longer)
	HasWord bool
	Word    uint16 // S&8. On the hatches of the map: 0x8000 = intact
	Attach  bool   // the update attaches the entity to another one
	Detach  bool
}

// DecodeEntityTransform reads the transform group of an update record, ok = false
// if there is none or if it does not read without error.
func DecodeEntityTransform(payload []byte) (EntityTransform, bool) {
	if len(payload) < 6 || binary.LittleEndian.Uint32(payload) != 0xFE857360 || payload[4]&0x80 == 0 {
		return EntityTransform{}, false
	}
	c := &cursor{b: payload, p: 5, e: len(payload)}
	t := readTransform(c)
	return t, !c.bad
}

func readTransform(c *cursor) (t EntityTransform) {
	s := c.u8()
	if s&0xE0 != 0 {
		c.bad = true
		return
	}
	if s&1 != 0 {
		if v := c.bytes(16); v != nil {
			t.Pos = [3]float32{f32(v, 0), f32(v, 4), f32(v, 8)}
			t.HasPos = validWorldPos(t.Pos[0], t.Pos[1], t.Pos[2])
		}
	}
	if s&2 != 0 {
		if v := c.bytes(16); v != nil {
			t.Quat = [4]float32{f32(v, 0), f32(v, 4), f32(v, 8), f32(v, 12)}
			t.HasQuat = true
		}
	}
	if s&4 != 0 {
		t.Flag, t.HasFlag = byte(c.u8()), true
	}
	if s&8 != 0 {
		if v := c.bytes(2); v != nil {
			t.Word, t.HasWord = binary.LittleEndian.Uint16(v), true
		}
	}
	if s&0x10 != 0 {
		n := c.u8()
		for i := 0; i < n && !c.bad; i++ {
			switch c.u32() {
			case 0:
				c.bytes(32)
				a, z := c.u8(), c.u8()
				if a == 1 && z == 0 {
					c.bytes(64)
				}
				t.Attach = true
			case 1:
				c.bytes(80)
				t.Attach = true
			case 2:
				t.Detach = true
			case 3:
			default:
				c.bad = true
			}
		}
	}
	return
}
