//! 通用語言模型（lm.BigramLM 的 Rust 版）：維基統計的詞 bigram。

use std::collections::HashMap;
use std::fs::File;
use std::io::{BufRead, BufReader};

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

pub const BOS: &str = "<s>";

#[pyclass(frozen)]
pub struct Bigram {
    ids: HashMap<String, u32>,
    words: Vec<String>,
    uni: Vec<u64>,                 // 0 = 沒統計到
    bi: HashMap<(u32, u32), u64>,
    next: Vec<Vec<(u32, u64)>>,    // 前一詞 -> 後面接的詞（檔案順序，給 predict）
    total: u64,
}

impl Bigram {
    fn id(&mut self, w: &str) -> u32 {
        if let Some(&i) = self.ids.get(w) {
            return i;
        }
        let i = self.words.len() as u32;
        self.ids.insert(w.to_owned(), i);
        self.words.push(w.to_owned());
        self.uni.push(0);
        self.next.push(Vec::new());
        i
    }

    /// prev 是全部漢字（U+4E00–U+9FFF）才當前一詞，否則是段首 <s>
    fn context<'a>(prev: Option<&'a str>) -> &'a str {
        match prev {
            Some(p) if !p.is_empty() && p.chars().all(|c| ('\u{4e00}'..='\u{9fff}').contains(&c)) => p,
            _ => BOS,
        }
    }

    /// log P(w|prev)/P(w)，限制在 [floor, ceil]；沒有資料時 0（和 Python 版一樣的浮點運算順序）
    pub fn log_ratio(&self, prev: Option<&str>, word: &str, beta: f64, floor: f64, ceil: f64) -> f64 {
        let Some(&wi) = self.ids.get(word) else { return 0.0 };
        let cw = self.uni[wi as usize];
        if cw == 0 {
            return 0.0;
        }
        let p = Self::context(prev);
        let Some(&pi) = self.ids.get(p) else { return 0.0 };
        let cp = self.uni[pi as usize];
        if cp == 0 {
            return 0.0;
        }
        let p_w = cw as f64 / self.total as f64;
        let c_pw = self.bi.get(&(pi, wi)).copied().unwrap_or(0);
        let p_bi = (c_pw as f64 + beta * p_w) / (cp as f64 + beta);
        let x = (p_bi / p_w).ln();
        // Python 的 min(max(x, floor), ceil)：相等時留第一個
        let m = if floor > x { floor } else { x };
        if ceil < m { ceil } else { m }
    }
}

#[pymethods]
impl Bigram {
    /// 讀 scripts/build_bigram.py 產生的 bigram.tsv
    #[staticmethod]
    fn load(path: &str) -> PyResult<Self> {
        let f = File::open(path).map_err(|e| PyValueError::new_err(e.to_string()))?;
        let mut lm = Bigram {
            ids: HashMap::new(),
            words: Vec::new(),
            uni: Vec::new(),
            bi: HashMap::new(),
            next: Vec::new(),
            total: 0,
        };
        let bos = lm.id(BOS);
        let mut bos_total = 0u64;
        for line in BufReader::new(f).lines() {
            let line = line.map_err(|e| PyValueError::new_err(e.to_string()))?;
            let mut parts = line.split('\t');
            let (Some(a), Some(b)) = (parts.next(), parts.next()) else { continue };
            if a == "#total" {
                lm.total = b.parse().map_err(|_| PyValueError::new_err("bad #total"))?;
                continue;
            }
            let Some(c) = parts.next() else { continue };
            let c: u64 = c.parse().map_err(|_| PyValueError::new_err(format!("bad count: {line}")))?;
            let ai = lm.id(a);
            if b.is_empty() {
                lm.uni[ai as usize] = c;
            } else {
                let bi = lm.id(b);
                if lm.bi.insert((ai, bi), c).is_none() {
                    lm.next[ai as usize].push((bi, c));
                } else if let Some(x) = lm.next[ai as usize].iter_mut().find(|x| x.0 == bi) {
                    x.1 = c;
                }
                if ai == bos {
                    bos_total += c;
                }
            }
        }
        lm.uni[bos as usize] = bos_total;
        Ok(lm)
    }

    #[pyo3(name = "log_ratio")]
    fn py_log_ratio(&self, prev: Option<&str>, word: &str, beta: f64, floor: f64, ceil: f64) -> f64 {
        self.log_ratio(prev, word, beta, floor, ceil)
    }

    /// 下一詞預測：前一詞之後最常接的詞（同次數依檔案順序）
    fn predict(&self, prev: Option<&str>, n: usize) -> Vec<(String, u64)> {
        let p = Self::context(prev);
        let Some(&pi) = self.ids.get(p) else { return vec![] };
        let mut v = self.next[pi as usize].clone();
        v.sort_by(|a, b| b.1.cmp(&a.1));
        v.into_iter().take(n).map(|(w, c)| (self.words[w as usize].clone(), c)).collect()
    }
}
