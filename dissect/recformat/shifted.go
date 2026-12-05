package recformat

// Not from r6-rec-reverse: the ControllerChannel layouts of seasons it doesn't list yet.
//
// Its three layouts are one layout with a different number of one-byte fields (Y11S1 4, Y11S3 5,
// Y11S4 3), which moves every later field's bit. A season that only changes that number again is
// read by trying each one.

// maxShift is the most one-byte fields whose later fields still fit in the 16 flag bits.
const maxShift = 7

func shiftedLayouts() []ControllerLayout {
	out := make([]ControllerLayout, 0, maxShift+1)
	for n := 0; n <= maxShift; n++ {
		out = append(out, controllerLayoutShifted+ControllerLayout(n))
	}
	return out
}

// readShifted reads the fields after an element's flags, with n one-byte fields.
func readShifted(c *cursor, el *ControllerElem, flags uint16, n int) {
	if n < 0 || n > maxShift {
		c.bad = true
		return
	}
	bit := func(i int) bool { return flags&(1<<(3+n+i)) != 0 }
	// bit 1 is the gap no season has been seen to use, and nothing comes after the list's bit
	if bit(1) || flags>>(3+n+6) != 0 {
		c.bad = true
		return
	}
	for i := 0; i < n; i++ {
		if flags&(1<<(3+i)) != 0 {
			c.u8()
		}
	}
	if bit(0) {
		el.Observed = c.u64()
		el.hasObserved = true
	}
	if bit(4) {
		c.bytes(8)
	}
	if bit(2) {
		el.Pawn = c.u64()
		el.hasPawn = true
	}
	if bit(3) {
		el.SpectatedAccount = c.u64()
		el.hasSpectated = true
	}
	if bit(5) {
		el.ListItems = readControllerList(c)
	}
}
