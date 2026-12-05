package recformat

import (
	"encoding/binary"
	"testing"
)

// spawnOf is an EntityChannel payload that makes ref a player's character.
func spawnOf(refs ...uint64) []byte {
	b := binary.LittleEndian.AppendUint16(nil, uint16(len(refs)))
	for _, ref := range refs {
		body := make([]byte, 49)
		body = le32(body, 1, 0x8FC28A7A, 0, 0, 0, 24) // one class, asset id, 0, the loadout's slots
		b = binary.LittleEndian.AppendUint64(b, ref)
		b = le32(b, uint32(4+len(body)), 0xFE857361)
		b = append(b, body...)
	}
	return b
}

// shiftedElem is a ControllerChannel element as a season with n one-byte fields would write it.
func shiftedElem(n int, account, pawn uint64) []byte {
	flags := uint16(1)<<(3+n) | 1<<(3+n+2) | 1<<(3+n+3) // observed, pawn, spectated
	if n > 0 {
		flags |= 1 << 3 // the first one-byte field
	}
	b := []byte{1}
	b = binary.LittleEndian.AppendUint64(b, account)
	b = binary.LittleEndian.AppendUint16(b, flags)
	if n > 0 {
		b = append(b, 0xFF)
	}
	b = binary.LittleEndian.AppendUint64(b, 0xF0000001)
	b = binary.LittleEndian.AppendUint64(b, pawn)
	return binary.LittleEndian.AppendUint64(b, 0)
}

// A season that only changes how many one-byte fields there are is read without being listed.
func TestUnlistedSeason(t *testing.T) {
	const account, pawn = uint64(1001), uint64(0xF0000010)
	for n := 0; n <= maxShift; n++ {
		spawn, elem := spawnOf(pawn), shiftedElem(n, account, pawn)
		b := append(append([]byte{}, spawn...), elem...)
		f := &File{Sections: []Section{
			{Hash: EntityChannel, Entries: []Entry{{Off: 0, Tick: 1, Len: len(spawn)}}},
			{Hash: ControllerChannel, Entries: []Entry{{Off: len(spawn), Tick: 2, Len: len(elem)}}},
		}}
		layout := DetectControllerLayout(b, f)
		if got := PawnsByAccount(ControllerElems(b, f))[account].Pawn; got != pawn {
			t.Errorf("%d one-byte fields: layout %v, character %#x, want %#x", n, layout, got, pawn)
		}
		// the seasons that are listed keep their own layout
		if listed := map[int]ControllerLayout{3: ControllerLayoutY11S4, 4: ControllerLayoutY11S1, 5: ControllerLayoutY11S3}[n]; listed != 0 && layout != listed {
			t.Errorf("%d one-byte fields: layout %v, want %v", n, layout, listed)
		}
	}
}

func FuzzShifted(f *testing.F) {
	f.Add(shiftedElem(6, 1001, 0xF0000010), 6)
	f.Add([]byte{}, 0)
	f.Fuzz(func(t *testing.T, b []byte, n int) {
		ParseControllerLayout(b, 1, controllerLayoutShifted+ControllerLayout(n))
	})
}
