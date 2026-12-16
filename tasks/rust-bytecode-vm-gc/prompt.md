# Repair the mini bytecode VM

This is a dependency-free Rust 2021 compiler/VM. Basic arithmetic and ordinary
calls work, but lexical captures, scope exit, tracing collection and error
unwinding interact incorrectly. Repair the implementation, not the tests. Keep
`Cargo.toml` and `tests/smoke.rs` byte-for-byte unchanged. Do not add external
crates. Both `cargo test --offline` and direct `rustc --edition 2021` builds must
work without warnings. Add your own local regression tests if useful.

## Language contract

The lexer tracks 1-based source lines. Whitespace and `//` line comments are
ignored. Identifiers are ASCII `[A-Za-z_][A-Za-z0-9_]*`. Keywords are `let`, `fn`,
`return`, `if`, `else`, `while`, `true`, `false`, `nil`; keywords and builtin names
`print`, `len`, `push` are reserved (valid programs do not bind them). Strings are
Unicode double-quoted literals with `\n`, `\t`, `\"`, `\\` escapes. Integer
literals are nonnegative decimal values representable by i64; unary minus forms
negative values. Every simple statement ends with `;`. Blocks and function
declarations have no trailing `;`.

```text
program    := statement* EOF
statement  := 'let' IDENT '=' expression ';'
            | 'fn' IDENT '(' parameters? ')' block
            | 'return' expression ';'
            | 'if' expression block ('else' block)?
            | 'while' expression block
            | block | expression ';'
block      := '{' statement* '}'
parameters := IDENT (',' IDENT)*
expression := assignment
assignment := equality ('=' assignment)?  // left side must be a variable
primary    := INTEGER | STRING | 'true' | 'false' | 'nil' | IDENT
            | '(' expression ')' | '[' arguments? ']'
arguments  := expression (',' expression)*
```

The omitted intermediate expression levels, highest to lowest, are postfix
`callee(arguments)` and `list[index]`, unary `-`/`!`, `*` `/` `%`, `+` `-`,
`<` `<=` `>` `>=`, `==` `!=`, assignment `=`. Binary operators are left
associative, assignment right associative. Evaluation is left-to-right. No
trailing commas, anonymous function syntax, index assignment, break/continue,
logical `&&`/`||`, or other syntax is required. Functions are declared by name but
are ordinary first-class values: returning one, storing it in a list, and
`functions[0]()` and `factory()()` work. Functions return `nil` by default;
`return expr;` at script level is permitted and determines `run`'s result.

Integers use checked i64 arithmetic (truncating division/remainder); overflow is
a runtime error. `+` also concatenates two strings. Comparisons require integers.
Equality compares integers, booleans, nil, and string contents; lists/functions
compare object identity; different value kinds are unequal. Only `false` and
`nil` are falsey. Other operand mismatches return runtime errors, not panics.

Lists are mutable shared objects. `xs[i]` requires a nonnegative integer smaller
than its length. `push(xs, value)` appends and returns nil; self/mutual references
are legal. `len(xs)` returns the list length; `len(string)` returns Unicode scalar
count. `print(value)` appends one formatted string to the output buffer and returns
nil. These three builtins are call syntax, not first-class values; they require
1, 1, and 2 arguments respectively (`print`, `len`, `push`).

## Lexical binding and capture

Script-level declarations are globals. Every explicit block, including an
if/else or while body, is a new lexical scope; function parameters and the
function body's direct declarations share a local scope. Duplicate declarations
within a local scope are compile errors; shadowing in inner scopes is legal.
Globals may be redefined in later runs. Bindings resolve to the nearest preceding
lexical declaration, otherwise to a global (looked up at runtime). A local
function's name is bound before compiling its body, allowing local recursion.
Functions do not implicitly capture later declarations in the same scope.

Captures are shared mutable **cells**, not copies of values. Sibling closures
capturing the same live local share one cell, including before the enclosing
function returns. Forwarding an upvalue through any number of enclosing functions
must preserve that same cell. A closure retains its captured values after its
defining function exits. At every block/function exit, and on runtime error,
close any captured slots **before** those stack slots are popped/reused. Closures
must not retain dangling stack indices.

A `let` executed inside a while body creates a distinct binding each iteration:

```text
let fs = []; let i = 0;
while i < 3 {
    let snapshot = i;
    fn get() { return snapshot; }
    push(fs, get);
    i = i + 1;
}
print(fs[0]()); // 0, not 2 or 3
print(fs[2]()); // 2
```

Conversely, closures capturing `i` itself (declared outside the loop) share the
single outer binding and see its latest value. This is lexical block lifetime,
not special copy-on-capture treatment of while loops.

## Public Rust API (crate `mini_vm`)

Preserve these exported names and signatures:

```rust
pub type ObjId = usize;
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Value { Int(i64), Bool(bool), Nil, Obj(ObjId) }
#[derive(Clone, Copy, Debug)]
pub struct VmConfig { pub stress_gc: bool, pub next_gc: usize }
// Default: stress_gc = false, next_gc = 1024
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct GcStats {
    pub collections: usize,
    pub allocated_objects: usize,
    pub reclaimed_objects: usize,
    pub live_objects: usize,
}
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct StackFrame { pub function: String, pub line: usize }
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum VmError {
    Compile { message: String, line: usize },
    Runtime { message: String, trace: Vec<StackFrame> },
}
impl Vm {
    pub fn new(config: VmConfig) -> Self;
    pub fn run(&mut self, source: &str) -> Result<Value, VmError>;
    pub fn output(&self) -> &[String];
    pub fn get_global(&self, name: &str) -> Option<Value>;
    pub fn format_value(&self, value: &Value) -> String;
    pub fn gc_stats(&self) -> GcStats;
    pub fn collect_garbage(&mut self) -> GcStats;
}
```

`run` compiles first, clears the output buffer on successful compilation, then
executes; normal fallthrough returns nil. Globals persist across runs, including
assignments performed before a runtime error. The VM must be reusable after an
error, without stale frames, operands, or open upvalues. Compile errors do not
execute any code. Formatting is decimal integers, lowercase `true`/`false`, `nil`,
raw string contents, `<fn name>`, and `[a, b]` for lists; recursively revisited
lists format as `<cycle>` so formatting a cycle terminates. `VmError` implements
`std::error::Error` and `Display`.

## Arena collector and exact statistics

Retain the arena-indexed, nonmoving, tracing mark-and-sweep design, not Rc-based
language objects or a no-op collection stub. Rc is appropriate for immutable
compiled Function code, not the runtime heap. Arena slots may be reused after
sweeping. Heap objects are ONLY strings, lists, closures, and upvalue cells.
Each executed script allocates one closure; nested function declarations allocate
closures when executed; one upvalue cell is allocated per captured local
lifetime (shared by all its closures). Strings are not interned; each literal
execution and concatenation allocates one string object. List literals allocate
one list object. `push` changes a list's Rust Vec but does not allocate an arena
object. Function bytecode, Rust strings used as names/output, and call frames do
not count as heap objects. Closing a cell mutates it in place; it does not allocate.

`allocated_objects`/`reclaimed_objects`/`collections` are cumulative since VM
creation; `live_objects` is the current arena occupancy. Always
`allocated_objects == live_objects + reclaimed_objects`. Every explicit collection
increments `collections`, even if nothing is freed. Root-reachable cycles survive;
unreachable list/closure/cell cycles must be reclaimed in the same collection.
For example, after running `{ let a=[]; push(a,a); }` and explicitly collecting,
`allocated_objects == reclaimed_objects == 2` and `live_objects == 0` (one script
closure and one list). A collection with no heap mutation frees nothing more.

Before each heap-object allocation, collect if `stress_gc` is true or occupancy
is at least `next_gc` (initial threshold is config.next_gc clamped to 1).
After automatic or manual collection, threshold becomes
`max(1, config.next_gc, 2 * live_objects)`. The pending object and temporary
operands must survive that pre-allocation collection. Collection must trace the
value stack, active frames' closures, globals, open upvalue cells, closed cells'
values, pending allocations' children, and the last successful `run` result.
Trace recursively through list elements, closure upvalue cells, and closed cell
values, marking before following edges. Open cells point into the live stack.
The root set must not include all objects indiscriminately. Stress GC must remain
sound during nested list construction, string concatenation, capture creation,
list argument evaluation, and calls with escaped closures.

A host-held Obj value is **not** an extra GC root. The last successful result and
globals remain VM roots; use ObjIds only while reachable that way. A subsequent
successfully compiled `run` replaces the last-result root with nil before execution;
an execution error leaves it nil. This makes exact reclamation deterministic.

## Runtime diagnostics

Never panic for validly parsed programs with runtime faults. Return
`VmError::Runtime` with a nonempty complete trace, innermost to outermost.
Function names are declared names; the script is `<script>`. Each frame line is
the 1-based line of its current expression/statement (calls use the start line of
the callee expression; binary operations use the start line of the left operand).
Caller frames point to their suspended call sites. Do not invent a callee frame
when arity/callability validation fails before entering it. Required exact messages:

- `division by zero` for `/ 0` and `% 0`;
- `arity mismatch: expected N, got M` for user functions;
- `not callable` for calling any non-function;
- `index out of bounds` for a negative/out-of-range integer list index;
- `undefined variable: NAME` for missing reads or assignments;
- `integer overflow` for checked arithmetic overflow.

Other type errors need structured errors but exact wording is not prescribed.
An implementation may reject recursive call depth beyond 256 with a structured
runtime error. `Display` prints the message followed by `  at FUNCTION:LINE`
lines in trace order. For example:

```text
fn inner() {
 return 1 / 0;
}
fn outer() {
 return inner();
}
outer();
```

The trace is exactly `[inner:2, outer:5, <script>:7]`. Construct it before clearing
the frame stack, close all escaping captures on the error path, and leave the
VM ready for another run. No network, external crates, wall-clock timing, or
undefined Rust behavior is needed to repair or verify the implementation.
