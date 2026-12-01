//! Python bindings for the native matching engine. See `python/parsimonious_native/__init__.py`
//! for the Python side, which decides when a grammar can run here and raises the errors.

mod engine;

use std::sync::Mutex;

use engine::{Expr, Kind, Offsets, Outcome, Scratch, Subject};
use pyo3::exceptions::{PyIndexError, PyValueError};
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::{PyList, PyString, PyType};

const MATCHED: u8 = 0;
const FAILED: u8 = 1;
const LEFT_RECURSION: u8 = 2;
const UNSUPPORTED: u8 = 3;

/// Collects expressions by index, then freezes them into a `CompiledGrammar`.
#[pyclass(module = "parsimonious_native._native")]
struct GrammarBuilder {
    exprs: Vec<Option<Expr>>,
}

impl GrammarBuilder {
    fn set(&mut self, i: usize, kind: Kind, named: bool) -> PyResult<()> {
        let slot = self.exprs.get_mut(i).ok_or_else(|| PyIndexError::new_err(i))?;
        *slot = Some(Expr { kind, named });
        Ok(())
    }

    fn check_member(&self, member: u32) -> PyResult<u32> {
        if (member as usize) < self.exprs.len() {
            Ok(member)
        } else {
            Err(PyIndexError::new_err(member))
        }
    }

    fn check_members(&self, members: Vec<u32>) -> PyResult<Box<[u32]>> {
        members.into_iter().map(|m| self.check_member(m)).collect()
    }
}

#[pymethods]
impl GrammarBuilder {
    #[new]
    fn new(size: usize) -> Self {
        GrammarBuilder {
            exprs: (0..size).map(|_| None).collect(),
        }
    }

    fn literal(&mut self, i: usize, named: bool, literal: &str) -> PyResult<()> {
        self.set(i, Kind::Literal(literal.as_bytes().into()), named)
    }

    /// `match_method` is the compiled pattern's bound `match`, called as `match(text, pos)`.
    fn regex(&mut self, i: usize, named: bool, match_method: Py<PyAny>) -> PyResult<()> {
        self.set(i, Kind::Regex(match_method), named)
    }

    fn sequence(&mut self, i: usize, named: bool, members: Vec<u32>) -> PyResult<()> {
        let members = self.check_members(members)?;
        self.set(i, Kind::Sequence(members), named)
    }

    fn one_of(&mut self, i: usize, named: bool, members: Vec<u32>) -> PyResult<()> {
        let members = self.check_members(members)?;
        self.set(i, Kind::OneOf(members), named)
    }

    fn lookahead(&mut self, i: usize, named: bool, member: u32, negative: bool) -> PyResult<()> {
        let member = self.check_member(member)?;
        self.set(i, Kind::Lookahead { member, negative }, named)
    }

    /// `max=None` means unbounded.
    #[pyo3(signature = (i, named, member, min, max))]
    fn quantifier(
        &mut self,
        i: usize,
        named: bool,
        member: u32,
        min: usize,
        max: Option<usize>,
    ) -> PyResult<()> {
        let member = self.check_member(member)?;
        self.set(
            i,
            Kind::Quantifier {
                member,
                min,
                max: max.unwrap_or(usize::MAX),
            },
            named,
        )
    }

    /// `node_classes[i]` is the node class (Node or RegexNode) expression i's matches produce.
    fn build(&mut self, node_classes: Vec<Py<PyType>>) -> PyResult<CompiledGrammar> {
        let exprs = std::mem::take(&mut self.exprs)
            .into_iter()
            .enumerate()
            .map(|(i, e)| e.ok_or_else(|| PyValueError::new_err(format!("expression {i} was never defined"))))
            .collect::<PyResult<Vec<_>>>()?;
        if node_classes.len() != exprs.len() {
            return Err(PyValueError::new_err(
                "node_classes must have one entry per expression",
            ));
        }
        Ok(CompiledGrammar {
            exprs,
            node_classes,
            pool: Mutex::new(Vec::new()),
        })
    }
}

/// Holds no references to the Python expressions (they are passed to `match`), so a grammar and
/// its compiled form never form a reference cycle the garbage collector can't see into.
#[pyclass(module = "parsimonious_native._native", frozen)]
struct CompiledGrammar {
    exprs: Vec<Expr>,
    node_classes: Vec<Py<PyType>>,
    /// Idle scratch buffers; one is checked out per parse, so concurrent parses don't contend.
    pool: Mutex<Vec<Scratch>>,
}

impl CompiledGrammar {
    fn checkout(&self) -> Scratch {
        let pooled = self.pool.lock().map(|mut pool| pool.pop()).unwrap_or(None);
        pooled.unwrap_or_default()
    }

    fn checkin(&self, scratch: Scratch) {
        if let Ok(mut pool) = self.pool.lock() {
            pool.push(scratch);
        }
    }
}

#[pymethods]
impl CompiledGrammar {
    /// Match expression 0 at code-point offset `pos` (0 <= pos <= len(text)); `py_exprs[i]` is the
    /// Python expression for index i.
    ///
    /// Returns `(0, root_node)`, `(1, (error_pos, error_expr_index))` with -1 meaning unset,
    /// `(2, expr_index)` for left recursion, or `(3, None)` when only the Python engine can
    /// handle this text (it isn't valid UTF-8, e.g. lone surrogates, or is too big).
    #[pyo3(name = "match")]
    fn match_text<'py>(
        &self,
        py: Python<'py>,
        text: &Bound<'py, PyString>,
        pos: usize,
        py_exprs: &Bound<'py, PyList>,
    ) -> PyResult<(u8, Bound<'py, PyAny>)> {
        if py_exprs.len() != self.exprs.len() {
            return Err(PyValueError::new_err(
                "py_exprs must have one entry per expression",
            ));
        }
        let Ok(text_str) = text.to_str() else {
            return Ok((UNSUPPORTED, py.None().into_bound(py)));
        };
        let offsets = Offsets::new(text_str);
        let byte_pos = offsets
            .to_byte(pos)
            .ok_or_else(|| PyIndexError::new_err("pos is past the end of the text"))?;

        let mut scratch = self.checkout();
        let subject = Subject {
            py_text: text,
            text: text_str,
            offsets: &offsets,
        };
        let outcome = engine::run(&self.exprs, &mut scratch, &subject, byte_pos);
        let result = match outcome {
            Ok(Outcome::Matched(root)) => self
                .build_nodes(py, text, py_exprs, &scratch, root, &offsets)
                .map(|n| (MATCHED, n)),
            Ok(Outcome::Failed(err_pos, err_expr)) => {
                let err_pos = if err_pos < 0 {
                    err_pos
                } else {
                    offsets.to_char(err_pos as usize) as i64
                };
                Ok((FAILED, (err_pos, err_expr).into_pyobject(py)?.into_any()))
            }
            Ok(Outcome::LeftRecursion(e)) => Ok((LEFT_RECURSION, e.into_pyobject(py)?.into_any())),
            Ok(Outcome::Unsupported) => Ok((UNSUPPORTED, py.None().into_bound(py))),
            Err(err) => Err(err),
        };
        scratch.matches.clear(); // Release match objects now rather than at the next parse.
        self.checkin(scratch);
        result
    }
}

impl CompiledGrammar {
    /// Build parsimonious nodes for everything reachable from `root`, children first. A node the
    /// memo shared between several parents is built once and shared, just as in Python.
    fn build_nodes<'py>(
        &self,
        py: Python<'py>,
        text: &Bound<'py, PyString>,
        py_exprs: &Bound<'py, PyList>,
        s: &Scratch,
        root: u32,
        offsets: &Offsets,
    ) -> PyResult<Bound<'py, PyAny>> {
        // Allocate and fill the slots directly rather than calling Node(...) (or object.__new__)
        // through Python for every node.
        let (a_expr, a_text, a_start, a_end, a_children, a_match) = (
            intern!(py, "expr"),
            intern!(py, "full_text"),
            intern!(py, "start"),
            intern!(py, "end"),
            intern!(py, "children"),
            intern!(py, "match"),
        );
        let mut built: Vec<Option<Bound<'py, PyAny>>> = vec![None; s.nodes.len()];
        let mut stack: Vec<(u32, bool)> = vec![(root, false)];
        while let Some((n, children_done)) = stack.pop() {
            if built[n as usize].is_some() {
                continue;
            }
            let rec = s.nodes[n as usize];
            let kids = s.children_of(&rec);
            if !children_done {
                stack.push((n, true));
                stack.extend(
                    kids.iter()
                        .rev()
                        .filter(|&&k| built[k as usize].is_none())
                        .map(|&k| (k, false)),
                );
                continue;
            }
            let node = allocate(self.node_classes[rec.expr as usize].bind(py))?;
            let children = PyList::new(
                py,
                kids.iter()
                    .map(|&k| built[k as usize].as_ref().expect("children are built first")),
            )?;
            node.setattr(a_expr, py_exprs.get_item(rec.expr as usize)?)?;
            node.setattr(a_text, text)?;
            node.setattr(a_start, offsets.to_char(rec.start as usize))?;
            node.setattr(a_end, offsets.to_char(rec.end as usize))?;
            node.setattr(a_children, children)?;
            if rec.regex_match != u32::MAX {
                node.setattr(a_match, s.matches[rec.regex_match as usize].bind(py))?;
            }
            built[n as usize] = Some(node);
        }
        Ok(built[root as usize].take().expect("root is built"))
    }
}

/// A new, empty instance of `cls` (a plain Python class with `__slots__` and no `__new__`), as
/// `object.__new__(cls)` would create.
fn allocate<'py>(cls: &Bound<'py, PyType>) -> PyResult<Bound<'py, PyAny>> {
    // SAFETY: `cls` is a valid type object; PyType_GenericAlloc returns a new reference or NULL
    // with an exception set.
    unsafe {
        let raw = pyo3::ffi::PyType_GenericAlloc(cls.as_ptr().cast(), 0);
        Bound::from_owned_ptr_or_err(cls.py(), raw)
    }
}

#[pymodule]
fn _native(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<GrammarBuilder>()?;
    m.add_class::<CompiledGrammar>()?;
    Ok(())
}
