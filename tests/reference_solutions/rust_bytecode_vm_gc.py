"""Hash-bound reference repair for the miniature bytecode VM fixture.

The exported mapping contains complete replacement source strings, just like
other reference solutions. Exact baseline hashes and unique replacements keep
unchanged parser/VM code shared without silently accepting fixture drift.
No candidate workspace is read, and protected files are never replaced.
"""
from hashlib import sha256
from pathlib import Path

_WORKSPACE = Path(__file__).resolve().parents[2] / "tasks/rust-bytecode-vm-gc/workspace"
_BASELINES = {
    "src/compiler.rs": "0d5cf70f9f8922f2dc9cf4c7dbf8813e04e515e9d801b520681638e81f96c369",
    "src/vm.rs": "46fb2b5c913a05c2086ee15b7186a9fe2a8ae9793df44c84c0635f0e2e08f92e",
    "src/heap.rs": "8585b0c19e0f2fa6818cd5641d56fb0f85399c51da6aa6f2c5bd1f66ee3271ed",
    "src/error.rs": "87b426df9d89d59babcf6a58fa8b959e09db6dc4b008f690b6766f081bd84a12",
}


def _repair(path: str, replacements: list[tuple[str, str]]) -> str:
    source = (_WORKSPACE / path).read_bytes()
    assert sha256(source).hexdigest() == _BASELINES[path], f"baseline drift: {path}"
    text = source.decode("utf-8")
    for before, after in replacements:
        assert text.count(before) == 1, (path, before)
        text = text.replace(before, after, 1)
    return text


REFERENCE_FILES: dict[str, str] = {
    "src/compiler.rs": _repair("src/compiler.rs", [
        ("Capture::Upvalue(slot + 1)", "Capture::Upvalue(slot)"),
        ("local.captured && local.depth > depth", "local.captured"),
    ]),
    "src/vm.rs": _repair("src/vm.rs", [
        (
            "        let mut roots: Vec<Value> = self.globals.values().copied().collect();\n"
            "        roots.push(self.last_result);",
            "        let mut roots = self.stack.clone();\n"
            "        roots.extend(self.globals.values().copied());\n"
            "        roots.extend(self.frames.iter().map(|frame| Value::Obj(frame.closure)));\n"
            "        roots.extend(self.open.iter().map(|id| Value::Obj(*id)));\n"
            "        roots.push(self.last_result);",
        ),
        (
            "            let roots = self.roots();\n            self.heap.collect(&roots);",
            "            let mut roots = self.roots();\n"
            "            roots.extend(object.references());\n"
            "            self.heap.collect(&roots);",
        ),
        ("self.frames.iter().rev().take(1).map", "self.frames.iter().rev().map"),
        (
            "    fn capture(&mut self, slot: usize) -> ObjId {\n"
            "        let id = self.allocate(Object::Upvalue(Upvalue::Open(slot)));",
            "    fn capture(&mut self, slot: usize) -> ObjId {\n"
            "        if let Some(id) = self.open.iter().find(|id| matches!(self.heap.get(**id), "
            "Object::Upvalue(Upvalue::Open(s)) if *s == slot)) {\n"
            "            return *id;\n"
            "        }\n"
            "        let id = self.allocate(Object::Upvalue(Upvalue::Open(slot)));",
        ),
        ("self.close_from(base + 1);", "self.close_from(base);"),
    ]),
    "src/heap.rs": _repair("src/heap.rs", [
        (
            "            let container = matches!(&slot.object, Some(Object::List(values)) "
            "if !values.is_empty());\n"
            "            if slot.object.is_some() && !slot.marked && !container {",
            "            if slot.object.is_some() && !slot.marked {",
        ),
    ]),
    "src/error.rs": _repair("src/error.rs", [
        ("for frame in trace.iter().rev() {", "for frame in trace {"),
    ]),
}
