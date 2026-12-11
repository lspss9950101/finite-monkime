//! 整句搜尋（engine.Engine.convert 的 beam search）。
//!
//! 每個位置可以接的分段（Python 的 Segment）由 Python 準備好；這裡做逐位置的 beam、加減分的快取與最後排序。
//! 使用者模型的加減分（scorer.adjust）和聰明標點留在 Python，由這裡回呼（同一個組合只算一次）。

use std::collections::{HashMap, HashSet};

use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};

use crate::lm::Bigram;

const NONE: u32 = u32::MAX;

struct Seg<'py> {
    obj: Bound<'py, PyAny>,
    end: usize,
    cost: f64,
    text: String,
    text_id: u32,
    group: u32,     // (文字, 種類, 校正) 的編號：加減分的快取鍵
    lm_kind: bool,  // zh 或 abbrev：語言模型只看這兩種
    smart: bool,    // raw 而且是聰明標點會調整的字
    finals: Option<String>, // 句尾標點：前面接哪些語尾字會加分
}

struct Hyps {
    order: Vec<(String, f64, u32)>, // (文字, 成本, chain)；依第一次出現的順序
    idx: HashMap<String, usize>,
}

impl Hyps {
    fn new() -> Self {
        Hyps { order: Vec::new(), idx: HashMap::new() }
    }

    fn offer(&mut self, text: String, cost: f64, chain: u32) {
        match self.idx.get(&text) {
            Some(&i) => {
                if cost < self.order[i].1 {
                    self.order[i].1 = cost;
                    self.order[i].2 = chain;
                }
            }
            None => {
                self.idx.insert(text.clone(), self.order.len());
                self.order.push((text, cost, chain));
            }
        }
    }

    /// 依成本穩定排序後的前 k 個
    fn best(&self, k: usize) -> Vec<usize> {
        let mut ids: Vec<usize> = (0..self.order.len()).collect();
        ids.sort_by(|&a, &b| self.order[a].1.partial_cmp(&self.order[b].1).unwrap());
        ids.truncate(k);
        ids
    }
}

/// 語言模型參數：(Bigram, weight, beta, floor, ceil)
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

    // 分段：文字編號（給前一詞的快取鍵）與 (文字, 種類, 校正) 編號
    let mut text_ids: HashMap<String, u32> = HashMap::new();
    let mut groups: HashMap<(u32, String, String), u32> = HashMap::new();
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
            let n = text_ids.len() as u32;
            let text_id = *text_ids.entry(text.clone()).or_insert(n);
            let n = groups.len() as u32;
            let group = *groups.entry((text_id, kind.clone(), typo_key)).or_insert(n);
            v.push(Seg {
                end: obj.getattr("end")?.extract()?,
                cost: obj.getattr("cost")?.extract()?,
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
        None => NONE - 1, // 前文不是任何分段的文字：自己一個編號
    });

    // chain：(位置, 分段索引, 上一個)
    let mut arena: Vec<(u32, u32, u32)> = Vec::new();
    let mut hyps: Vec<Hyps> = (0..=size).map(|_| Hyps::new()).collect();
    hyps[0].offer(String::new(), 0.0, NONE);
    let mut memo: HashMap<(Option<u32>, u32), f64> = HashMap::new();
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
                    // 前一詞：這條路徑的最後一個分段，或組字區之前的前文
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
                let new_text = format!("{text}{}", seg.text);
                let target = &mut hyps[seg.end];
                // 只有會被採用時才配置 chain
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
