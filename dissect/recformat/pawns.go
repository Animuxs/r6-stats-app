package recformat

// Copied from r6-rec-reverse format/players.go (MIT), see helpers.go.

// PawnVote is the pawn most often referenced for an account and its count.
type PawnVote struct {
	Pawn  uint64
	Votes int
}

// PawnsByAccount returns, for each account id64, the pawn of its
// ControllerChannel elements with g&0x02 (the most frequent one; ties go to
// the lowest ref).
func PawnsByAccount(ctrl []ControllerElem) map[uint64]PawnVote {
	votes := map[uint64]map[uint64]int{}
	for _, el := range ctrl {
		if !el.HasPawn() || el.Pawn == 0 {
			continue
		}
		m := votes[el.AccountID]
		if m == nil {
			m = map[uint64]int{}
			votes[el.AccountID] = m
		}
		m[el.Pawn]++
	}
	out := make(map[uint64]PawnVote, len(votes))
	for id, m := range votes {
		var best PawnVote
		for pawn, n := range m {
			if n > best.Votes || (n == best.Votes && pawn < best.Pawn) {
				best = PawnVote{pawn, n}
			}
		}
		out[id] = best
	}
	return out
}
