package dissect

import (
	"encoding/binary"
	"math"
	"os"
	"path/filepath"
	"testing"

	"github.com/redraskal/r6-dissect/dissect/recformat"
)

func le32s(b []byte, v ...uint32) []byte {
	for _, x := range v {
		b = binary.LittleEndian.AppendUint32(b, x)
	}
	return b
}

// fakeEntry is one section entry of a fake replay.
type fakeEntry struct {
	tick    uint32
	payload []byte
}

// fakeReplay frames an empty prelude and the given sections the way Y11 replays are, and
// returns where each entry's payload starts.
func fakeReplay(sections map[uint32][]fakeEntry, order []uint32) ([]byte, map[uint32][]int) {
	b := le32s(nil, 0, 0)      // one prelude block, empty
	b = le32s(b, 0, 100, 1, 0) // end of the prelude: 0, N, block count, 0
	offs := map[uint32][]int{}
	for _, h := range order {
		entries := sections[h]
		b = le32s(b, h, 0, 0)
		b = append(b, 0)
		b = le32s(b, uint32(len(entries)), 0)
		for _, e := range entries {
			b = le32s(b, e.tick, uint32(len(e.payload)), 0)
			offs[h] = append(offs[h], len(b))
			b = append(b, e.payload...)
		}
	}
	return b, offs
}

// pawnMove is an entity update of ref with a position (M=0x80, S=1).
func pawnMove(ref uint64, x, y, z float32) []byte {
	body := []byte{0x80, 0x01}
	for _, v := range []float32{x, y, z} {
		body = le32s(body, math.Float32bits(v))
	}
	body = le32s(body, 0)
	b := binary.LittleEndian.AppendUint16(nil, 1)
	b = binary.LittleEndian.AppendUint64(b, ref)
	b = le32s(b, uint32(4+len(body)), 0xFE857360)
	return append(b, body...)
}

// controllerElem is a Y11S1 ControllerChannel element tying account to pawn.
func controllerElem(account, pawn uint64) []byte {
	b := []byte{1}
	b = binary.LittleEndian.AppendUint64(b, account)
	b = append(b, 0xA1, 0x06, 0xFF) // f: observed + h, g: pawn + spectated
	b = binary.LittleEndian.AppendUint64(b, 0xF0000001)
	b = binary.LittleEndian.AppendUint64(b, pawn)
	return binary.LittleEndian.AppendUint64(b, 0)
}

func TestReadPositions(t *testing.T) {
	const (
		hud     = 0x0BDD8FA9
		alice   = uint64(1001)
		bob     = uint64(1002)
		aliceID = uint64(0xF0000010)
		bobID   = uint64(0xF0000020)
	)
	// the round timer: 45..40 in preparation (60 ticks a second from tick 100), then 180..175
	var timer []fakeEntry
	var marks []float64
	for i := 0; i < 6; i++ {
		timer = append(timer, fakeEntry{uint32(100 + 60*i), le32s([]byte{0x1F, 0x07, 0xEF, 0xC9, 0x04}, uint32(45-i))})
		marks = append(marks, float64(45-i))
	}
	for i := 0; i < 6; i++ {
		timer = append(timer, fakeEntry{uint32(460 + 60*i), le32s([]byte{0x1F, 0x07, 0xEF, 0xC9, 0x04}, uint32(180-i))})
		marks = append(marks, float64(180-i))
	}
	entities := []fakeEntry{
		{100, pawnMove(aliceID, 1, 2, 0)},
		{103, pawnMove(aliceID, 1.1, 2, 0)}, // same 0.2 s bin: replaces the one before
		{130, pawnMove(aliceID, 3, 2, 0)},
		{160, pawnMove(bobID, -4, 5, 3.2)},
		{640, pawnMove(bobID, -9, 5, 3.2)}, // after bob's death at 8 s: left out
		{700, pawnMove(aliceID, 6, 2, 0)},
		{730, pawnMove(aliceID, 6.5, 2, 0)}, // after alice's own death at 10 s: left out
	}
	b, offs := fakeReplay(map[uint32][]fakeEntry{
		recformat.EntityChannel:     entities,
		recformat.ControllerChannel: {{90, append(controllerElem(alice, aliceID), controllerElem(bob, bobID)[1:]...)}},
		hud:                         timer,
	}, []uint32{recformat.EntityChannel, recformat.ControllerChannel, hud})
	// the controller entry above holds 2 elements: fix its count byte
	b[offs[recformat.ControllerChannel][0]] = 2

	r := &Reader{b: b, TrackPositions: true}
	for i, off := range offs[hud] {
		r.timerMarks = append(r.timerMarks, timerMark{off + 5, marks[i]})
	}
	r.Header.Players = []Player{{ID: alice, Username: "alice", TeamIndex: 0}, {ID: bob, Username: "bob", TeamIndex: 1}}
	r.MatchFeedback = []MatchUpdate{
		{Type: Kill, Username: "alice", Target: "bob", offset: offs[hud][8]},
		{Type: Death, Username: "alice", offset: offs[hud][10]},
		{Type: Other, Message: "no offset"},
	}

	p := r.readPositions()
	if len(p.Warnings) != 0 {
		t.Fatalf("warnings: %v", p.Warnings)
	}
	if len(p.Clock) != 12 || p.Clock[0] != [2]float64{0, 45} || p.Clock[6] != [2]float64{6, 180} {
		t.Errorf("clock: %v", p.Clock)
	}
	if len(p.Players) != 2 || p.Players[0].Username != "alice" || p.Players[1].TeamIndex != 1 {
		t.Fatalf("players: %+v", p.Players)
	}
	want := [][5]float64{{0.05, 1.1, 2, 0, 0}, {0.5, 3, 2, 0, 0}, {10, 6, 2, 0, 0}}
	if got := p.Players[0].Samples; len(got) != len(want) || got[0] != want[0] || got[1] != want[1] || got[2] != want[2] {
		t.Errorf("alice: %v, want %v", got, want)
	}
	if got := p.Players[1].Samples; len(got) != 1 || got[0] != [5]float64{1, -4, 5, 3.2, 0} {
		t.Errorf("bob: %v", got)
	}
	if len(p.Events) != 2 || p.Events[0] != (PositionEvent{T: 8, Type: "Kill", Username: "alice", Target: "bob"}) ||
		p.Events[1] != (PositionEvent{T: 10, Type: "Death", Username: "alice"}) {
		t.Errorf("events: %+v", p.Events)
	}
}

// The tenth player's account id can be misread in a new season: they get the one character left.
func TestMatchLastPlayer(t *testing.T) {
	pawns := map[uint64]recformat.PawnVote{1: {Pawn: 11}, 2: {Pawn: 12}, 3: {Pawn: 13}}
	for _, c := range []struct {
		name      string
		ids, want []uint64
	}{
		{"one misread", []uint64{1, 2, 999}, []uint64{1, 2, 3}},
		{"one missing", []uint64{1, 0, 3}, []uint64{1, 2, 3}},
		{"none", []uint64{3, 2, 1}, []uint64{3, 2, 1}},
		{"two: a guess", []uint64{1, 998, 999}, []uint64{1, 998, 999}},
		{"two characters left: a guess", []uint64{1, 999}, []uint64{1, 999}},
	} {
		r := &Reader{}
		for _, id := range c.ids {
			r.Header.Players = append(r.Header.Players, Player{ID: id})
		}
		r.matchLastPlayer(pawns)
		for i, p := range r.Header.Players {
			if p.ID != c.want[i] {
				t.Errorf("%s: player %d has id %d, want %d", c.name, i, p.ID, c.want[i])
			}
		}
	}
}

// Replays from before Y11 have another layout: no positions, a warning, and nothing else changes.
func TestReadPositionsOldSeason(t *testing.T) {
	files, _ := filepath.Glob("test/data/replays/valid/*/*.rec")
	if len(files) == 0 {
		t.Skip("no test replays")
	}
	f, err := os.Open(files[0])
	if err != nil {
		t.Fatal(err)
	}
	defer f.Close()
	r, err := NewReader(f)
	if err != nil {
		t.Fatal(err)
	}
	r.TrackPositions = true
	if err := r.Read(); !Ok(err) {
		t.Fatal(err)
	}
	if r.Positions == nil || len(r.Positions.Players) != 0 || len(r.Positions.Warnings) == 0 {
		t.Errorf("positions: %+v", r.Positions)
	}
}
