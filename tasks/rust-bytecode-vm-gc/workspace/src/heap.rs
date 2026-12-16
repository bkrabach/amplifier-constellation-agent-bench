//! Runtime objects occupy stable arena slots until swept.
//!
//! The free list recycles dead slots without moving surviving objects.
//! Function bytecode is immutable and shared separately from the arena;
//! only runtime closures and their environment cells count as heap objects.
use std::rc::Rc;
use crate::opcode::Function;

pub type ObjId = usize;
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Value { Int(i64), Bool(bool), Nil, Obj(ObjId) }
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct GcStats {
    pub collections: usize,
    pub allocated_objects: usize,
    pub reclaimed_objects: usize,
    pub live_objects: usize,
}
#[derive(Clone, Debug)]
pub enum Upvalue { Open(usize), Closed(Value) }
#[derive(Clone, Debug)]
pub enum Object {
    String(String), List(Vec<Value>),
    Closure { function: Rc<Function>, upvalues: Vec<ObjId> }, Upvalue(Upvalue),
}
impl Object {
    pub fn references(&self) -> Vec<Value> {
        match self {
            Self::List(values) => values.clone(),
            Self::Closure { upvalues, .. } => upvalues.iter().map(|id| Value::Obj(*id)).collect(),
            Self::Upvalue(Upvalue::Closed(value)) => vec![*value],
            _ => Vec::new(),
        }
    }
}
struct Slot { marked: bool, object: Option<Object> }
pub struct Heap { slots: Vec<Slot>, free: Vec<usize>, pub stats: GcStats }
impl Heap {
    pub fn new() -> Self { Self { slots: Vec::new(), free: Vec::new(), stats: GcStats::default() } }
    pub fn get(&self, id: ObjId) -> &Object {
        self.slots[id].object.as_ref().expect("dangling heap object")
    }
    pub fn get_mut(&mut self, id: ObjId) -> &mut Object {
        self.slots[id].object.as_mut().expect("dangling heap object")
    }
    pub fn allocate(&mut self, object: Object) -> ObjId {
        self.stats.allocated_objects += 1;
        self.stats.live_objects += 1;
        if let Some(id) = self.free.pop() {
            self.slots[id] = Slot { marked: false, object: Some(object) };
            id
        } else {
            self.slots.push(Slot { marked: false, object: Some(object) });
            self.slots.len() - 1
        }
    }
    pub fn collect(&mut self, roots: &[Value]) {
        let mut pending = roots.to_vec();
        // Mark before following edges: self-cycles and mutually recursive closures terminate.
        while let Some(value) = pending.pop() {
            if let Value::Obj(id) = value {
                let slot = &mut self.slots[id];
                if slot.marked { continue; }
                slot.marked = true;
                if let Some(object) = &slot.object { pending.extend(object.references()); }
            }
        }
        for (id, slot) in self.slots.iter_mut().enumerate() {
            let container = matches!(&slot.object, Some(Object::List(values)) if !values.is_empty());
            if slot.object.is_some() && !slot.marked && !container {
                slot.object = None;
                self.free.push(id);
                self.stats.live_objects -= 1;
                self.stats.reclaimed_objects += 1;
            }
            slot.marked = false;
        }
        self.stats.collections += 1;
    }
}
