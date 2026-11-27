package domain

import (
	"encoding/binary"
	"encoding/hex"
	"math/bits"
)

// Keccak256 computes Ethereum's original Keccak-256 hash (padding byte 0x01, NOT NIST SHA3-256 0x06).
// Pure standard-library implementation so ABI topic0 signatures match Ethereum mainnet exactly with zero external deps.
func Keccak256(data []byte) [32]byte {
	const rate = 136 // (1600 - 2*256) / 8
	var state [25]uint64

	// Absorb full rate blocks
	offset := 0
	for len(data)-offset >= rate {
		for i := 0; i < rate/8; i++ {
			state[i] ^= binary.LittleEndian.Uint64(data[offset+i*8 : offset+(i+1)*8])
		}
		keccakF1600(&state)
		offset += rate
	}

	// Pad remaining bytes with Ethereum Keccak domain separator 0x01 ... 0x80
	var buf [rate]byte
	rem := len(data) - offset
	copy(buf[:rem], data[offset:])
	buf[rem] = 0x01
	buf[rate-1] |= 0x80

	for i := 0; i < rate/8; i++ {
		state[i] ^= binary.LittleEndian.Uint64(buf[i*8 : (i+1)*8])
	}
	keccakF1600(&state)

	var out [32]byte
	for i := 0; i < 4; i++ {
		binary.LittleEndian.PutUint64(out[i*8:(i+1)*8], state[i])
	}
	return out
}

// Keccak256Hex computes 0x-prefixed lowercase Keccak-256 hex digest.
func Keccak256Hex(data []byte) string {
	h := Keccak256(data)
	return "0x" + hex.EncodeToString(h[:])
}

var keccakRC = [24]uint64{
	0x0000000000000001, 0x0000000000008082, 0x800000000000808a, 0x8000000080008000,
	0x000000000000808b, 0x0000000080000001, 0x8000000080008081, 0x8000000000008009,
	0x000000000000008a, 0x0000000000000088, 0x0000000080008009, 0x000000008000000a,
	0x000000008000808b, 0x800000000000008b, 0x8000000000008089, 0x8000000000008003,
	0x8000000000008002, 0x8000000000000080, 0x000000000000800a, 0x800000008000000a,
	0x8000000080008081, 0x8000000000008080, 0x0000000080000001, 0x8000000080008008,
}

var keccakRot = [25]int{
	0, 1, 62, 28, 27,
	36, 44, 6, 55, 20,
	3, 10, 43, 25, 39,
	41, 45, 15, 21, 8,
	18, 2, 61, 56, 14,
}

func keccakF1600(a *[25]uint64) {
	var c, d [5]uint64
	var b [25]uint64

	for round := 0; round < 24; round++ {
		// Theta
		for x := 0; x < 5; x++ {
			c[x] = a[x] ^ a[x+5] ^ a[x+10] ^ a[x+15] ^ a[x+20]
		}
		for x := 0; x < 5; x++ {
			d[x] = c[(x+4)%5] ^ bits.RotateLeft64(c[(x+1)%5], 1)
		}
		for i := 0; i < 25; i++ {
			a[i] ^= d[i%5]
		}

		// Rho and Pi
		for y := 0; y < 5; y++ {
			for x := 0; x < 5; x++ {
				idx := x + 5*y
				newX := y
				newY := (2*x + 3*y) % 5
				b[newX+5*newY] = bits.RotateLeft64(a[idx], keccakRot[idx])
			}
		}

		// Chi
		for y := 0; y < 5; y++ {
			row := 5 * y
			for x := 0; x < 5; x++ {
				a[row+x] = b[row+x] ^ ((^b[row+(x+1)%5]) & b[row+(x+2)%5])
			}
		}

		// Iota
		a[0] ^= keccakRC[round]
	}
}
