// Package recformat reads player positions from decompressed Y11 replays.
//
// The framing (stream.go), entity walk (entities.go), player updates
// (movement.go) and ControllerChannel player table (controller.go, pawns.go)
// are copied from r6-rec-reverse by SorrowXXX and contributors (MIT, see
// LICENSE-r6-rec-reverse in this directory), commit 328578a. Only the package
// name changed; this file holds the small helpers they share there.
package recformat

import (
	"encoding/binary"
	"math"
)

const (
	maxWorldCoordM = 10000.0
	preludeTick    = -1
)

func validWorldPos(x, y, z float32) bool {
	return !math.IsNaN(float64(x)) && !math.IsInf(float64(x), 0) &&
		!math.IsNaN(float64(y)) && !math.IsInf(float64(y), 0) &&
		!math.IsNaN(float64(z)) && !math.IsInf(float64(z), 0) &&
		math.Abs(float64(x)) <= maxWorldCoordM &&
		math.Abs(float64(y)) <= maxWorldCoordM &&
		math.Abs(float64(z)) <= maxWorldCoordM
}

func f32(b []byte, off int) float32 {
	return math.Float32frombits(binary.LittleEndian.Uint32(b[off:]))
}

func readUnitQuat(b []byte, off int) ([4]float32, bool) {
	if off < 0 || off+16 > len(b) {
		return [4]float32{}, false
	}
	qx, qy, qz, qw := f32(b, off), f32(b, off+4), f32(b, off+8), f32(b, off+12)
	for _, v := range [4]float32{qx, qy, qz, qw} {
		if math.IsNaN(float64(v)) || math.IsInf(float64(v), 0) {
			return [4]float32{}, false
		}
	}
	m2 := float64(qx)*float64(qx) + float64(qy)*float64(qy) + float64(qz)*float64(qz) + float64(qw)*float64(qw)
	if m2 < 0.90 || m2 > 1.10 {
		return [4]float32{}, false
	}
	inv := float32(1.0 / math.Sqrt(m2))
	return [4]float32{qx * inv, qy * inv, qz * inv, qw * inv}, true
}
