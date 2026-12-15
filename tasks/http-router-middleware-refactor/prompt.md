# Repair the micro_http router

This is an offline Python 3.12 stdlib-only package. Repair its cross-module routing,
middleware and HTTP behavior while preserving the public async API. No web server,
network access, external dependency, or pytest plugin is needed.

## Protected public API

Do not modify or delete `test_smoke.py` or `micro_http/contracts.py`. Do not replace,
shadow or monkeypatch the protected contracts. Keep `micro_http` exporting `Router`,
`Request`, `Response` and `RouteMatch`, and keep the public exception names in
`micro_http.errors`. You may edit the other implementation modules.

`Request(method, path, headers={})`, `Response(status=200, body=b"", headers={})`
and `RouteMatch(handler, params, pattern)` are frozen dataclasses. Their header and
parameter mappings are read-only copies. Bodies are bytes. A Handler is async
`(request, params) -> Response`; a Middleware is async `(request, call_next) ->
Response`, where `await call_next(request)` enters the next layer. Each dispatch
gets its own parameters; no cross-request leakage is permitted.

`Router.add(method, pattern, handler)` and `Router.use(middleware)` register routes
and middleware in order. `await Router.dispatch(request)` returns a Response.
`RouteTable.add(method, pattern, handler)` and `RouteTable.matches(path)` remain
usable; matches returns `(upper_case_method, RouteMatch)` pairs in precedence order.

## Path matching and precedence

* Patterns are absolute paths composed of literal segments, `{name:int}`,
  `{name:str}`, or a final `{*name}` tail wildcard. Inputs use these valid forms.
* Ignore a query string and trailing slashes on request paths and patterns; `/`
  remains root. Split on `/` BEFORE percent-decoding each request segment as UTF-8.
  Thus `%2F` inside a captured segment becomes `/` in its value, and `%20` becomes
  a space. Do not turn `+` into a space. Malformed percent escapes or invalid UTF-8
  produce `BadRequestError` (400), even if no routes are registered.
* At the first differing segment, rank static > int parameter > str parameter >
  tail wildcard, regardless of registration order. A complete exact path wins
  over its empty tail wildcard alternative. Equal-specificity ties keep registration
  order. Compare the WHOLE matching path, not just its first segment.
* `int` accepts only nonempty ASCII digits (including leading zeroes), coercing to
  a Python int. A failed conversion is a non-match, not an exception: try other
  branches (including str or wildcard). `str` captures one nonempty segment.
  A tail wildcard captures zero or more segments, joined with `/`, as a string.
* Find every full-path match first. For an ordinary method, choose the highest
  priority match registered for that method. A higher-priority route registered
  only for a DIFFERENT method does not hide a compatible lower-priority match.
  Methods are case-insensitive.

## Middleware and errors

* First registered middleware is outermost. Two layers A then B run
  `A-before, B-before, handler, B-after, A-after`.
* Middleware may short-circuit with a Response; do not call any inner layer or
  handler, or discard/change its body, status or headers (except HEAD suppression
  described below). Never mutate a handler's or middleware's Response.
* Put route lookup, bad-path errors, 404 and 405 INSIDE the middleware onion.
  Outer middleware can catch an `HTTPError` from handlers, inner middleware or
  routing and return its own response. Do not translate errors before outer
  middleware has that opportunity.
* Translate any HTTPError still escaping the entire onion to
  `Response(error.status, error.detail.encode("utf-8"), error.headers)`.
  `HTTPError(status, detail, headers=None)` retains a read-only copy of headers;
  `NotFoundError()` defaults to status 404/body `Not Found`;
  `BadRequestError()` to 400/body `Bad Request`;
  `MethodNotAllowedError(methods)` to 405/body `Method Not Allowed`, with `Allow`
  formatted as below. Unexpected exceptions escaping the onion become status 500,
  body `Internal Server Error`, and no exception text is exposed.

## HEAD, OPTIONS and Allow

* Allowed methods are the UNION across ALL matching patterns, not just the winning
  pattern. Add implicit HEAD if GET is registered, and always add OPTIONS for a
  matching path. Deduplicate, uppercase, sort alphabetically and join with `", "`.
* For HEAD, prefer the highest-priority explicitly registered HEAD route if any;
  otherwise use the highest-priority GET route. Middleware and handler see the
  original HEAD request, not a fabricated GET.
* After the complete onion/error translation, suppress the body of EVERY HEAD
  response, including short-circuits and errors. Preserve every existing header
  and status. If `Content-Length` is absent, add the decimal byte length of the
  pre-suppression body; if already present, retain it unchanged. Other methods do
  not acquire Content-Length automatically. Headers in this task are case-sensitive.
* For a matching path, OPTIONS is automatic: status 204, empty body, `Allow` as
  above; it does not invoke a registered route handler, even if OPTIONS was
  registered, but does run global middleware.
* An unsupported method on a matching path raises MethodNotAllowedError with the
  SAME Allow union. A path with no matches returns 404, including OPTIONS or HEAD
  on an unknown path (HEAD still has its body suppressed and length preserved).

Run the visible `pytest -q` smoke test while working. Hidden host-side tests check
precedence/coercion, backtracking, normalization and malformed paths, onion order,
short-circuit immutability, error interception/translation, HEAD, OPTIONS and 405.