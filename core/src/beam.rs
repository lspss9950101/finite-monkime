//! Whole-sentence search (the beam search of engine.Engine.convert).
//!
//! The segments that can follow each position (Python's Segment) are prepared by Python; here we do the per-position beam, the score-adjustment cache, and the final sort.
//! Score adjustments from the user model (scorer.adjust) and smart punctuation stay in Python; this code calls back into Python (each combination is computed once).

use std::collections::{HashMap, HashSet};
use std::hash::{BuildHasherDefault, Hasher};

use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};

use crate::lm::Bigram;

const NONE: u32 = u32::MAX;

/// For the small integer keys of the adjustment cache (looked up for every path × segment)
#[derive(Default)]
struct IntHasher(u64);

impl Hasher for IntHasher {
    fn finish(&self) -> u64 {
        self.0
    }
    fn write(&mut self, bytes: &[u8]) {
        for &b in bytes {
            self.write_u64(b as u64);
        }
    }
    fn write_u32(&mut self, v: u32) {
        self.write_u64(v as u64);
    }
    fn write_isize(&mut self, v: isize) {
        self.write_u64(v as u64);
    }
    fn write_u64(&mut self, v: u64) {
        self.0 = (self.0.rotate_left(5) ^ v).wrapping_mul(0x517c_c1b7_2722_0a95);
    }
}

struct Seg<'py> {
    obj: Bound<'py, PyAny>,
    end: usize,
    cost: f64,
    text: String,
    text_id: u32,
    group: u32,     // index of (text, kind, correction, cost − typo_cost, typo_cost): cache key for score adjustments
                    // (the user model reads the last two: the general probability of a word not in the dictionary, and the cap of a correction's offset)
    lm_kind: bool,  // zh or abbrev: the language model only looks at these two
    smart: bool,    // raw, and a character that smart punctuation may adjust
    finals: Option<String>, // sentence-final punctuation: which preceding final characters earn a bonus
}

struct Hyps {
    order: Vec<(String, f64, u32)>, // (text, cost, chain); in order of first appearance
    idx: HashMap<String, usize>,
    keep: usize,             // only the first `keep` by cost are ever read
    top: Vec<(f64, usize)>,  // the lowest costs so far, at most `keep` different texts: (cost, index in order), unsorted
    limit: f64,              // the highest of them once there are `keep`: a path that costs more can never be read
}

impl Hyps {
    fn new(keep: usize) -> Self {
        Hyps { order: Vec::new(), idx: HashMap::new(), keep, top: Vec::new(), limit: f64::INFINITY }
    }

    /// text i now costs `cost` (less than before, or new)
    fn lower(&mut self, i: usize, cost: f64) {
        if let Some(t) = self.top.iter_mut().find(|t| t.1 == i) {
            t.0 = cost;
        } else if self.top.len() < self.keep {
            self.top.push((cost, i));
        } else if let Some(worst) = self.top.iter_mut().max_by(|a, b| a.0.total_cmp(&b.0)) {
            if cost >= worst.0 {
                return;
            }
            *worst = (cost, i);
        }
        if self.top.len() == self.keep {
            self.limit = self.top.iter().fold(f64::NEG_INFINITY, |m, t| m.max(t.0));
        }
    }

    fn offer(&mut self, text: String, cost: f64, chain: u32) {
        match self.idx.get(&text) {
            Some(&i) => {
                if cost < self.order[i].1 {
                    self.order[i].1 = cost;
                    self.order[i].2 = chain;
                    self.lower(i, cost);
                }
            }
            None => {
                self.idx.insert(text.clone(), self.order.len());
                self.order.push((text, cost, chain));
                self.lower(self.order.len() - 1, cost);
            }
        }
    }

    /// the first k after a stable sort by cost
    fn best(&self, k: usize) -> Vec<usize> {
        let mut ids: Vec<usize> = (0..self.order.len()).collect();
        ids.sort_by(|&a, &b| self.order[a].1.total_cmp(&self.order[b].1));
        ids.truncate(k);
        ids
    }
}

/// language model parameters: (Bigram, weight, beta, floor, ceil)
type LmArgs<'py> = (PyRef<'py, Bigram>, f64, f64, f64, f64);

#[pyfunction]
#[pyo3(signature = (outs, beam, k, prev, scorer, lm, lm_py, punct_finals, punct_bonus, smart_texts, smart_cb))]
#[allow(clippy::too_many_arguments)]
pub fn beam_search<'py>(
    py: Python<'py>,
    outs: &Bound<'py, PyList>,
    beam: usize,
    k: usize,
    prev: Option<Bound<'py, PyString>>,
    scorer: Option<Bound<'py, PyAny>>,
    lm: Option<LmArgs<'py>>,
    lm_py: Option<Bound<'py, PyAny>>,
    punct_finals: &Bound<'py, PyDict>,
    punct_bonus: f64,
    smart_texts: HashSet<String>,
    smart_cb: Option<Bound<'py, PyAny>>,
) -> PyResult<Vec<(String, f64, Vec<Bound<'py, PyAny>>)>> {
    let size = outs.len();
    let finals: HashMap<String, String> = punct_finals
        .iter()
        .map(|(k, v)| -> PyResult<(String, String)> {
            let chars: String = v.try_iter()?.map(|c| c?.extract::<String>()).collect::<PyResult<String>>()?;
            Ok((k.extract()?, chars))
        })
        .collect::<PyResult<_>>()?;

    // segments: text index (cache key for the previous word) and (text, kind, correction) index
    let mut text_ids: HashMap<String, u32> = HashMap::new();
    let mut groups: HashMap<(u32, String, String, u64, u64), u32> = HashMap::new();
    let mut segs: Vec<Option<Vec<Seg<'py>>>> = Vec::with_capacity(size);
    for row in outs.iter() {
        if row.is_none() {
            segs.push(None);
            continue;
        }
        let row = row.cast_into::<PyList>()?;
        let mut v = Vec::with_capacity(row.len());
        for obj in row.iter() {
            let text: String = obj.getattr("text")?.extract()?;
            let kind: String = obj.getattr("kind")?.extract()?;
            let typo = obj.getattr("typo")?;
            let typo_key = if typo.len()? == 0 { String::new() } else { typo.str()?.to_string() };
            let cost: f64 = obj.getattr("cost")?.extract()?;
            let typo_cost: f64 = obj.getattr("typo_cost")?.extract()?;
            let n = text_ids.len() as u32;
            let text_id = *text_ids.entry(text.clone()).or_insert(n);
            let n = groups.len() as u32;
            let group_key = (text_id, kind.clone(), typo_key, (cost - typo_cost).to_bits(), typo_cost.to_bits());
            let group = *groups.entry(group_key).or_insert(n);
            v.push(Seg {
                end: obj.getattr("end")?.extract()?,
                cost,
                lm_kind: kind == "zh" || kind == "abbrev",
                smart: kind == "raw" && smart_texts.contains(&text),
                finals: finals.get(&text).cloned(),
                text,
                text_id,
                group,
                obj,
            });
        }
        segs.push(Some(v));
    }
    let prev_str: Option<String> = prev.as_ref().map(|p| p.to_string());
    let prev_id: Option<u32> = prev_str.as_ref().map(|p| match text_ids.get(p) {
        Some(&i) => i,
        None => NONE - 1, // the preceding text is not the text of any segment: it gets its own index
    });

    // chain: (position, segment index, previous)
    let mut arena: Vec<(u32, u32, u32)> = Vec::new();
    let mut hyps: Vec<Hyps> = (0..=size).map(|p| Hyps::new(if p == size { k } else { beam }.max(1))).collect();
    hyps[0].offer(String::new(), 0.0, NONE);
    let mut memo: HashMap<(Option<u32>, u32), f64, BuildHasherDefault<IntHasher>> = HashMap::default();
    let any_adjust = scorer.is_some() || lm.is_some() || lm_py.is_some();

    for pos in 0..size {
        let Some(row) = &segs[pos] else { continue };
        if hyps[pos].order.is_empty() {
            continue;
        }
        let current: Vec<(String, f64, u32)> =
            hyps[pos].best(beam).into_iter().map(|i| hyps[pos].order[i].clone()).collect();
        for (si, seg) in row.iter().enumerate() {
            for (text, cost, chain) in &current {
                let mut new_cost = cost + seg.cost;
                if any_adjust || seg.finals.is_some() {
                    // previous word: the last segment of this path, or the text before the composition area
                    let head = if *chain == NONE { None } else { Some(arena[*chain as usize]) };
                    let head_seg = head.map(|(p, i, _)| &segs[p as usize].as_ref().unwrap()[i as usize]);
                    let p_id = match head_seg {
                        Some(s) => Some(s.text_id),
                        None => prev_id,
                    };
                    let key = (p_id, seg.group);
                    let adj = match memo.get(&key) {
                        Some(&a) => a,
                        None => {
                            let p_text: Option<&str> = match head_seg {
                                Some(s) => Some(s.text.as_str()),
                                None => prev_str.as_deref(),
                            };
                            let p_obj: Option<Bound<'py, PyAny>> = match head_seg {
                                Some(s) => Some(s.obj.getattr("text")?),
                                None => prev.as_ref().map(|p| p.clone().into_any()),
                            };
                            let s_adj: f64 = match &scorer {
                                Some(f) => f.call1((p_obj.clone(), &seg.obj))?.extract()?,
                                None => 0.0,
                            };
                            let l_adj: f64 = if let Some((lmr, weight, beta, floor, ceil)) = &lm {
                                if seg.lm_kind {
                                    -weight * lmr.log_ratio(p_text, &seg.text, *beta, *floor, *ceil)
                                } else {
                                    0.0
                                }
                            } else if let Some(f) = &lm_py {
                                f.call1((p_obj, &seg.obj))?.extract()?
                            } else {
                                0.0
                            };
                            let pb = match (&seg.finals, p_text) {
                                (Some(f), Some(p)) => match p.chars().last() {
                                    Some(c) if f.contains(c) => punct_bonus,
                                    _ => 0.0,
                                },
                                _ => 0.0,
                            };
                            let a = (s_adj + l_adj) - pb;
                            memo.insert(key, a);
                            a
                        }
                    };
                    new_cost += adj;
                }
                if seg.smart {
                    if let Some(cb) = &smart_cb {
                        let head_obj = if *chain == NONE {
                            py.None().into_bound(py)
                        } else {
                            let (p, i, _) = arena[*chain as usize];
                            segs[p as usize].as_ref().unwrap()[i as usize].obj.clone()
                        };
                        let d: f64 = cb.call1((head_obj, &seg.obj, text.as_str()))?.extract()?;
                        new_cost += d;
                    }
                }
                let target = &mut hyps[seg.end];
                if new_cost > target.limit {
                    continue; // outside the beam already: no need to build its text
                }
                let new_text = format!("{text}{}", seg.text);
                // only allocate the chain when it will be used
                let better = match target.idx.get(&new_text) {
                    Some(&i) => new_cost < target.order[i].1,
                    None => true,
                };
                if better {
                    let node = arena.len() as u32;
                    arena.push((pos as u32, si as u32, *chain));
                    target.offer(new_text, new_cost, node);
                }
            }
        }
    }

    let mut results = Vec::new();
    for i in hyps[size].best(k) {
        let (text, cost, mut chain) = hyps[size].order[i].clone();
        let mut out = Vec::new();
        while chain != NONE {
            let (p, si, parent) = arena[chain as usize];
            out.push(segs[p as usize].as_ref().unwrap()[si as usize].obj.clone());
            chain = parent;
        }
        out.reverse();
        results.push((text, cost, out));
    }
    Ok(results)
}
