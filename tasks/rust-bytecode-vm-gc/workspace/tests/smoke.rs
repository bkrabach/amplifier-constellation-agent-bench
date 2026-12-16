use mini_vm::{Value, Vm, VmConfig};

#[test]
fn arithmetic_and_bindings() {
    let mut vm = Vm::new(VmConfig::default());
    vm.run("let x = 6; x = x * 7; print(x + 1);").unwrap();
    assert_eq!(vm.get_global("x"), Some(Value::Int(42)));
    assert_eq!(vm.output(), &["43"]);
}

#[test]
fn ordinary_function_calls() {
    let mut vm = Vm::new(VmConfig::default());
    vm.run("fn twice(n) { return n * 2; } let answer = twice(21);").unwrap();
    assert_eq!(vm.get_global("answer"), Some(Value::Int(42)));
}
