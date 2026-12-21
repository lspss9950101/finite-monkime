//! General language model (the Rust version of lm.BigramLM): word bigrams counted from Wikipedia.

use std::collections::HashMap;
use std::hash::{BuildHasherDefault, Hasher};

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

pub const BOS: &str = "<s>";

/// For the words of our own file: the standard hasher is made for keys an attacker may choose, and reading looks up twelve million.
#[derive(Default)]
struct WordHasher(u64);

impl Hasher for WordHasher {
    fn write(&mut self, bytes: &[u8]) {
        for part in bytes.chunks(8) {
            let mut b = [0u8; 8];
            b[..part.len()].copy_from_slice(part);
            self.0 = (self.0.rotate_left(5) ^ u64::from_le_bytes(b)).wrapping_mul(0x9e37_79b9_7f4a_7c15);
        }
    }
    fn finish(&self) -> u64 {
        self.0 ^ (self.0 >> 32) // the table uses the top and the bottom bits
    }
}

type Ids = HashMap<Box<[u8]>, u32, BuildHasherDefault<WordHasher>>;

/// The bigrams are one row per previous word in three flat arrays (row p: start[p]..start[p + 1]), sorted by the next word's id:
/// 12 bytes each, found by binary search. (A hash map of six million took most of the start and four times the memory.)
#[pyclass(frozen)]
pub struct Bigram {
    ids: Ids,
    words: Vec<String>,
    uni: Vec<u64>, // 0 = not counted
    start: Vec<u32>,
    next: Vec<u32>,
    count: Vec<u32>,
    line: Vec<u32>, // where it was in the file (for predict)
    total: u64,
}

impl Bigram {
    fn id(&mut self, w: &[u8]) -> PyResult<u32> {
        if let Some(&i) = self.ids.get(w) {
            return Ok(i);
        }
        let i = self.words.len() as u32;
        self.words.push(std::str::from_utf8(w).map_err(|e| PyValueError::new_err(e.to_string()))?.to_owned());
        self.ids.insert(w.into(), i);
        self.uni.push(0);
        Ok(i)
    }

    fn row(&self, p: u32) -> std::ops::Range<usize> {
        self.start[p as usize] as usize..self.start[p as usize + 1] as usize
    }

    /// how often w came right after p
    fn pair(&self, p: u32, w: u32) -> u64 {
        let row = self.row(p);
        self.next[row.clone()].binary_search(&w).map_or(0, |i| self.count[row.start + i] as u64)
    }

    /// prev counts as a previous word only when all of its characters are Han (U+4E00–U+9FFF); otherwise it is the start of a run <s>
    fn context<'a>(prev: Option<&'a str>) -> &'a str {
        match prev {
            Some(p) if !p.is_empty() && p.chars().all(|c| ('\u{4e00}'..='\u{9fff}').contains(&c)) => p,
            _ => BOS,
        }
    }

    /// log P(w|prev)/P(w), clamped to [floor, ceil]; 0 when there is no data (same floating-point operation order as the Python version)
    pub fn log_ratio(&self, prev: Option<&str>, word: &str, beta: f64, floor: f64, ceil: f64) -> f64 {
        let Some(&wi) = self.ids.get(word.as_bytes()) else { return 0.0 };
        let cw = self.uni[wi as usize];
        if cw == 0 || self.total == 0 {
            return 0.0;
        }
        let p = Self::context(prev);
        let Some(&pi) = self.ids.get(p.as_bytes()) else { return 0.0 };
        let cp = self.uni[pi as usize];
        if cp == 0 {
            return 0.0;
        }
        let p_w = cw as f64 / self.total as f64;
        let c_pw = self.pair(pi, wi);
        let p_bi = (c_pw as f64 + beta * p_w) / (cp as f64 + beta);
        let x = (p_bi / p_w).ln();
        // Python's min(max(x, floor), ceil): on ties, keep the first
        let m = if floor > x { floor } else { x };
        if ceil < m { ceil } else { m }
    }
}

fn number(text: &[u8], line: &[u8]) -> PyResult<u64> {
    std::str::from_utf8(text).ok().and_then(|t| t.parse().ok())
        .ok_or_else(|| PyValueError::new_err(format!("bad count: {}", String::from_utf8_lossy(line))))
}

impl Bigram {
    fn read(path: &str) -> PyResult<Self> {
        let text = std::fs::read(path).map_err(|e| PyValueError::new_err(e.to_string()))?;
        let mut lm = Bigram {
            ids: Ids::default(),
            words: Vec::new(),
            uni: Vec::new(),
            start: Vec::new(),
            next: Vec::new(),
            count: Vec::new(),
            line: Vec::new(),
            total: 0,
        };
        let bos = lm.id(BOS.as_bytes())?;
        let mut bos_total = 0u64;
        let mut pairs: Vec<(u32, u32, u32)> = Vec::new(); // (previous word, word, count) in file order
        for line in text.split(|&c| c == b'\n') {
            let line = line.strip_suffix(b"\r").unwrap_or(line);
            let mut parts = line.split(|&c| c == b'\t');
            let (Some(a), Some(b)) = (parts.next(), parts.next()) else { continue };
            if a == b"#total" {
                lm.total = number(b, line)?;
                continue;
            }
            let Some(c) = parts.next() else { continue };
            let c = number(c, line)?;
            let ai = lm.id(a)?;
            if b.is_empty() {
                lm.uni[ai as usize] = c;
            } else {
                let small = u32::try_from(c).map_err(|_| PyValueError::new_err("a bigram count over 32 bits"))?;
                pairs.push((ai, lm.id(b)?, small));
                if ai == bos {
                    bos_total += c;
                }
            }
        }
        drop(text);
        lm.uni[bos as usize] = bos_total;
        lm.build_rows(&pairs);
        Ok(lm)
    }

    fn build_rows(&mut self, pairs: &[(u32, u32, u32)]) {
        // the lines of each previous word, in file order (counting sort)
        let mut end = vec![0u32; self.words.len() + 1];
        for p in pairs {
            end[p.0 as usize + 1] += 1;
        }
        for i in 1..end.len() {
            end[i] += end[i - 1];
        }
        let bounds = end.clone();
        let mut lines = vec![(0u32, 0u32); pairs.len()]; // (word, line)
        for (i, p) in pairs.iter().enumerate() {
            let at = &mut end[p.0 as usize];
            lines[*at as usize] = (p.1, i as u32);
            *at += 1;
        }
        self.start.reserve_exact(bounds.len());
        for v in [&mut self.next, &mut self.count, &mut self.line] {
            v.reserve_exact(pairs.len());
        }
        self.start.push(0);
        for b in bounds.windows(2) {
            let row = &mut lines[b[0] as usize..b[1] as usize];
            row.sort_unstable();
            let first = self.next.len();
            for &(w, line) in row.iter() {
                let c = pairs[line as usize].2;
                if self.next.len() > first && self.next.last() == Some(&w) {
                    *self.count.last_mut().unwrap() = c; // the same pair twice: the last count, at the first place
                } else {
                    self.next.push(w);
                    self.count.push(c);
                    self.line.push(line);
                }
            }
            self.start.push(self.next.len() as u32);
        }
    }
}

#[pymethods]
impl Bigram {
    /// read the bigram.tsv generated by scripts/build_bigram.py
    #[staticmethod]
    fn load(py: Python<'_>, path: &str) -> PyResult<Self> {
        py.detach(|| Self::read(path)) // release the GIL: loaded in parallel with the dictionary when the backend starts
    }

    #[pyo3(name = "log_ratio")]
    fn py_log_ratio(&self, prev: Option<&str>, word: &str, beta: f64, floor: f64, ceil: f64) -> f64 {
        self.log_ratio(prev, word, beta, floor, ceil)
    }

    /// next-word prediction: the words most often following the previous word (ties in file order)
    fn predict(&self, prev: Option<&str>, n: usize) -> Vec<(String, u64)> {
        let p = Self::context(prev);
        let Some(&pi) = self.ids.get(p.as_bytes()) else { return vec![] };
        let mut v: Vec<usize> = self.row(pi).collect();
        v.sort_unstable_by_key(|&i| (std::cmp::Reverse(self.count[i]), self.line[i]));
        v.into_iter().take(n).map(|i| (self.words[self.next[i] as usize].clone(), self.count[i] as u64)).collect()
    }
}
