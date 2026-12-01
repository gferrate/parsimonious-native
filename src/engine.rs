//! The packrat matcher.
//!
//! This mirrors `parsimonious.expressions` call for call: every `match_core` happens in the same
//! order as in the pure-Python engine, because the error report (furthest failure, preferring
//! named rules) depends on that order. Only the data structures differ.
//!
//! Regex terminals are matched by the expression's own compiled Python pattern, so regex
//! semantics are exactly the `regex` module's. Everything else runs here.

use pyo3::prelude::*;
use pyo3::types::PyString;
use rustc_hash::FxHashMap;

pub enum Kind {
    Literal(Box<[u8]>),
    /// The pattern's bound `match` method.
    Regex(Py<PyAny>),
    Sequence(Box<[u32]>),
    OneOf(Box<[u32]>),
    Lookahead {
        member: u32,
        negative: bool,
    },
    Quantifier {
        member: u32,
        min: usize,
        max: usize,
    },
}

pub struct Expr {
    pub kind: Kind,
    /// Whether the expression is a named rule; only named rules win error reports.
    pub named: bool,
}

const FAIL: i32 = -1;
const IN_PROGRESS: i32 = -2;

/// Node ids live in the memo as i32 and positions in nodes as u32; parses that would exceed
/// either are reported as unsupported, and the caller falls back to the Python engine.
const MAX_NODES: usize = i32::MAX as usize - 1;
pub const MAX_TEXT_BYTES: usize = u32::MAX as usize - 1;

/// Growing the stack keeps deeply nested input from overflowing it; the pure-Python engine would
/// raise RecursionError there instead.
const STACK_RED_ZONE: usize = 128 * 1024;
const STACK_GROWTH: usize = 8 * 1024 * 1024;

/// Above this many memo slots (expressions x positions) the dense table would cost too much
/// memory, so a hash map is used instead.
const DENSE_MEMO_LIMIT: usize = 1 << 22;

/// A dense memo bigger than this (2 MiB) is freed after the parse instead of kept for reuse.
const DENSE_MEMO_KEEP: usize = 1 << 18;

#[derive(Clone, Copy)]
pub struct NodeRec {
    pub expr: u32,
    pub start: u32,
    pub end: u32,
    pub first_child: u32,
    pub n_children: u32,
    /// Index into `Scratch::matches` for regex nodes, else u32::MAX.
    pub regex_match: u32,
}

pub enum Outcome {
    Matched(u32),
    /// (furthest failure position in bytes, failing expression); -1 means unset.
    Failed(i64, i64),
    /// Expression that was re-entered at the same position.
    LeftRecursion(u32),
    /// Something only the Python engine can reproduce: a regex whose node would end past the
    /// end of the text (possible with `(?r)` or `\K`), or a parse too big for 32-bit indices.
    Unsupported,
}

/// Buffers reused from parse to parse, so a warm parse allocates little.
#[derive(Default)]
pub struct Scratch {
    dense: Vec<(u32, i32)>,
    generation: u32,
    sparse: FxHashMap<u64, i32>,
    pub nodes: Vec<NodeRec>,
    pub children: Vec<u32>,
    /// Match objects returned by regex terminals, referenced by `NodeRec::regex_match`.
    pub matches: Vec<Py<PyAny>>,
    kid_stack: Vec<u32>,
}

impl Scratch {
    pub fn children_of(&self, rec: &NodeRec) -> &[u32] {
        &self.children[rec.first_child as usize..(rec.first_child + rec.n_children) as usize]
    }
}

/// Byte <-> code-point offset tables; empty for ASCII text, where the two coincide.
pub struct Offsets {
    byte_to_char: Vec<u32>,
    char_to_byte: Vec<u32>,
    chars: usize,
}

impl Offsets {
    pub fn new(text: &str) -> Self {
        if text.is_ascii() {
            return Offsets {
                byte_to_char: Vec::new(),
                char_to_byte: Vec::new(),
                chars: text.len(),
            };
        }
        let mut byte_to_char = vec![0u32; text.len() + 1];
        let mut char_to_byte = Vec::with_capacity(text.len() + 1);
        for (chars, (b, _)) in text.char_indices().enumerate() {
            byte_to_char[b] = chars as u32;
            char_to_byte.push(b as u32);
        }
        byte_to_char[text.len()] = char_to_byte.len() as u32;
        char_to_byte.push(text.len() as u32);
        Offsets {
            byte_to_char,
            chars: char_to_byte.len() - 1,
            char_to_byte,
        }
    }

    #[inline]
    pub fn to_char(&self, byte: usize) -> usize {
        if self.byte_to_char.is_empty() {
            byte
        } else {
            self.byte_to_char[byte] as usize
        }
    }

    /// None if `chars` is past the end of the text.
    #[inline]
    pub fn to_byte(&self, chars: usize) -> Option<usize> {
        if chars > self.chars {
            None
        } else if self.char_to_byte.is_empty() {
            Some(chars)
        } else {
            Some(self.char_to_byte[chars] as usize)
        }
    }
}

trait Memo {
    fn get(&self, s: &Scratch, e: u32, pos: usize) -> Option<i32>;
    fn set(&self, s: &mut Scratch, e: u32, pos: usize, value: i32);
}

/// expr * (len + 1) + pos indexing; an entry counts only if it carries this parse's generation,
/// so the table never needs clearing between parses.
struct DenseMemo {
    stride: usize,
    generation: u32,
}

impl Memo for DenseMemo {
    #[inline]
    fn get(&self, s: &Scratch, e: u32, pos: usize) -> Option<i32> {
        let (generation, value) = s.dense[e as usize * self.stride + pos];
        (generation == self.generation).then_some(value)
    }

    #[inline]
    fn set(&self, s: &mut Scratch, e: u32, pos: usize, value: i32) {
        s.dense[e as usize * self.stride + pos] = (self.generation, value);
    }
}

struct SparseMemo;

impl Memo for SparseMemo {
    #[inline]
    fn get(&self, s: &Scratch, e: u32, pos: usize) -> Option<i32> {
        s.sparse.get(&(((e as u64) << 32) | pos as u64)).copied()
    }

    #[inline]
    fn set(&self, s: &mut Scratch, e: u32, pos: usize, value: i32) {
        s.sparse.insert(((e as u64) << 32) | pos as u64, value);
    }
}

enum Abort {
    LeftRecursion(u32),
    Unsupported,
    Python(PyErr),
}

struct Matcher<'a, 'py, M: Memo> {
    py: Python<'py>,
    exprs: &'a [Expr],
    text: &'a [u8],
    py_text: &'a Bound<'py, PyString>,
    offsets: &'a Offsets,
    s: &'a mut Scratch,
    memo: M,
    // Mirrors ParseError.pos / ParseError.expr, whose defaults are -1 and None.
    err_pos: i64,
    err_expr: i64,
    /// Set once the node or child arrays outgrow their index types; the outcome is then unusable.
    overflowed: bool,
}

impl<M: Memo> Matcher<'_, '_, M> {
    /// Push a node whose children are kid_stack[base..], popping them.
    fn push_node(&mut self, expr: u32, start: usize, end: usize, base: usize, regex_match: u32) -> i32 {
        let first_child = self.s.children.len() as u32;
        let n_children = (self.s.kid_stack.len() - base) as u32;
        self.s.children.extend_from_slice(&self.s.kid_stack[base..]);
        self.s.kid_stack.truncate(base);
        if self.s.nodes.len() >= MAX_NODES || self.s.children.len() >= u32::MAX as usize {
            self.overflowed = true;
            return FAIL;
        }
        self.s.nodes.push(NodeRec {
            expr,
            start: start as u32,
            end: end as u32,
            first_child,
            n_children,
            regex_match,
        });
        (self.s.nodes.len() - 1) as i32
    }

    #[inline]
    fn match_core(&mut self, e: u32, pos: usize) -> Result<i32, Abort> {
        let node = match self.memo.get(self.s, e, pos) {
            Some(v) => v,
            None => {
                self.memo.set(self.s, e, pos, IN_PROGRESS);
                let v = stacker::maybe_grow(STACK_RED_ZONE, STACK_GROWTH, || self.uncached(e, pos))?;
                self.memo.set(self.s, e, pos, v);
                v
            }
        };
        if node == IN_PROGRESS {
            return Err(Abort::LeftRecursion(e));
        }
        // Python: `node is None and pos >= error.pos and (self.name or error.expr is None)`.
        if node == FAIL && pos as i64 >= self.err_pos && (self.exprs[e as usize].named || self.err_expr < 0) {
            self.err_expr = e as i64;
            self.err_pos = pos as i64;
        }
        Ok(node)
    }

    #[inline]
    fn end_of(&self, node: i32) -> usize {
        self.s.nodes[node as usize].end as usize
    }

    fn match_regex(&mut self, e: u32, method: &Py<PyAny>, pos: usize) -> Result<i32, Abort> {
        let py = self.py;
        let m = method
            .bind(py)
            .call1((self.py_text, self.offsets.to_char(pos)))
            .map_err(Abort::Python)?;
        if m.is_none() {
            return Ok(FAIL);
        }
        // Same arithmetic as Regex._uncached_match: pos + (span end - span start), which is not
        // m.end() for patterns like `foo\Kbar` or `(?r)a`.
        let (span_start, span_end): (usize, usize) = m
            .call_method0(pyo3::intern!(py, "span"))
            .and_then(|v| v.extract())
            .map_err(Abort::Python)?;
        let end_chars = self.offsets.to_char(pos) + span_end.saturating_sub(span_start);
        let end = self.offsets.to_byte(end_chars).ok_or(Abort::Unsupported)?;
        self.s.matches.push(m.unbind());
        let index = (self.s.matches.len() - 1) as u32;
        let base = self.s.kid_stack.len();
        Ok(self.push_node(e, pos, end, base, index))
    }

    fn uncached(&mut self, e: u32, pos: usize) -> Result<i32, Abort> {
        let exprs = self.exprs;
        let base = self.s.kid_stack.len();
        match &exprs[e as usize].kind {
            Kind::Literal(lit) => {
                if self.text[pos..].starts_with(lit) {
                    Ok(self.push_node(e, pos, pos + lit.len(), base, u32::MAX))
                } else {
                    Ok(FAIL)
                }
            }
            Kind::Regex(method) => self.match_regex(e, method, pos),
            Kind::Sequence(members) => {
                let mut new_pos = pos;
                for &m in members.iter() {
                    let node = self.match_core(m, new_pos)?;
                    if node == FAIL {
                        self.s.kid_stack.truncate(base);
                        return Ok(FAIL);
                    }
                    self.s.kid_stack.push(node as u32);
                    new_pos = self.end_of(node);
                }
                Ok(self.push_node(e, pos, new_pos, base, u32::MAX))
            }
            Kind::OneOf(members) => {
                for &m in members.iter() {
                    let node = self.match_core(m, pos)?;
                    if node != FAIL {
                        let end = self.end_of(node);
                        self.s.kid_stack.push(node as u32);
                        return Ok(self.push_node(e, pos, end, base, u32::MAX));
                    }
                }
                Ok(FAIL)
            }
            Kind::Lookahead { member, negative } => {
                let node = self.match_core(*member, pos)?;
                if (node == FAIL) == *negative {
                    Ok(self.push_node(e, pos, pos, base, u32::MAX))
                } else {
                    Ok(FAIL)
                }
            }
            Kind::Quantifier { member, min, max } => {
                let size = self.text.len();
                let mut new_pos = pos;
                let mut count = 0usize;
                while new_pos < size && count < *max {
                    let node = self.match_core(*member, new_pos)?;
                    if node == FAIL {
                        break;
                    }
                    self.s.kid_stack.push(node as u32);
                    count += 1;
                    let rec = self.s.nodes[node as usize];
                    let length = (rec.end - rec.start) as usize;
                    if count >= *min && length == 0 {
                        break; // Don't loop forever on an empty match.
                    }
                    new_pos += length;
                }
                if count >= *min {
                    Ok(self.push_node(e, pos, new_pos, base, u32::MAX))
                } else {
                    self.s.kid_stack.truncate(base);
                    Ok(FAIL)
                }
            }
        }
    }
}

/// The text being parsed: the Python string, its UTF-8 view and the offset tables between them.
pub struct Subject<'a, 'py> {
    pub py_text: &'a Bound<'py, PyString>,
    pub text: &'a str,
    pub offsets: &'a Offsets,
}

/// Match expression 0 against the subject at byte offset `pos` (a char boundary no greater than
/// the text's length). On success the nodes are left in `scratch`.
pub fn run(
    exprs: &[Expr],
    scratch: &mut Scratch,
    subject: &Subject<'_, '_>,
    pos: usize,
) -> PyResult<Outcome> {
    scratch.nodes.clear();
    scratch.children.clear();
    scratch.matches.clear();
    scratch.kid_stack.clear();
    if subject.text.len() > MAX_TEXT_BYTES {
        return Ok(Outcome::Unsupported);
    }
    let stride = subject.text.len() + 1;
    let slots = exprs.len().saturating_mul(stride);
    if slots <= DENSE_MEMO_LIMIT {
        if scratch.dense.len() < slots {
            scratch.dense.resize(slots, (0, 0));
        }
        scratch.generation = scratch.generation.wrapping_add(1);
        if scratch.generation == 0 {
            scratch.dense.iter_mut().for_each(|slot| *slot = (0, 0));
            scratch.generation = 1;
        }
        let memo = DenseMemo {
            stride,
            generation: scratch.generation,
        };
        let outcome = run_with(exprs, scratch, subject, pos, memo);
        if scratch.dense.len() > DENSE_MEMO_KEEP {
            scratch.dense = Vec::new();
        }
        outcome
    } else {
        let outcome = run_with(exprs, scratch, subject, pos, SparseMemo);
        scratch.sparse = FxHashMap::default(); // Don't keep a huge map alive between parses.
        outcome
    }
}

fn run_with<M: Memo>(
    exprs: &[Expr],
    scratch: &mut Scratch,
    subject: &Subject<'_, '_>,
    pos: usize,
    memo: M,
) -> PyResult<Outcome> {
    let mut m = Matcher {
        py: subject.py_text.py(),
        exprs,
        text: subject.text.as_bytes(),
        py_text: subject.py_text,
        offsets: subject.offsets,
        s: scratch,
        memo,
        err_pos: -1,
        err_expr: -1,
        overflowed: false,
    };
    let result = m.match_core(0, pos);
    if m.overflowed {
        return Ok(Outcome::Unsupported);
    }
    match result {
        Ok(FAIL) => Ok(Outcome::Failed(m.err_pos, m.err_expr)),
        Ok(root) => Ok(Outcome::Matched(root as u32)),
        Err(Abort::LeftRecursion(e)) => Ok(Outcome::LeftRecursion(e)),
        Err(Abort::Unsupported) => Ok(Outcome::Unsupported),
        Err(Abort::Python(err)) => Err(err),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ascii_offsets_are_the_identity() {
        let offsets = Offsets::new("hello");
        assert_eq!(offsets.to_char(3), 3);
        assert_eq!(offsets.to_byte(5), Some(5));
        assert_eq!(offsets.to_byte(6), None);
    }

    #[test]
    fn offsets_convert_between_bytes_and_code_points() {
        // 'é' is 2 bytes, '😀' is 4, 'x' is 1.
        let text = "é😀x";
        let offsets = Offsets::new(text);
        let boundaries = [(0, 0), (2, 1), (6, 2), (7, 3)];
        for (byte, chars) in boundaries {
            assert_eq!(offsets.to_char(byte), chars);
            assert_eq!(offsets.to_byte(chars), Some(byte));
        }
        assert_eq!(offsets.to_byte(4), None);
    }

    #[test]
    fn empty_text_has_one_position() {
        let offsets = Offsets::new("");
        assert_eq!(offsets.to_byte(0), Some(0));
        assert_eq!(offsets.to_byte(1), None);
    }

    #[test]
    fn dense_memo_entries_from_earlier_parses_are_ignored() {
        let mut scratch = Scratch::default();
        scratch.dense.resize(2 * 4, (0, 0));
        let first = DenseMemo {
            stride: 4,
            generation: 1,
        };
        assert_eq!(first.get(&scratch, 1, 3), None);
        first.set(&mut scratch, 1, 3, 7);
        assert_eq!(first.get(&scratch, 1, 3), Some(7));
        assert_eq!(first.get(&scratch, 0, 3), None);
        let second = DenseMemo {
            stride: 4,
            generation: 2,
        };
        assert_eq!(second.get(&scratch, 1, 3), None);
    }

    #[test]
    fn sparse_memo_keys_keep_expression_and_position_apart() {
        let mut scratch = Scratch::default();
        SparseMemo.set(&mut scratch, 1, 0, 5);
        SparseMemo.set(&mut scratch, 0, 1, 6);
        assert_eq!(SparseMemo.get(&scratch, 1, 0), Some(5));
        assert_eq!(SparseMemo.get(&scratch, 0, 1), Some(6));
        assert_eq!(SparseMemo.get(&scratch, 1, 1), None);
    }
}
