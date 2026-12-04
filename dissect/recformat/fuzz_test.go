package recformat

// Replays come from players' own folders and the web page: whatever their bytes, reading positions
// from them must not panic (go test -fuzz=FuzzDecode ./dissect/recformat/ to look for longer).

import "testing"

func FuzzDecode(f *testing.F) {
	const pawn = 0xF0001234
	pos := le32(leF32([]byte{0x80, 0x01}, 1, 2, 3), 0)
	aim := leF32(le32([]byte{0x08}, 2), 0, 0, 0, 1)
	f.Add(movementFile(entityPayload(pawn, pos), entityPayload(pawn, pos, aim)))
	f.Add(movementFile(entityPayload(pawn, pos), entityPayload(pawn, []byte{0x80, 0x01, 0, 0})))
	f.Add(movementFile(nil, nil))
	f.Fuzz(func(t *testing.T, b []byte) {
		file, ok := Frame(b)
		if !ok {
			return
		}
		pawns := map[uint64]bool{pawn: true}
		for _, v := range PawnsByAccount(ControllerElems(b, file)) {
			pawns[v.Pawn] = true
		}
		PlayerSamples(b, file, pawns)
		WalkEntities(b, file, func(e EntityRecord) { DecodeEntityTransform(e.Payload) })
	})
}

func FuzzController(f *testing.F) {
	f.Add([]byte{}, 0)
	f.Add(le32(nil, 1, 0, 0, 0, 0, 0, 0, 0), 100)
	f.Add(append(le32(nil, 2, 0xFFFFFFFF, 0x7FFFFFFF), make([]byte, 64)...), -1)
	f.Fuzz(func(t *testing.T, b []byte, tick int) {
		ParseControllerY11S1(b, tick)
		ParseControllerY11S3(b, tick)
		ParseControllerY11S4(b, tick)
	})
}
