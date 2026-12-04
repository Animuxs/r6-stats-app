package dissect

import (
	"bytes"
	"encoding/binary"
	"io"
	"math/rand"
	"os"
	"path/filepath"
	"testing"

	"github.com/klauspost/compress/zstd"
)

func frame(t *testing.T, payload []byte) []byte {
	t.Helper()
	enc, err := zstd.NewWriter(nil)
	if err != nil {
		t.Fatal(err)
	}
	defer enc.Close()
	return enc.EncodeAll(payload, nil)
}

// a frame header saying it holds n bytes (single segment, 8-byte content size), and a last empty block
func claims(n uint64) []byte {
	b := append([]byte{}, zstdMagic...)
	b = append(b, 0xE0)
	b = binary.LittleEndian.AppendUint64(b, n)
	return append(b, 0x01, 0x00, 0x00)
}

func TestDecodedSize(t *testing.T) {
	rng := rand.New(rand.NewSource(1))
	a, b := make([]byte, 21000), make([]byte, 50000) // random: they don't shrink much, as replays don't
	rng.Read(a)
	rng.Read(b)
	file := append(append(append([]byte("header and other bytes"), frame(t, a)...), 0, 1, 2), frame(t, b)...)
	if got := decodedSize(file); got != len(a)+len(b) {
		t.Errorf("two frames: %d, want %d", got, len(a)+len(b))
	}
	if got := decodedSize([]byte("no frames here")); got != 0 {
		t.Errorf("no frames: %d, want 0", got)
	}
	if got := decodedSize(append(append([]byte{}, zstdMagic...), 0xE0)); got != 0 {
		t.Errorf("a cut-off header: %d, want 0", got)
	}
	// sizes no replay of this length could hold: no size to start with, rather than a huge one
	pad := make([]byte, 1000)
	for _, n := range []uint64{1 << 62, ^uint64(0), uint64(len(pad)+12) * maxDecodedRatio * 2} {
		if got := decodedSize(append(claims(n), pad...)); got != 0 {
			t.Errorf("a frame claiming %d bytes: %d, want 0", n, got)
		}
	}
	// many frames each within reason, together too much
	var many []byte
	for i := 0; i < 40; i++ {
		many = append(many, claims(1000)...)
	}
	if got := decodedSize(many); got != 0 {
		t.Errorf("40 frames of 1000 bytes in %d bytes: %d, want 0", len(many), got)
	}
	if got := decodedSize(append(claims(100), pad...)); got != 100 {
		t.Errorf("a frame claiming 100 bytes: %d, want 100", got)
	}
}

func TestSizeOf(t *testing.T) {
	data := []byte("a replay's bytes")
	path := filepath.Join(t.TempDir(), "R01.rec")
	if err := os.WriteFile(path, data, 0o600); err != nil {
		t.Fatal(err)
	}
	f, err := os.Open(path)
	if err != nil {
		t.Fatal(err)
	}
	defer f.Close()
	for name, c := range map[string]struct {
		in   io.Reader
		want int
	}{
		"a file":              {f, len(data)},
		"bytes":               {bytes.NewReader(data), len(data)},
		"a reader of unknown": {io.MultiReader(bytes.NewReader(data)), 0},
	} {
		if got := sizeOf(c.in); got != c.want {
			t.Errorf("%s: %d, want %d", name, got, c.want)
		}
	}
}

func TestReadAll(t *testing.T) {
	data := bytes.Repeat([]byte("0123456789"), 1000)
	for _, size := range []int{0, len(data), 10, len(data) * 3} {
		got, err := readAll(io.MultiReader(bytes.NewReader(data)), size)
		if err != nil || !bytes.Equal(got, data) {
			t.Fatalf("size %d: %d bytes read (%v), want all %d", size, len(got), err, len(data))
		}
	}
	// the right size: one buffer, never grown
	got, _ := readAll(io.MultiReader(bytes.NewReader(data)), len(data))
	if cap(got) != len(data)+bytes.MinRead {
		t.Errorf("read into %d bytes, want one buffer of %d", cap(got), len(data)+bytes.MinRead)
	}
}

// whatever the bytes, no panic, and no size beyond what a replay of their length could hold
func FuzzDecodedSize(f *testing.F) {
	f.Add(claims(100))
	f.Add(append(claims(1<<40), make([]byte, 64)...))
	f.Add(zstdMagic)
	f.Fuzz(func(t *testing.T, b []byte) {
		if got := decodedSize(b); got < 0 || got > len(b)*maxDecodedRatio {
			t.Fatalf("%d bytes: %d", len(b), got)
		}
	})
}
