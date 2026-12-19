//! numpy's default random generator, `np.random.default_rng(seed)`: a
//! `SeedSequence` feeding PCG64 (XSL-RR), with `uniform` and `integers` as
//! numpy draws them, so a seed gives the same numbers as in aberrant.

use serde::{Deserialize, Serialize};

const MASK32: u64 = 0xffff_ffff;
const INIT_A: u64 = 0x43b0_d7e5;
const MULT_A: u64 = 0x931e_8875;
const INIT_B: u64 = 0x8b51_f9dd;
const MULT_B: u64 = 0x58f3_8ded;
const MIX_MULT_L: u64 = 0xca01_f9dd;
const MIX_MULT_R: u64 = 0x4973_f715;
const POOL_SIZE: usize = 4;
const PCG_MULTIPLIER: u128 = 0x2360_ed05_1fc6_5da4_4385_df64_9fcc_f645;

fn hashmix(value: u64, hash: &mut u64) -> u64 {
    let mut value = value ^ *hash;
    *hash = (*hash * MULT_A) & MASK32;
    value = (value * *hash) & MASK32;
    value ^ (value >> 16)
}

fn mix(x: u64, y: u64) -> u64 {
    let result = (MIX_MULT_L.wrapping_mul(x)).wrapping_sub(MIX_MULT_R.wrapping_mul(y)) & MASK32;
    result ^ (result >> 16)
}

/// `SeedSequence(seed).generate_state(4, np.uint64)`.
fn seed_state(seed: u64) -> [u64; 4] {
    let entropy: Vec<u64> = if seed == 0 {
        vec![0]
    } else {
        let mut words = Vec::new();
        let mut rest = seed;
        while rest > 0 {
            words.push(rest & MASK32);
            rest >>= 32;
        }
        words
    };
    let mut pool = [0u64; POOL_SIZE];
    let mut hash = INIT_A;
    for (i, slot) in pool.iter_mut().enumerate() {
        *slot = hashmix(entropy.get(i).copied().unwrap_or(0), &mut hash);
    }
    for src in 0..POOL_SIZE {
        for dst in 0..POOL_SIZE {
            if src != dst {
                pool[dst] = mix(pool[dst], hashmix(pool[src], &mut hash));
            }
        }
    }
    for &word in entropy.iter().skip(POOL_SIZE) {
        for slot in pool.iter_mut() {
            *slot = mix(*slot, hashmix(word, &mut hash));
        }
    }
    let mut hash = INIT_B;
    let mut words = [0u64; 2 * POOL_SIZE];
    for (i, word) in words.iter_mut().enumerate() {
        let mut value = pool[i % POOL_SIZE] ^ hash;
        hash = (hash * MULT_B) & MASK32;
        value = (value * hash) & MASK32;
        *word = value ^ (value >> 16);
    }
    std::array::from_fn(|i| words[2 * i] | (words[2 * i + 1] << 32))
}

#[derive(Serialize, Deserialize)]
pub struct Pcg64 {
    state: u128,
    increment: u128,
    /// numpy hands out a 64-bit draw as two 32-bit ones, low half first.
    spare: Option<u32>,
}

impl Pcg64 {
    pub fn from_seed(seed: u64) -> Pcg64 {
        let [s0, s1, i0, i1] = seed_state(seed);
        let initial = (u128::from(s0) << 64) | u128::from(s1);
        let sequence = (u128::from(i0) << 64) | u128::from(i1);
        let mut rng = Pcg64 {
            state: 0,
            increment: (sequence << 1) | 1,
            spare: None,
        };
        rng.advance();
        rng.state = rng.state.wrapping_add(initial);
        rng.advance();
        rng
    }

    fn advance(&mut self) {
        self.state = self
            .state
            .wrapping_mul(PCG_MULTIPLIER)
            .wrapping_add(self.increment);
    }

    fn next_u64(&mut self) -> u64 {
        self.advance();
        let folded = ((self.state >> 64) as u64) ^ (self.state as u64);
        folded.rotate_right((self.state >> 122) as u32)
    }

    fn next_u32(&mut self) -> u32 {
        if let Some(spare) = self.spare.take() {
            return spare;
        }
        let next = self.next_u64();
        self.spare = Some((next >> 32) as u32);
        next as u32
    }

    /// `uniform(0.0, 1.0)`.
    pub fn uniform(&mut self) -> f64 {
        (self.next_u64() >> 11) as f64 * (1.0 / 9_007_199_254_740_992.0)
    }

    /// `integers(0, n)` for `n` up to 2^32, by Lemire's method as numpy does.
    pub fn integers(&mut self, n: u64) -> u64 {
        assert!(
            (1..=1 << 32).contains(&n),
            "integers(0, n) needs n in 1 to 2^32"
        );
        let range = n - 1;
        if range == 0 {
            return 0;
        }
        if range == MASK32 {
            return u64::from(self.next_u32());
        }
        let mut m = u64::from(self.next_u32()) * n;
        let mut leftover = m & MASK32;
        if leftover < n {
            let threshold = (MASK32 - range) % n;
            while leftover < threshold {
                m = u64::from(self.next_u32()) * n;
                leftover = m & MASK32;
            }
        }
        m >> 32
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn draws_match_numpy() {
        // np.random.default_rng(42).bit_generator.random_raw(3)
        let mut rng = Pcg64::from_seed(42);
        let raw: Vec<u64> = (0..3).map(|_| rng.next_u64()).collect();
        assert_eq!(
            raw,
            [
                14276969152011380360,
                8095878257575067585,
                15838336090824644132
            ]
        );
        // rng = np.random.default_rng(7); [rng.uniform(0.0, 1.0),
        //   int(rng.integers(0, 5)), int(rng.integers(0, 3)), rng.uniform(0.0, 1.0)]
        let mut rng = Pcg64::from_seed(7);
        let first = rng.uniform();
        let (a, b) = (rng.integers(5), rng.integers(3));
        let last = rng.uniform();
        assert_eq!((first, a, b, last), DRAWS_SEED_7);
        // rng = np.random.default_rng(2**40 + 7); [int(rng.integers(0, 2**31 + 1)),
        //   int(rng.integers(0, 2**32)), rng.uniform(0.0, 1.0), int(rng.integers(0, 1))]
        let mut rng = Pcg64::from_seed((1 << 40) + 7);
        let got = (
            rng.integers((1 << 31) + 1),
            rng.integers(1 << 32),
            rng.uniform(),
            rng.integers(1),
        );
        assert_eq!(got, DRAWS_SEED_2_40_7);
    }

    const DRAWS_SEED_7: (f64, u64, u64, f64) = (0.625095466604667, 3, 2, 0.7756856902451935);
    const DRAWS_SEED_2_40_7: (u64, u64, f64, u64) =
        (1782009616, 2617800309, 0.15379071585298754, 0);
}
