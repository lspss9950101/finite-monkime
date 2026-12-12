//! finite-monkime: hot spots of the conversion engine (Rust).
//!
//! Step one: find words along the syllable edges from a starting point (engine.Engine._compute_words_from).
//! The results must match the Python version exactly (including the order on ties and the order of floating-point additions); checked by tests/test_core.py.

use std::collections::HashMap;

use pyo3::prelude::*;

mod beam;
mod lm;
use pyo3::types::{PyList, PyString, PyTuple};

const NO_TONE: u8 = 255;

struct Entry {
    word: Py<PyString>,
    text: String,
    tones: Vec<u8>, // 0 = any tone
    cost: f64,
}

#[derive(Default)]
struct Node {
    kids: Vec<(u32, u32)>, // (syllable, child node), sorted by syllable
    entries: Vec<Entry>,
}

#[derive(Default)]
struct Trie {
    nodes: Vec<Node>,
}

impl Trie {
    fn new() -> Self {
        Trie { nodes: vec![Node::default()] }
    }

    fn child(&self, node: u32, syl: u32) -> Option<u32> {
        let kids = &self.nodes[node as usize].kids;
        kids.binary_search_by_key(&syl, |k| k.0).ok().map(|i| kids[i].1)
    }

    fn insert(&mut self, path: &[u32]) -> u32 {
        let mut node = 0u32;
        for &s in path {
            node = match self.child(node, s) {
                Some(c) => c,
                None => {
                    let id = self.nodes.len() as u32;
                    self.nodes.push(Node::default());
                    let kids = &mut self.nodes[node as usize].kids;
                    let at = kids.partition_point(|k| k.0 < s);
                    kids.insert(at, (s, id));
                    id
                }
            };
        }
        node
    }
}

/// A set of words (dictionary or user new words): syllable base sequence -> word (in the original order). The costs are computed by Python and passed in.
#[pyclass(frozen)]
struct Lexicon {
    syl_id: HashMap<String, u32>,
    trie: Trie,
}

fn intern(map: &mut HashMap<String, u32>, s: &str) -> u32 {
    if let Some(&id) = map.get(s) {
        return id;
    }
    let id = map.len() as u32;
    map.insert(s.to_owned(), id);
    id
}

fn build_trie(
    syl_id: &mut HashMap<String, u32>,
    grow: bool,
    groups: &Bound<'_, PyList>,
) -> PyResult<Trie> {
    let mut trie = Trie::new();
    for item in groups.iter() {
        let (bases, entries): (Vec<String>, Bound<'_, PyList>) = item.extract()?;
        let mut path = Vec::with_capacity(bases.len());
        let mut known = true;
        for b in &bases {
            if grow {
                path.push(intern(syl_id, b));
            } else if let Some(&id) = syl_id.get(b.as_str()) {
                path.push(id);
            } else {
                known = false; // a syllable not in the dictionary: never appears when decoding
                break;
            }
        }
        if !known {
            continue;
        }
        let node = trie.insert(&path);
        for e in entries.iter() {
            let (word, tones, cost): (Bound<'_, PyString>, Vec<u8>, f64) = e.extract()?;
            let text = word.to_str()?.to_owned();
            trie.nodes[node as usize].entries.push(Entry { word: word.unbind(), text, tones, cost });
        }
    }
    Ok(trie)
}

#[pymethods]
impl Lexicon {
    /// groups: [(bases, [(word, tone, cost)])]
    #[new]
    fn new(groups: &Bound<'_, PyList>) -> PyResult<Self> {
        let mut syl_id = HashMap::new();
        let trie = build_trie(&mut syl_id, true, groups)?;
        Ok(Lexicon { syl_id, trie })
    }

    /// User new words: syllable indices are shared with the dictionary (syllables not in the dictionary are skipped)
    fn user(&self, groups: &Bound<'_, PyList>) -> PyResult<UserLexicon> {
        let mut syl_id = self.syl_id.clone();
        let trie = build_trie(&mut syl_id, false, groups)?;
        Ok(UserLexicon { trie })
    }

    /// syllable edges: [[(end position, base, tone or None, correction cost, correction description or None, valid syllable, reading string)]]
    fn edges(&self, py: Python<'_>, syl: &Bound<'_, PyList>) -> PyResult<SylEdges> {
        let mut out = Vec::with_capacity(syl.len());
        for row in syl.iter() {
            let row = row.cast_into::<PyList>()?;
            let mut v = Vec::with_capacity(row.len());
            for e in row.iter() {
                let t = e.cast_into::<PyTuple>()?;
                let base: String = t.get_item(1)?.extract()?;
                let tone: Option<u8> = t.get_item(2)?.extract()?;
                let desc = t.get_item(4)?;
                let (desc, drop) = if desc.is_none() {
                    (None, false)
                } else {
                    let kind: String = desc.get_item(0)?.extract()?;
                    (Some(desc.unbind()), kind == "over" || kind == "ins")
                };
                v.push(Edge {
                    end: t.get_item(0)?.extract()?,
                    syl: self.syl_id.get(base.as_str()).copied().unwrap_or(u32::MAX),
                    tone: tone.unwrap_or(NO_TONE),
                    ecost: t.get_item(3)?.extract()?,
                    desc,
                    drop,
                    valid: t.get_item(5)?.extract()?,
                    reading: t.get_item(6)?.cast_into::<PyString>()?.unbind(),
                });
            }
            out.push(v);
        }
        let _ = py;
        Ok(SylEdges { rows: out })
    }
}

#[pyclass(frozen)]
struct UserLexicon {
    trie: Trie,
}

struct Edge {
    end: usize,
    syl: u32,
    tone: u8,
    ecost: f64,
    desc: Option<Py<PyAny>>,
    drop: bool,
    valid: bool,
    reading: Py<PyString>,
}

#[pyclass(frozen)]
struct SylEdges {
    rows: Vec<Vec<Edge>>,
}

/// settings used by _compute_words_from
#[pyclass(frozen)]
#[derive(Clone)]
struct Params {
    penalty: f64,
    drop_extra: f64,
    typo_on: bool,
    max_err: usize,
    tone_cost: f64,
    tone_on: bool,
    scale: f64,
    valid_extra: f64,
    neutral_single: bool,
    neutral_cost: f64,
    max_len: usize,
}

#[pymethods]
impl Params {
    #[new]
    #[allow(clippy::too_many_arguments)]
    fn new(
        penalty: f64, drop_extra: f64, typo_on: bool, max_err: usize, tone_cost: f64, tone_on: bool,
        scale: f64, valid_extra: f64, neutral_single: bool, neutral_cost: f64, max_len: usize,
    ) -> Self {
        Params {
            penalty, drop_extra, typo_on, max_err, tone_cost, tone_on, scale, valid_extra, neutral_single,
            neutral_cost, max_len,
        }
    }
}

/// CPython 3.12+ sum() (Neumaier compensated addition), starting from integer 0
fn py_sum(xs: impl Iterator<Item = f64>) -> f64 {
    let mut it = xs;
    let Some(first) = it.next() else { return 0.0 };
    let mut f = first; // 0 + x
    let mut c = 0.0f64;
    for x in it {
        let t = f + x;
        if f.abs() >= x.abs() {
            c += (f - t) + x;
        } else {
            c += (x - t) + f;
        }
        f = t;
    }
    if c != 0.0 && c.is_finite() {
        f += c;
    }
    f
}

struct Found<'a> {
    end: usize,
    path: Vec<u32>, // position of the syllable edge in rows: (row, idx) packed as row<<12 | idx
    entry: &'a Entry,
    cost: f64,
    typo_cost: f64,
    wrong: Vec<(u8, u8)>, // tone correction (the word's tone, the tone typed)
}

fn edge_at(rows: &[Vec<Edge>], code: u32) -> &Edge {
    &rows[(code >> 12) as usize][(code & 0xfff) as usize]
}

#[allow(clippy::too_many_arguments)]
fn words_from_impl<'py, 'a>(
    py: Python<'py>,
    lex: &'a Lexicon,
    edges: &SylEdges,
    start: usize,
    cap: Option<usize>,
    p: &Params,
    user: Option<&'a UserLexicon>,
    knows: Option<&Bound<'py, PyAny>>,
    seg_cls: &Bound<'py, PyAny>,
) -> PyResult<Vec<Bound<'py, PyAny>>> {
    let rows = &edges.rows;
    let n = rows.len();
    let dict = &lex.trie;
    let mut found: Vec<Found<'a>> = Vec::new();
    let mut index: HashMap<(usize, &'a str), usize> = HashMap::new();
    // DFS: (position, path, dictionary node, user node, number of corrected syllables)
    let mut stack: Vec<(usize, Vec<u32>, Option<u32>, Option<u32>, usize)> = vec![(start, vec![], Some(0), Some(0), 0)];
    let knows_fn = |word: &Py<PyString>| -> PyResult<bool> {
        match knows {
            Some(f) => f.call1((word.bind(py),))?.is_truthy(),
            None => Ok(false),
        }
    };
    while let Some((pos, path, dnode, unode, errs)) = stack.pop() {
        if pos >= n {
            continue;
        }
        for (ei, edge) in rows[pos].iter().enumerate() {
            let e_errs = errs + edge.desc.is_some() as usize;
            if e_errs > p.max_err {
                continue;
            }
            let dn = dnode.and_then(|d| if edge.syl == u32::MAX { None } else { dict.child(d, edge.syl) });
            let un = match (user, unode) {
                (Some(u), Some(x)) if edge.syl != u32::MAX => u.trie.child(x, edge.syl),
                _ => None,
            };
            if dn.is_none() && un.is_none() {
                continue;
            }
            let mut new_path = path.clone();
            new_path.push(((pos as u32) << 12) | ei as u32);
            let plen = new_path.len();
            let d_entries: &'a [Entry] = dn.map(|d| dict.nodes[d as usize].entries.as_slice()).unwrap_or(&[]);
            let u_entries: &'a [Entry] = match (user, un) {
                (Some(u), Some(x)) => u.trie.nodes[x as usize].entries.as_slice(),
                _ => &[],
            };
            let mut has = !d_entries.is_empty() || !u_entries.is_empty();
            if has && plen == 1 && edge.desc.is_some() && edge.valid {
                has = false;
            }
            if has {
                let path_edges: Vec<&Edge> = new_path.iter().map(|&c| edge_at(rows, c)).collect();
                let toneless = path_edges.iter().filter(|e| e.tone == NO_TONE).count();
                let ecost = py_sum(path_edges.iter().map(|e| {
                    if e.desc.is_some() {
                        (e.ecost + if e.valid { p.valid_extra } else { 0.0 }) * p.scale
                            + if e.tone == NO_TONE && e.drop { p.drop_extra } else { 0.0 }
                    } else {
                        e.ecost
                    }
                }));
                let end = edge.end;
                let wrong_ok = p.typo_on && p.tone_on && plen >= 2 && e_errs < p.max_err;
                let neutral_ok = p.typo_on && p.tone_on && plen == 1 && e_errs < p.max_err && p.neutral_single;
                let n_user = u_entries.len();
                let (mut n_exact, mut n_wrong) = (0usize, 0usize);
                for (idx, entry) in u_entries.iter().chain(d_entries.iter()).enumerate() {
                    if let Some(c) = cap {
                        if idx >= n_user && n_exact >= c && (n_wrong >= c || !(wrong_ok || neutral_ok)) {
                            if knows.is_none() {
                                break;
                            }
                            if !knows_fn(&entry.word)? {
                                continue;
                            }
                        }
                    }
                    let mut wrong: Vec<(u8, u8)> = Vec::new();
                    for (e, &et) in path_edges.iter().zip(entry.tones.iter()) {
                        let t = e.tone;
                        if t != NO_TONE && et != 0 && t != et {
                            wrong.push((et, t));
                        }
                    }
                    let mut extra_cost = 0.0f64;
                    if !wrong.is_empty() {
                        let all5 = wrong.iter().all(|&(a, b)| a == 5 || b == 5);
                        let neutral = neutral_ok && all5;
                        if !(wrong_ok || neutral) || e_errs + wrong.len() > p.max_err {
                            continue;
                        }
                        extra_cost = if all5 && p.neutral_single {
                            p.neutral_cost * wrong.len() as f64
                        } else {
                            (p.tone_cost + p.valid_extra) * wrong.len() as f64
                        };
                        extra_cost *= p.scale;
                        n_wrong += 1;
                    } else {
                        n_exact += 1;
                    }
                    let cost = entry.cost + p.penalty * toneless as f64 + ecost + extra_cost;
                    let key = (end, entry.text.as_str());
                    match index.get(&key) {
                        Some(&i) => {
                            if cost < found[i].cost {
                                let f = &mut found[i];
                                f.cost = cost;
                                f.path = new_path.clone();
                                f.typo_cost = ecost + extra_cost;
                                f.wrong = wrong;
                                f.entry = entry;
                            }
                        }
                        None => {
                            index.insert(key, found.len());
                            found.push(Found {
                                end,
                                path: new_path.clone(),
                                entry,
                                cost,
                                typo_cost: ecost + extra_cost,
                                wrong,
                            });
                        }
                    }
                }
            }
            if plen < p.max_len {
                stack.push((edge.end, new_path, dn, un, e_errs));
            }
        }
    }
    // among homophones with the same span only the best few are kept (grouped in the order end first appears; stable sort by cost within each group)
    let mut groups: Vec<(usize, Vec<usize>)> = Vec::new();
    for (i, f) in found.iter().enumerate() {
        match groups.iter_mut().find(|g| g.0 == f.end) {
            Some(g) => g.1.push(i),
            None => groups.push((f.end, vec![i])),
        }
    }
    let zh = PyString::new(py, "zh");
    let tone_s = PyString::new(py, "tone");
    let mut out = Vec::new();
    for (_, mut idxs) in groups {
        idxs.sort_by(|&a, &b| found[a].cost.partial_cmp(&found[b].cost).unwrap());
        let mut keep: Vec<usize> = Vec::new();
        match cap {
            Some(c) if idxs.len() > c => {
                keep.extend_from_slice(&idxs[..c]);
                if knows.is_some() {
                    for &i in &idxs[c..] {
                        if knows_fn(&found[i].entry.word)? {
                            keep.push(i);
                        }
                    }
                }
            }
            _ => keep = idxs,
        }
        for i in keep {
            let f = &found[i];
            let path_edges: Vec<&Edge> = f.path.iter().map(|&c| edge_at(rows, c)).collect();
            let reading = PyTuple::new(py, path_edges.iter().map(|e| e.reading.bind(py)))?;
            let mut typo: Vec<Bound<'py, PyAny>> =
                path_edges.iter().filter_map(|e| e.desc.as_ref().map(|d| d.bind(py).clone())).collect();
            for &(a, b) in &f.wrong {
                typo.push(PyTuple::new(py, [tone_s.clone().into_any(), PyString::new(py, &a.to_string()).into_any(), PyString::new(py, &b.to_string()).into_any()])?.into_any());
            }
            let typo = PyTuple::new(py, typo)?;
            let word = f.entry.word.bind(py);
            out.push(seg_cls.call1((start, f.end, word, &zh, reading, f.cost, typo, f.typo_cost))?);
        }
    }
    Ok(out)
}

/// words starting at start (engine.Engine._compute_words_from)
#[pyfunction]
#[pyo3(signature = (lex, edges, start, cap, params, user, knows, seg_cls))]
#[allow(clippy::too_many_arguments)]
fn words_from<'py>(
    py: Python<'py>,
    lex: &Lexicon,
    edges: &SylEdges,
    start: usize,
    cap: Option<usize>,
    params: &Params,
    user: Option<PyRef<'py, UserLexicon>>,
    knows: Option<Bound<'py, PyAny>>,
    seg_cls: Bound<'py, PyAny>,
) -> PyResult<Vec<Bound<'py, PyAny>>> {
    words_from_impl(py, lex, edges, start, cap, params, user.as_deref(), knows.as_ref(), &seg_cls)
}

/// words for each starting point (engine.Engine.word_edges)
#[pyfunction]
#[pyo3(signature = (lex, edges, cap, params, user, knows, seg_cls))]
#[allow(clippy::too_many_arguments)]
fn word_edges<'py>(
    py: Python<'py>,
    lex: &Lexicon,
    edges: &SylEdges,
    cap: Option<usize>,
    params: &Params,
    user: Option<PyRef<'py, UserLexicon>>,
    knows: Option<Bound<'py, PyAny>>,
    seg_cls: Bound<'py, PyAny>,
) -> PyResult<Vec<Vec<Bound<'py, PyAny>>>> {
    (0..edges.rows.len())
        .map(|s| words_from_impl(py, lex, edges, s, cap, params, user.as_deref(), knows.as_ref(), &seg_cls))
        .collect()
}

#[pymodule]
fn monkime_core(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<Lexicon>()?;
    m.add_class::<UserLexicon>()?;
    m.add_class::<SylEdges>()?;
    m.add_class::<Params>()?;
    m.add_function(wrap_pyfunction!(words_from, m)?)?;
    m.add_function(wrap_pyfunction!(word_edges, m)?)?;
    m.add_class::<lm::Bigram>()?;
    m.add_function(wrap_pyfunction!(beam::beam_search, m)?)?;
    Ok(())
}
