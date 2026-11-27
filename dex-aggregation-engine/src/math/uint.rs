use crate::error::{DexError, Result};
use serde::{Deserialize, Deserializer, Serialize, Serializer};
use std::cmp::Ordering;
use std::fmt;

/// Exact unsigned 256-bit integer (little-endian 64-bit limbs).
/// Used for overflow-safe AMM reserve products, Q64.96 sqrt prices, and exact gas scaling.
#[derive(Clone, Copy, PartialEq, Eq, Default, Hash)]
pub struct U256(pub [u64; 4]);

/// Exact unsigned 512-bit integer (little-endian 64-bit limbs) for intermediate mul/div steps.
#[derive(Clone, Copy, PartialEq, Eq, Default, Hash)]
pub struct U512(pub [u64; 8]);

impl U256 {
    pub const ZERO: Self = Self([0, 0, 0, 0]);
    pub const ONE: Self = Self([1, 0, 0, 0]);
    pub const MAX: Self = Self([u64::MAX, u64::MAX, u64::MAX, u64::MAX]);

    /// 2^96 (Q96 fixed-point scale used by concentrated-liquidity pools).
    pub const Q96: Self = Self([0, 1u64 << 32, 0, 0]);

    pub const fn from_u64(v: u64) -> Self {
        Self([v, 0, 0, 0])
    }

    pub const fn from_u128(v: u128) -> Self {
        Self([v as u64, (v >> 64) as u64, 0, 0])
    }

    pub fn is_zero(&self) -> bool {
        self.0 == [0, 0, 0, 0]
    }

    pub fn pow10(exp: u32) -> Result<Self> {
        let mut acc = Self::ONE;
        let ten = Self::from_u64(10);
        for _ in 0..exp {
            acc = acc.checked_mul(ten)?;
        }
        Ok(acc)
    }

    pub fn checked_add(self, rhs: Self) -> Result<Self> {
        let mut out = [0u64; 4];
        let mut carry = 0u128;
        for i in 0..4 {
            let sum = self.0[i] as u128 + rhs.0[i] as u128 + carry;
            out[i] = sum as u64;
            carry = sum >> 64;
        }
        if carry != 0 {
            return Err(DexError::Math("U256 addition overflow".into()));
        }
        Ok(Self(out))
    }

    pub fn checked_sub(self, rhs: Self) -> Result<Self> {
        let mut out = [0u64; 4];
        let mut borrow = 0i128;
        for i in 0..4 {
            let diff = self.0[i] as i128 - rhs.0[i] as i128 - borrow;
            if diff < 0 {
                out[i] = (diff + (1i128 << 64)) as u64;
                borrow = 1;
            } else {
                out[i] = diff as u64;
                borrow = 0;
            }
        }
        if borrow != 0 {
            return Err(DexError::Math("U256 subtraction underflow".into()));
        }
        Ok(Self(out))
    }

    pub fn full_mul(self, rhs: Self) -> U512 {
        let mut out = [0u64; 8];
        for i in 0..4 {
            let mut carry = 0u128;
            for j in 0..4 {
                let prod = self.0[i] as u128 * rhs.0[j] as u128 + out[i + j] as u128 + carry;
                out[i + j] = prod as u64;
                carry = prod >> 64;
            }
            out[i + 4] = carry as u64;
        }
        U512(out)
    }

    pub fn checked_mul(self, rhs: Self) -> Result<Self> {
        let wide = self.full_mul(rhs);
        wide.try_into_u256()
    }

    pub fn div_rem(self, rhs: Self) -> Result<(Self, Self)> {
        if rhs.is_zero() {
            return Err(DexError::Math("U256 division by zero".into()));
        }
        let (q, r) = U512::from_u256(self).div_rem(U512::from_u256(rhs))?;
        Ok((q.try_into_u256()?, r.try_into_u256()?))
    }

    /// Exact floor((a * b) / denom) computed in 512-bit precision.
    pub fn mul_div_floor(a: Self, b: Self, denom: Self) -> Result<Self> {
        if denom.is_zero() {
            return Err(DexError::Math("mul_div_floor division by zero".into()));
        }
        let prod = a.full_mul(b);
        let (q, _) = prod.div_rem(U512::from_u256(denom))?;
        q.try_into_u256()
    }

    /// Exact ceil((a * b) / denom) computed in 512-bit precision.
    pub fn mul_div_ceil(a: Self, b: Self, denom: Self) -> Result<Self> {
        if denom.is_zero() {
            return Err(DexError::Math("mul_div_ceil division by zero".into()));
        }
        let prod = a.full_mul(b);
        let (q, r) = prod.div_rem(U512::from_u256(denom))?;
        let q256 = q.try_into_u256()?;
        if r.is_zero() {
            Ok(q256)
        } else {
            q256.checked_add(Self::ONE)
        }
    }

    pub fn try_into_u128(self) -> Result<u128> {
        if self.0[2] != 0 || self.0[3] != 0 {
            return Err(DexError::Math("U256 value exceeds u128::MAX".into()));
        }
        Ok((self.0[0] as u128) | ((self.0[1] as u128) << 64))
    }

    pub fn from_dec_str(s: &str) -> Result<Self> {
        let trimmed = s.trim();
        if trimmed.is_empty() {
            return Err(DexError::validation(
                "INVALID_UINT",
                "empty decimal integer string",
            ));
        }
        let mut acc = Self::ZERO;
        let ten = Self::from_u64(10);
        for ch in trimmed.chars() {
            let digit = ch.to_digit(10).ok_or_else(|| {
                DexError::validation(
                    "INVALID_UINT",
                    format!("invalid decimal digit '{ch}' in '{trimmed}'"),
                )
            })?;
            acc = acc.checked_mul(ten)?;
            acc = acc.checked_add(Self::from_u64(digit as u64))?;
        }
        Ok(acc)
    }

    pub fn to_dec_string(&self) -> String {
        if self.is_zero() {
            return "0".to_string();
        }
        let mut cur = *self;
        let ten = Self::from_u64(10);
        let mut digits = Vec::new();
        while !cur.is_zero() {
            let (q, r) = cur.div_rem(ten).expect("ten is non-zero");
            digits.push(char::from(b'0' + (r.0[0] as u8)));
            cur = q;
        }
        digits.reverse();
        digits.into_iter().collect()
    }
}

impl Ord for U256 {
    fn cmp(&self, other: &Self) -> Ordering {
        for i in (0..4).rev() {
            match self.0[i].cmp(&other.0[i]) {
                Ordering::Equal => continue,
                ord => return ord,
            }
        }
        Ordering::Equal
    }
}

impl PartialOrd for U256 {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}

impl fmt::Display for U256 {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.to_dec_string())
    }
}

impl fmt::Debug for U256 {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "U256({})", self.to_dec_string())
    }
}

impl Serialize for U256 {
    fn serialize<S: Serializer>(&self, serializer: S) -> std::result::Result<S::Ok, S::Error> {
        serializer.serialize_str(&self.to_dec_string())
    }
}

impl<'de> Deserialize<'de> for U256 {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> std::result::Result<Self, D::Error> {
        struct U256Visitor;
        impl<'de> serde::de::Visitor<'de> for U256Visitor {
            type Value = U256;
            fn expecting(&self, f: &mut fmt::Formatter) -> fmt::Result {
                f.write_str("a decimal string or unsigned integer representing U256")
            }
            fn visit_str<E: serde::de::Error>(self, v: &str) -> std::result::Result<U256, E> {
                U256::from_dec_str(v).map_err(E::custom)
            }
            fn visit_u64<E: serde::de::Error>(self, v: u64) -> std::result::Result<U256, E> {
                Ok(U256::from_u64(v))
            }
            fn visit_u128<E: serde::de::Error>(self, v: u128) -> std::result::Result<U256, E> {
                Ok(U256::from_u128(v))
            }
        }
        deserializer.deserialize_any(U256Visitor)
    }
}

impl U512 {
    pub const ZERO: Self = Self([0; 8]);
    pub const ONE: Self = Self([1, 0, 0, 0, 0, 0, 0, 0]);

    pub const fn from_u256(v: U256) -> Self {
        Self([v.0[0], v.0[1], v.0[2], v.0[3], 0, 0, 0, 0])
    }

    pub fn is_zero(&self) -> bool {
        self.0 == [0; 8]
    }

    pub fn try_into_u256(self) -> Result<U256> {
        if self.0[4] != 0 || self.0[5] != 0 || self.0[6] != 0 || self.0[7] != 0 {
            return Err(DexError::Math("U512 value overflows U256".into()));
        }
        Ok(U256([self.0[0], self.0[1], self.0[2], self.0[3]]))
    }

    pub fn checked_add(self, rhs: Self) -> Result<Self> {
        let mut out = [0u64; 8];
        let mut carry = 0u128;
        for i in 0..8 {
            let sum = self.0[i] as u128 + rhs.0[i] as u128 + carry;
            out[i] = sum as u64;
            carry = sum >> 64;
        }
        if carry != 0 {
            return Err(DexError::Math("U512 addition overflow".into()));
        }
        Ok(Self(out))
    }

    pub fn checked_sub(self, rhs: Self) -> Result<Self> {
        let mut out = [0u64; 8];
        let mut borrow = 0i128;
        for i in 0..8 {
            let diff = self.0[i] as i128 - rhs.0[i] as i128 - borrow;
            if diff < 0 {
                out[i] = (diff + (1i128 << 64)) as u64;
                borrow = 1;
            } else {
                out[i] = diff as u64;
                borrow = 0;
            }
        }
        if borrow != 0 {
            return Err(DexError::Math("U512 subtraction underflow".into()));
        }
        Ok(Self(out))
    }

    pub fn checked_mul_u256(self, rhs: U256) -> Result<Self> {
        let mut out = [0u64; 8];
        for i in 0..8 {
            if self.0[i] == 0 {
                continue;
            }
            let mut carry = 0u128;
            for j in 0..4 {
                if rhs.0[j] == 0 && carry == 0 {
                    continue;
                }
                if i + j >= 8 {
                    if (self.0[i] as u128) * (rhs.0[j] as u128) + carry > 0 {
                        return Err(DexError::Math("U512 multiplication overflow".into()));
                    }
                    continue;
                }
                let prod = self.0[i] as u128 * rhs.0[j] as u128 + out[i + j] as u128 + carry;
                out[i + j] = prod as u64;
                carry = prod >> 64;
            }
            let mut k = i + 4;
            while carry > 0 {
                if k >= 8 {
                    return Err(DexError::Math("U512 multiplication carry overflow".into()));
                }
                let sum = out[k] as u128 + carry;
                out[k] = sum as u64;
                carry = sum >> 64;
                k += 1;
            }
        }
        Ok(Self(out))
    }

    fn bit_len(&self) -> usize {
        for i in (0..8).rev() {
            if self.0[i] != 0 {
                return i * 64 + (64 - self.0[i].leading_zeros() as usize);
            }
        }
        0
    }

    fn bit(&self, idx: usize) -> bool {
        (self.0[idx / 64] >> (idx % 64)) & 1 == 1
    }

    fn set_bit(&mut self, idx: usize) {
        self.0[idx / 64] |= 1u64 << (idx % 64);
    }

    fn shl1(&mut self) {
        let mut carry = 0u64;
        for limb in &mut self.0 {
            let next_carry = *limb >> 63;
            *limb = (*limb << 1) | carry;
            carry = next_carry;
        }
    }

    /// Exact unsigned binary long division for U512.
    pub fn div_rem(self, rhs: Self) -> Result<(Self, Self)> {
        if rhs.is_zero() {
            return Err(DexError::Math("U512 division by zero".into()));
        }
        if self < rhs {
            return Ok((Self::ZERO, self));
        }
        let mut q = Self::ZERO;
        let mut r = Self::ZERO;
        let bits = self.bit_len();
        for i in (0..bits).rev() {
            r.shl1();
            if self.bit(i) {
                r.0[0] |= 1;
            }
            if r >= rhs {
                r = r.checked_sub(rhs)?;
                q.set_bit(i);
            }
        }
        Ok((q, r))
    }

    /// Exact ceil(self / rhs) for U512.
    pub fn div_ceil(self, rhs: Self) -> Result<Self> {
        let (q, r) = self.div_rem(rhs)?;
        if r.is_zero() {
            Ok(q)
        } else {
            q.checked_add(Self::ONE)
        }
    }
}

impl Ord for U512 {
    fn cmp(&self, other: &Self) -> Ordering {
        for i in (0..8).rev() {
            match self.0[i].cmp(&other.0[i]) {
                Ordering::Equal => continue,
                ord => return ord,
            }
        }
        Ordering::Equal
    }
}

impl PartialOrd for U512 {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}
