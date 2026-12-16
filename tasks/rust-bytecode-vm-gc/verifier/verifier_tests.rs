use mini_vm::{StackFrame, Value, Vm, VmConfig, VmError};

fn vm() -> Vm { Vm::new(VmConfig::default()) }
fn stress() -> Vm { Vm::new(VmConfig { stress_gc: true, next_gc: 1 }) }
fn integer(vm: &Vm, name: &str, expected: i64) {
    assert_eq!(vm.get_global(name), Some(Value::Int(expected)), "global {name}");
}
fn trace(error: VmError, message: &str, frames: &[(&str, usize)]) {
    match error {
        VmError::Runtime { message: actual, trace } => {
            assert_eq!(actual, message);
            let expected: Vec<StackFrame> = frames.iter().map(|(name, line)| StackFrame {
                function: (*name).into(), line: *line,
            }).collect();
            assert_eq!(trace, expected);
        }
        other => panic!("expected runtime error, got {other:?}"),
    }
}

#[test]
fn smoke_and_language() {
    let mut vm = vm();
    vm.run(r#"
        let x = 6; x = x * 7;
        fn twice(n) { return n * 2; }
        let answer = twice(x);
        let values = [1, 2]; push(values, 3);
        if len(values) == 3 { print("ok"); } else { print("bad"); }
        let i = 0; while i < 3 { i = i + 1; }
        print(!false); print(nil); print(values[1]);
    "#).unwrap();
    integer(&vm, "answer", 84); integer(&vm, "i", 3);
    assert_eq!(vm.output(), &["ok", "true", "nil", "2"]);
}

#[test]
fn open_upvalues_share_mutations() {
    let mut vm = vm();
    vm.run("fn outer() { let n = 0; fn inc() { n = n + 1; return n; } fn read() { return n; } inc(); inc(); return read(); } let answer = outer();").unwrap();
    integer(&vm, "answer", 2);
}

#[test]
fn escaped_sibling_closures_share_cell() {
    let mut vm = vm();
    vm.run("fn make() { let n = 10; fn add() { n = n + 3; return n; } fn read() { return n; } return [add, read]; } let pair = make(); let a = pair[0](); let b = pair[1](); let c = pair[0](); let d = pair[1]();").unwrap();
    for (name, n) in [("a", 13), ("b", 13), ("c", 16), ("d", 16)] { integer(&vm, name, n); }
    assert_eq!(vm.collect_garbage().live_objects, 5); // make, pair, two closures, one shared cell
}

#[test]
fn multilevel_forwarding_and_local_recursion() {
    let mut vm = vm();
    vm.run("fn outer() { let n = 5; fn mid() { fn inner() { n = n + 2; return n; } return inner; } return mid; } let mid = outer(); let first = mid(); let second = mid(); let a = first(); let b = second(); fn factmaker() { fn fact(n) { if n <= 1 { return 1; } return n * fact(n - 1); } return fact; } let f = factmaker(); let factorial = f(6);").unwrap();
    integer(&vm, "a", 7); integer(&vm, "b", 9); integer(&vm, "factorial", 720);
}

#[test]
fn block_exit_closes_before_slot_reuse() {
    let mut vm = vm();
    vm.run("fn make() { let keep = nil; { let n = 41; fn get() { return n; } keep = get; } { let n = 999; print(n); } return keep; } let f = make(); let answer = f();").unwrap();
    integer(&vm, "answer", 41);
    assert_eq!(vm.output(), &["999"]);
}

#[test]
fn loop_iteration_binding_is_distinct() {
    let mut vm = vm();
    vm.run("let fs = []; let i = 0; while i < 5 { let x = i; fn read() { return x; } push(fs, read); i = i + 1; } let a = fs[0](); let b = fs[1](); let c = fs[4]();").unwrap();
    integer(&vm, "a", 0); integer(&vm, "b", 1); integer(&vm, "c", 4);
    vm.run("let gs = []; let j = 0; while j < 3 { fn read() { return j; } push(gs, read); j = j + 1; } let shared = gs[0]();").unwrap();
    integer(&vm, "shared", 3); // not all captured names are per-iteration copies
}

#[test]
fn nested_loop_cells_mutate_independently() {
    let mut vm = vm();
    vm.run("let fs = []; let i = 0; while i < 2 { let j = 0; while j < 2 { let x = i * 10 + j; fn bump() { x = x + 1; return x; } push(fs, bump); j = j + 1; } i = i + 1; } let a = fs[0](); let b = fs[2](); let c = fs[0](); let d = fs[3]();").unwrap();
    integer(&vm, "a", 1); integer(&vm, "b", 11); integer(&vm, "c", 2); integer(&vm, "d", 12);
}

#[test]
fn stress_gc_traces_operand_temporaries() {
    let mut vm = stress();
    vm.run(r#"let xs = [["a" + "b"], ["c" + "d"]]; push(xs, ["e" + "f"]); let s = xs[0][0] + xs[1][0] + xs[2][0]; print(s); print(len(s)); print(xs);"#).unwrap();
    assert_eq!(vm.output(), &["abcdef", "6", "[[ab], [cd], [ef]]"]);
    assert!(vm.gc_stats().collections >= 10);
    vm.collect_garbage();
    assert_eq!(vm.format_value(&vm.get_global("s").unwrap()), "abcdef");
}

#[test]
fn stress_gc_traces_frames_and_closed_cells() {
    let mut vm = stress();
    vm.run(r#"fn make() { let s = "seed"; let box = [s]; fn append() { s = s + "!"; push(box, s); return s; } return append; } let f = make(); let i = 0; while i < 30 { f(); i = i + 1; } let result = f(); print(len(result));"#).unwrap();
    assert_eq!(vm.output(), &["35"]);
    vm.collect_garbage();
    vm.run("let again = f(); print(len(again));").unwrap();
    assert_eq!(vm.output(), &["36"]);
}

#[test]
fn low_threshold_roots_and_allocation_accounting() {
    let mut vm = Vm::new(VmConfig { stress_gc: false, next_gc: 2 });
    vm.run(r#"let values = []; let i = 0; while i < 60 { push(values, ["x" + "y"]); i = i + 1; } print(values[59][0]);"#).unwrap();
    assert_eq!(vm.output(), &["xy"]);
    let stats = vm.collect_garbage();
    assert!(stats.collections > 2);
    assert_eq!(stats.live_objects, 121); // root list + sixty child lists + sixty strings
    assert_eq!(stats.allocated_objects, stats.reclaimed_objects + stats.live_objects);
    let next = vm.collect_garbage();
    assert_eq!(next.collections, stats.collections + 1);
    assert_eq!(next.reclaimed_objects, stats.reclaimed_objects);
    let mut returned = stress();
    let result = returned.run("return [\"kept\"];").unwrap();
    assert_eq!(returned.collect_garbage().live_objects, 2);
    assert_eq!(returned.format_value(&result), "[kept]");
    returned.run("return nil;").unwrap();
    assert_eq!(returned.collect_garbage().live_objects, 0);
}

#[test]
fn unreachable_cycles_reclaimed_exactly() {
    let mut vm = vm();
    vm.run("{ let a = []; let b = []; push(a, b); push(b, a); } { let xs = []; fn loopback() { return xs; } push(xs, loopback); }").unwrap();
    let stats = vm.collect_garbage();
    assert_eq!(stats.live_objects, 0);
    assert_eq!(stats.allocated_objects, 6); // script + 2 lists + list/cell/closure
    assert_eq!(stats.reclaimed_objects, 6);
    // Reachable cycles are preserved, then reclaimed after the last global root is removed.
    vm.run("let a = []; let b = []; push(a,b); push(b,a);").unwrap();
    assert_eq!(vm.collect_garbage().live_objects, 2);
    assert_eq!(vm.format_value(&vm.get_global("a").unwrap()), "[[<cycle>]]");
    vm.run("a = nil; b = nil;").unwrap();
    assert_eq!(vm.collect_garbage().live_objects, 0);
}

#[test]
fn division_error_has_full_trace_and_lines() {
    let mut vm = vm();
    let error = vm.run("fn inner() {\n return 7 / 0;\n}\nfn outer() {\n return inner();\n}\nouter();").unwrap_err();
    let rendered = error.to_string();
    assert_eq!(rendered, "division by zero\n  at inner:2\n  at outer:5\n  at <script>:7\n");
    trace(error, "division by zero", &[("inner", 2), ("outer", 5), ("<script>", 7)]);
}

#[test]
fn arity_and_noncallable_errors_are_structured() {
    let mut vm = vm();
    trace(vm.run("fn target(x) { return x; }\nfn caller() { return target(); }\ncaller();").unwrap_err(),
        "arity mismatch: expected 1, got 0", &[("caller", 2), ("<script>", 3)]);
    trace(vm.run("fn caller() { return 17(); }\ncaller();").unwrap_err(),
        "not callable", &[("caller", 1), ("<script>", 2)]);
}

#[test]
fn bounds_and_undefined_errors_preserve_trace() {
    let mut vm = vm();
    for index in ["-1", "3"] {
        let src = format!("fn read() {{\n return [1,2][{index}];\n}}\nread();");
        trace(vm.run(&src).unwrap_err(), "index out of bounds", &[("read", 2), ("<script>", 4)]);
    }
    trace(vm.run("fn read() {\n return absent;\n}\nread();").unwrap_err(),
        "undefined variable: absent", &[("read", 2), ("<script>", 4)]);
    trace(vm.run("fn write() {\n absent = 1;\n}\nwrite();").unwrap_err(),
        "undefined variable: absent", &[("write", 2), ("<script>", 4)]);
}

#[test]
fn errors_close_escaped_cells_and_vm_is_reusable() {
    let mut vm = stress();
    trace(vm.run("let keep = nil;\nfn fail() { let n = 40; fn saved() { n = n + 1; return n; } keep = saved;\n return 1 / 0;\n}\nfail();").unwrap_err(),
        "division by zero", &[("fail", 3), ("<script>", 5)]);
    vm.collect_garbage();
    vm.run("let answer = keep(); print(answer);").unwrap();
    integer(&vm, "answer", 41);
    assert_eq!(vm.output(), &["41"]);
    trace(vm.run("let bad = 1; bad();").unwrap_err(), "not callable", &[("<script>", 1)]);
    vm.run("print(keep());").unwrap();
    assert_eq!(vm.output(), &["42"]);
}
