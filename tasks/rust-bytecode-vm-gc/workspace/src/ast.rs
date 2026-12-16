#[derive(Clone, Debug)]
pub enum Literal { Int(i64), Bool(bool), Nil, Str(String) }

#[derive(Clone, Debug)]
pub struct Expr { pub kind: ExprKind, pub line: usize }
#[derive(Clone, Debug)]
pub enum ExprKind {
    Literal(Literal),
    Var(String),
    Assign(String, Box<Expr>),
    Unary(String, Box<Expr>),
    Binary(Box<Expr>, String, Box<Expr>),
    Call(Box<Expr>, Vec<Expr>),
    List(Vec<Expr>),
    Index(Box<Expr>, Box<Expr>),
}
#[derive(Clone, Debug)]
pub struct Stmt { pub kind: StmtKind, pub line: usize }
#[derive(Clone, Debug)]
pub enum StmtKind {
    Let(String, Expr),
    Function(String, Vec<String>, Vec<Stmt>),
    Expr(Expr),
    Block(Vec<Stmt>),
    If(Expr, Vec<Stmt>, Vec<Stmt>),
    While(Expr, Vec<Stmt>),
    Return(Expr),
}
