package dissect

import (
	"math"
	"slices"
	"sort"

	"github.com/redraskal/r6-dissect/dissect/recformat"
	"github.com/rs/zerolog/log"
)

// PositionHz is the most position samples kept per player and per second.
const PositionHz = 5

// RoundPositions is where every player was during a round, for replays, trails and heat maps.
// Times are seconds since the first round timer packet of the recording (the start of the
// preparation phase), positions are in metres in the map's own axes, z up.
type RoundPositions struct {
	Hz int `json:"hz"`
	// Clock is the round timer at each change: [t, seconds shown]. A jump up starts a new
	// phase (preparation, then action).
	Clock    [][2]float64    `json:"clock"`
	Players  []PlayerTrack   `json:"players"`
	Events   []PositionEvent `json:"events"`
	Warnings []string        `json:"warnings,omitempty"`
}

// PlayerTrack is one player's samples: [t, x, y, z, yaw]. A sample is written only when the
// player moved or turned; between two samples the player stayed where the first one says.
// The track of a player who was killed ends at the kill.
// yaw is in degrees, 0 = +x, 90 = +y.
type PlayerTrack struct {
	Username  string       `json:"username"`
	TeamIndex int          `json:"teamIndex"`
	Samples   [][5]float64 `json:"samples"`
}

// PositionEvent is a match feedback event on the same timeline as the samples.
type PositionEvent struct {
	T        float64 `json:"t"`
	Type     string  `json:"type"`
	Username string  `json:"username,omitempty"`
	Target   string  `json:"target,omitempty"`
	Headshot bool    `json:"headshot,omitempty"`
}

type timerMark struct {
	offset  int
	seconds float64
}

// tickAt returns the tick of the section entry holding byte off, -1 for the prelude.
func tickAt(f *recformat.File, off int) (int, bool) {
	for _, bl := range f.Blocks {
		if off >= bl.Off && off < bl.Off+bl.Len {
			return -1, true
		}
	}
	for _, sc := range f.Sections {
		if off < sc.Off || off >= sc.End {
			continue
		}
		i := sort.Search(len(sc.Entries), func(i int) bool { return sc.Entries[i].Off > off }) - 1
		if i >= 0 && off < sc.Entries[i].Off+sc.Entries[i].Len {
			return sc.Entries[i].Tick, true
		}
		return 0, false
	}
	return 0, false
}

// roundClock turns ticks into seconds. The ticks per second come from the round timer:
// the median number of ticks between two timer packets one second apart.
type roundClock struct {
	start int     // tick of t = 0
	rate  float64 // ticks per second
}

func (c roundClock) seconds(tick int) float64 {
	if tick < c.start {
		return 0
	}
	return float64(tick-c.start) / c.rate
}

func newRoundClock(f *recformat.File, marks []timerMark) (roundClock, [][2]float64, bool) {
	type tm struct {
		tick    int
		seconds float64
	}
	var ticks []tm
	for _, m := range marks {
		if t, ok := tickAt(f, m.offset); ok && t >= 0 {
			ticks = append(ticks, tm{t, m.seconds})
		}
	}
	sort.SliceStable(ticks, func(i, j int) bool { return ticks[i].tick < ticks[j].tick })
	// keep the first tick at which each value shows
	kept := ticks[:0]
	for _, t := range ticks {
		if len(kept) == 0 || kept[len(kept)-1].seconds != t.seconds {
			kept = append(kept, t)
		}
	}
	var gaps []float64
	for i := 1; i < len(kept); i++ {
		if kept[i-1].seconds-kept[i].seconds == 1 && kept[i].tick > kept[i-1].tick {
			gaps = append(gaps, float64(kept[i].tick-kept[i-1].tick))
		}
	}
	if len(gaps) < 5 {
		return roundClock{}, nil, false
	}
	slices.Sort(gaps)
	c := roundClock{start: kept[0].tick, rate: gaps[len(gaps)/2]}
	clock := make([][2]float64, len(kept))
	for i, t := range kept {
		clock[i] = [2]float64{round(c.seconds(t.tick), 100), t.seconds}
	}
	return c, clock, true
}

func round(v, n float64) float64 { return math.Round(v*n)/n + 0 }

// matchLastPlayer gives the one player without a character the one character without a player. The
// tenth player is missing from the replay's header, so their account id is read from bytes a new
// season can move. With more than one of either left it would be a guess, and nothing changes.
func (r *Reader) matchLastPlayer(pawns map[uint64]recformat.PawnVote) {
	taken := map[uint64]bool{}
	last := -1
	for i, p := range r.Header.Players {
		if p.ID != 0 && pawns[p.ID].Pawn != 0 {
			taken[p.ID] = true
		} else if last >= 0 {
			return
		} else {
			last = i
		}
	}
	var account uint64
	for id := range pawns {
		if id == 0 || taken[id] {
			continue
		}
		if account != 0 {
			return
		}
		account = id
	}
	if last >= 0 && account != 0 {
		r.Header.Players[last].ID = account
	}
}

func (r *Reader) readPositions() *RoundPositions {
	out := &RoundPositions{Hz: PositionHz, Clock: [][2]float64{}, Players: []PlayerTrack{}, Events: []PositionEvent{}}
	warn := func(msg string) {
		out.Warnings = append(out.Warnings, msg)
		log.Debug().Str("warning", msg).Msg("positions")
	}
	f, ok := recformat.Frame(r.b)
	if !ok {
		warn("the replay does not have the layout positions are read from (seasons before Y11, or a new one)")
		return out
	}
	clock, marks, ok := newRoundClock(f, r.timerMarks)
	if !ok {
		warn("no round timer to put times on the positions")
		return out
	}
	out.Clock = marks

	pawns := recformat.PawnsByAccount(recformat.ControllerElems(r.b, f))
	r.matchLastPlayer(pawns)
	byPawn := map[uint64]int{} // pawn -> index in out.Players
	shared := map[uint64]bool{}
	set := map[uint64]bool{}
	for _, p := range r.Header.Players {
		pawn := pawns[p.ID].Pawn
		if p.ID == 0 || pawn == 0 {
			warn("no character found for " + p.Username)
			continue
		}
		if _, dup := byPawn[pawn]; dup {
			shared[pawn] = true
		}
		byPawn[pawn] = len(out.Players)
		set[pawn] = true
		out.Players = append(out.Players, PlayerTrack{Username: p.Username, TeamIndex: p.TeamIndex, Samples: [][5]float64{}})
	}
	for pawn := range shared {
		warn("several players share one character: their positions are left out")
		delete(set, pawn)
	}

	type state struct {
		row     [5]float64
		hasPos  bool
		pending bool
		bin     int
	}
	states := make([]state, len(out.Players))
	for _, s := range recformat.PlayerSamples(r.b, f, set) {
		i := byPawn[s.Pawn]
		st := &states[i]
		t := clock.seconds(s.Tick)
		bin := int(t * PositionHz)
		if st.pending && bin != st.bin {
			out.Players[i].Samples = append(out.Players[i].Samples, st.row)
			st.pending = false
		}
		if s.HasPos {
			st.hasPos = true
			st.row[1], st.row[2], st.row[3] = round(float64(s.Pos[0]), 100), round(float64(s.Pos[1]), 100), round(float64(s.Pos[2]), 100)
		}
		if s.HasAim {
			st.row[4] = round(s.Yaw, 10)
		}
		st.row[0], st.bin, st.pending = round(t, 100), bin, st.hasPos
	}
	for i := range states {
		if states[i].pending {
			out.Players[i].Samples = append(out.Players[i].Samples, states[i].row)
		}
		if len(out.Players[i].Samples) == 0 {
			warn("no position found for " + out.Players[i].Username)
		}
	}

	for _, u := range r.MatchFeedback {
		if u.offset == 0 {
			continue
		}
		tick, ok := tickAt(f, u.offset)
		if !ok {
			continue
		}
		e := PositionEvent{T: round(clock.seconds(tick), 100), Type: u.Type.String(), Username: u.Username, Target: u.Target}
		if u.Headshot != nil {
			e.Headshot = *u.Headshot
		}
		out.Events = append(out.Events, e)
	}
	sort.SliceStable(out.Events, func(i, j int) bool { return out.Events[i].T < out.Events[j].T })

	// a dead player's body slides a few metres as it falls: their track ends where they died, killed
	// (the kill's target) or not (a death's username: a fall, their own explosive)
	died := map[string]float64{}
	for _, e := range out.Events {
		who := ""
		switch e.Type {
		case Kill.String():
			who = e.Target
		case Death.String():
			who = e.Username
		}
		if _, ok := died[who]; who != "" && !ok {
			died[who] = e.T
		}
	}
	for i, pl := range out.Players {
		if t, ok := died[pl.Username]; ok {
			n := sort.Search(len(pl.Samples), func(k int) bool { return pl.Samples[k][0] > t })
			out.Players[i].Samples = pl.Samples[:n]
		}
	}
	return out
}
