package recformat

import (
	"encoding/binary"
	"math"
)

// PlayerSample is one position and / or aim write of a player pawn.
type PlayerSample struct {
	Tick   int // -1 for the prelude
	Pawn   uint64
	HasPos bool
	Pos    [3]float32 // metres, world axes, Z up (H-201)
	HasAim bool
	Yaw    float64 // degrees, 0 = +X, counter-clockwise (H-209)
	Pitch  float64 // degrees, positive = up
}

// playerListItemSize is the payload size of each list item type (H-204).
var playerListItemSize = map[int]int{0x00: 36, 0x04: 36, 0x03: 18, 0x07: 18, 0x0B: 22}

// PlayerSamples returns, in file order, the positions (transform group, H-201 /
// H-202) and the aim quaternions (D group bit 1, H-209) written by the
// EntityChannel updates of the given pawns (see PawnsByAccount).
//
// A value is returned only when every group before it reads without error.
// Positions are raw and unfiltered. On 79 Y11S1 rounds (1 587 261 positions) no
// two consecutive positions of a pawn are more than 3 m apart and no placeholder
// position was seen: points near (0,0) are real.
func PlayerSamples(b []byte, f *File, pawns map[uint64]bool) []PlayerSample {
	var out []PlayerSample
	WalkEntities(b, f, func(r EntityRecord) {
		if r.Kind != 0x60 || !pawns[r.Ref] {
			return
		}
		if s, ok := playerUpdate(r.Payload, 4, len(r.Payload)); ok {
			s.Tick, s.Pawn = r.Tick, r.Ref
			out = append(out, s)
		}
	})
	return out
}

// playerUpdate reads an update body [M u8] + groups 0x80, 0x40, 0x20, 0x10, 0x08.
func playerUpdate(b []byte, p, e int) (s PlayerSample, ok bool) {
	c := &cursor{b: b, p: p, e: e}
	m := c.u8()
	if c.bad || m&0x03 != 0 {
		return s, false
	}
	if m&0x80 != 0 {
		t := readTransform(c)
		if c.bad {
			return s, false
		}
		s.Pos, s.HasPos = t.Pos, t.HasPos
	}
	if m&0x08 != 0 {
		if m&0x40 != 0 {
			c.bytes(12)
		}
		if m&0x20 != 0 {
			skipPlayerLists(c)
		}
		if m&0x10 != 0 {
			skipPlayerPacket(c)
		}
		if mask := c.u32(); !c.bad && mask&2 != 0 && c.need(16) {
			if q, unit := readUnitQuat(b, c.p); unit {
				s.Yaw, s.Pitch = quatAngles(q)
				s.HasAim = true
			}
		}
	}
	return s, s.HasPos || s.HasAim
}

// skipPlayerLists skips the list group (H-203).
func skipPlayerLists(c *cursor) {
	n := c.u8()
	for i := 0; i < n && !c.bad; i++ {
		c.bytes(3)
		k := c.u8()
		for j := 0; j < k && !c.bad; j++ {
			t := c.u8()
			c.u32()
			size, known := playerListItemSize[t]
			if !known {
				c.bad = true
				return
			}
			c.bytes(size)
		}
		c.bytes(2)
	}
}

// skipPlayerPacket skips the P packet (H-206, H-231, H-233).
func skipPlayerPacket(c *cursor) {
	s := c.u8()
	if s&^0x1F != 0 {
		c.bad = true
		return
	}
	if s&1 != 0 {
		c.u8()
	}
	if s&2 != 0 {
		c.bytes(8 * c.u8())
	}
	if s&4 != 0 {
		if v := c.bytes(2); v != nil {
			c.bytes(int(binary.LittleEndian.Uint16(v)))
		}
	}
	if s&8 != 0 {
		c.bytes(12 * c.u8())
	}
	if s&16 != 0 {
		c.bytes(15 * c.u8())
	}
}

// quatAngles returns the yaw and pitch of the forward vector rotate((0,1,0), q).
func quatAngles(q [4]float32) (yaw, pitch float64) {
	x, y, z, w := float64(q[0]), float64(q[1]), float64(q[2]), float64(q[3])
	fx := 2 * (x*y - w*z)
	fy := 1 - 2*(x*x+z*z)
	fz := math.Max(-1, math.Min(1, 2*(y*z+w*x)))
	if math.Abs(fx)+math.Abs(fy) > 1e-4 {
		yaw = math.Atan2(fy, fx) * 180 / math.Pi
	}
	return yaw, math.Asin(fz) * 180 / math.Pi
}
