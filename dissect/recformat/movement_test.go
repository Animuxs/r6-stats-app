package recformat

// Copied from r6-rec-reverse format/movement_test.go (MIT), see helpers.go.

import (
	"encoding/binary"
	"math"
	"testing"
)

func le32(b []byte, v ...uint32) []byte {
	for _, x := range v {
		b = binary.LittleEndian.AppendUint32(b, x)
	}
	return b
}

func leF32(b []byte, v ...float32) []byte {
	for _, x := range v {
		b = le32(b, math.Float32bits(x))
	}
	return b
}

// entityPayload is [n u16] + n × [ref u64][size u32][archetype u32][body].
func entityPayload(ref uint64, bodies ...[]byte) []byte {
	b := binary.LittleEndian.AppendUint16(nil, uint16(len(bodies)))
	for _, body := range bodies {
		b = binary.LittleEndian.AppendUint64(b, ref)
		b = le32(b, uint32(4+len(body)), 0xFE857360)
		b = append(b, body...)
	}
	return b
}

func movementFile(prelude, entry []byte) []byte {
	b := le32(nil, uint32(len(prelude)), 0)
	b = append(b, prelude...)
	b = le32(b, 0, 100, 1, 0)
	b = le32(b, EntityChannel, 0, 0)
	b = append(b, 0)
	b = le32(b, 1, 0)
	b = le32(b, 50, uint32(len(entry)), 0)
	return append(b, entry...)
}

func TestPlayerSamples(t *testing.T) {
	const pawn = 0xF0001234
	pos := func(x, y, z float32) []byte { // M=0x80, S=1
		return le32(leF32([]byte{0x80, 0x01}, x, y, z), 0)
	}
	s45 := float32(math.Sin(math.Pi / 8))
	c45 := float32(math.Cos(math.Pi / 8))

	// Every group before the aim: transform with a position and an attachment
	// list, one list item, a P packet, then the D group with the quaternion.
	full := le32(leF32([]byte{0xB8, 0x11}, 1, 2, 3), 0)
	full = append(full, 2)
	full = le32(full, 2, 3)                  // kinds 2 and 3: no payload
	full = append(full, 1, 0, 0, 0, 1, 0x03) // 1 list, 1 item of type 3
	full = le32(full, 0x1234)
	full = append(full, make([]byte, 18+2)...)
	full = append(full, 0x05, 9, 2, 0, 0xAA, 0xBB) // P: S=1|4, flag, len 2
	full = leF32(le32(full, 2), s45, 0, 0, c45)    // pitch +45°

	badItem := append([]byte{0xA8, 0x01}, make([]byte, 16)...)
	badItem = append(badItem, 1, 0, 0, 0, 1, 0x55)                       // unknown list item type
	badItem = append(badItem, make([]byte, 64)...)                       // must not be read as an aim
	notUnit := leF32(le32([]byte{0x08}, 2), 3, 3, 3, 3)                  // not a quaternion
	nan := pos(float32(math.NaN()), 0, 0)                                // not a position
	truncated := []byte{0x80, 0x01, 0, 0}                                // shorter than its mask says
	yaw90 := leF32(le32([]byte{0x08}, 2), 0, 0, 0, 1)                    // identity looks along +Y
	yaw180 := leF32(le32([]byte{0x08}, 2), 0, 0, 2*s45*c45, 2*c45*c45-1) // +90° around Z

	prelude := entityPayload(pawn, pos(0, 0, 0)) // (0,0) is kept
	entry := entityPayload(pawn, full, badItem, notUnit, nan, truncated, yaw90, yaw180)
	b := movementFile(prelude, entry)
	f, ok := Frame(b)
	if !ok {
		t.Fatal("Frame failed")
	}
	got := PlayerSamples(b, f, map[uint64]bool{pawn: true})
	if len(got) != 5 {
		t.Fatalf("got %d samples, want 5: %+v", len(got), got)
	}
	if s := got[0]; s.Tick != -1 || s.Pawn != pawn || !s.HasPos || s.HasAim || s.Pos != [3]float32{} {
		t.Errorf("prelude sample: %+v", s)
	}
	if s := got[1]; s.Tick != 50 || !s.HasPos || s.Pos != [3]float32{1, 2, 3} ||
		!s.HasAim || math.Abs(s.Pitch-45) > 0.01 || math.Abs(s.Yaw-90) > 0.01 {
		t.Errorf("full sample: %+v", s)
	}
	if s := got[2]; !s.HasPos || s.HasAim {
		t.Errorf("an aim was read after an unknown list item: %+v", s)
	}
	if s := got[3]; s.HasPos || !s.HasAim || math.Abs(s.Yaw-90) > 0.01 || math.Abs(s.Pitch) > 0.01 {
		t.Errorf("yaw 90: %+v", s)
	}
	if s := got[4]; math.Abs(math.Abs(s.Yaw)-180) > 0.01 {
		t.Errorf("yaw 180: %+v", s)
	}
	if n := len(PlayerSamples(b, f, map[uint64]bool{pawn + 1: true})); n != 0 {
		t.Errorf("%d samples for another pawn", n)
	}
}
