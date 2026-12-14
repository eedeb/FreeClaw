"""calculate: exact arithmetic for the agent, on every turn, with no Developer app.

(From Talon, FreeClaw's hosted version, since 2026-11-30.)

An agent without a code runner works sums out in its head, and gets them
wrong: totalling a small sales CSV by region, Luna gave three different wrong
answers in three runs (2026-11-30 test, /var/tmp/mb). This tool does the
arithmetic: an expression, or a value per row of a CSV/TSV in their Files
(optionally grouped by a column) summed, averaged, counted or ranged.

Checked against a whitelist over Python's AST (numbers, + - * / // % **, a few
functions and, for a table, the row's columns by name) and then evaluated by
walking the tree in floats with limits, never by eval(): nothing else runs,
and no expression can grow a number without bound.
"""
import ast
import functools
import csv
import io
import math
import os

TOOL = {"type": "function", "function": {
    "name": "calculate",
    "description": ("Exact arithmetic, done for you: an expression, or a value per row of a CSV/TSV in Files "
                    "(e.g. units*price) totalled, optionally by a column. Use it for any sum, total or "
                    "conversion that matters."),
    "parameters": {"type": "object", "properties": {
        "expression": {"type": "string", "description": "e.g. (45.50*3+12)*1.06"},
        "table": {"type": "string", "description": "A .csv/.tsv in Files."},
        "value": {"type": "string", "description": "Per row, from its columns by name (e.g. units*price)."},
        "group_by": {"type": "string", "description": "A column to total by."},
        "op": {"type": "string", "enum": ["sum", "avg", "count", "min", "max"]}},
        "required": []}}}

MAX_BYTES = 20 * 2**20
MAX_ROWS = 200_000
FUNCS = {"round": round, "abs": abs, "min": min, "max": max, "sqrt": math.sqrt, "floor": math.floor,
         "ceil": math.ceil, "log": math.log, "exp": math.exp}
CONSTS = {"pi": math.pi, "e": math.e}
OPS = (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.Pow, ast.USub, ast.UAdd)


class CalcError(Exception):
    pass


def _ident(name):
    """A column name as something an expression can say: unit_price for 'Unit Price'."""
    out = "".join(c if c.isalnum() else "_" for c in str(name).strip().lower()).strip("_")
    return ("c_" + out) if out[:1].isdigit() else out


def compile_expr(text, names=()):
    """The expression's checked tree (only whitelisted nodes), or CalcError."""
    try:
        tree = ast.parse(str(text or "").strip()[:500], mode="eval")
    except SyntaxError:
        raise CalcError(f"Can't read {text!r} as arithmetic.")
    allowed = set(names) | set(CONSTS)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Expression, ast.BinOp, ast.UnaryOp, ast.Load)) or isinstance(node, OPS):
            continue
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            continue
        if isinstance(node, ast.Name) and (node.id in allowed or node.id in FUNCS):
            continue
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in FUNCS and not node.keywords:
            continue
        if isinstance(node, ast.Name):
            cols = ", ".join(sorted(names)) if names else "none (no table)"
            raise CalcError(f"{node.id!r} isn't a column. Columns: {cols}.")
        raise CalcError(f"Only numbers, + - * / // % **, columns and {', '.join(FUNCS)} work here.")
    return tree.body


def number(v):
    s = str(v if v is not None else "").strip().replace(",", "").replace("$", "").replace("€", "").replace("£", "")
    pct = s.endswith("%")
    s = s.rstrip("%").strip()
    if s.startswith("(") and s.endswith(")"):
        s = "-" + s[1:-1]
    try:
        x = float(s)
    except ValueError:
        return None
    if math.isnan(x) or math.isinf(x):
        return None
    return x / 100 if pct else x


BIN = {ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b, ast.Mult: lambda a, b: a * b,
       ast.Div: lambda a, b: a / b, ast.FloorDiv: lambda a, b: a // b, ast.Mod: lambda a, b: a % b}


def _ev(node, env):
    """Step by step, in floats (which can't grow without bound the way Python's
    ints can: 9**(9**9) is an overflow here, not a hung server)."""
    if isinstance(node, ast.Constant):
        return float(node.value)
    if isinstance(node, ast.Name):
        if node.id in env:
            v = env[node.id]
        elif node.id in CONSTS:
            v = CONSTS[node.id]
        else:
            raise CalcError(f"{node.id!r} has no value here.")
        if v is None:
            raise CalcError(f"{node.id!r} isn't a number in this row.")
        return float(v)
    if isinstance(node, ast.UnaryOp):
        x = _ev(node.operand, env)
        return -x if isinstance(node.op, ast.USub) else x
    if isinstance(node, ast.BinOp):
        a, b = _ev(node.left, env), _ev(node.right, env)
        if isinstance(node.op, ast.Pow):
            if abs(b) > 1000:
                raise CalcError("That power is too big.")
            r = math.pow(a, b)
        else:
            r = BIN[type(node.op)](a, b)
    elif isinstance(node, ast.Call):
        args = [_ev(x, env) for x in node.args[:50]]
        r = float(FUNCS[node.func.id](*args))
    else:
        raise CalcError("That isn't arithmetic.")
    if math.isnan(r) or abs(r) > 1e300:
        raise CalcError("The result is too big.")
    return r


def evaluate(tree, env):
    try:
        return _ev(tree, env)
    except ZeroDivisionError:
        raise CalcError("Division by zero.")
    except (OverflowError, ValueError, TypeError) as e:
        raise CalcError(f"Can't work that out: {e}.")


def fmt(x):
    x = round(float(x), 10)
    if x.is_integer() and abs(x) < 1e15:
        return f"{int(x):,}"
    if abs(x) >= 1e15 or abs(x) < 1e-6:
        return f"{x:.6g}"
    return f"{x:,.6f}".rstrip("0").rstrip(".")


def table_totals(path, value=None, group_by=None, op="sum"):
    if os.path.getsize(path) > MAX_BYTES:
        raise CalcError("That file is too big for this (20 MB at most).")
    with open(path, encoding="utf-8-sig", errors="replace", newline="") as f:
        text = f.read()
    delim = "\t" if path.lower().endswith(".tsv") or text.count("\t") > text.count(",") else ","
    rows = csv.reader(io.StringIO(text), delimiter=delim)
    try:
        header = next(rows)
    except StopIteration:
        raise CalcError("The file is empty.")
    cols = [_ident(h) for h in header]
    op = op if op in ("sum", "avg", "count", "min", "max") else "sum"
    if op != "count" and not value:
        raise CalcError("Say which value to total per row (value), e.g. a column name or units*price.")
    code = compile_expr(value, cols) if value else None
    gi = None
    if group_by:
        g = _ident(group_by)
        if g not in cols:
            raise CalcError(f"{group_by!r} isn't a column. Columns: {', '.join(cols)}.")
        gi = cols.index(g)
    groups, skipped, n = {}, 0, 0
    needed = ({nm.id for nm in ast.walk(ast.parse(value, mode="eval")) if isinstance(nm, ast.Name)} & set(cols)
              if value else set())
    for row in rows:
        if not any(c.strip() for c in row):
            continue
        n += 1
        if n > MAX_ROWS:
            raise CalcError(f"More than {MAX_ROWS:,} rows.")
        key = (row[gi].strip() if gi is not None and gi < len(row) else "") or ("(blank)" if gi is not None else "all")
        if code is None:
            groups.setdefault(key, []).append(1.0)
            continue
        env = {}
        for i, c in enumerate(cols):
            env[c] = number(row[i]) if i < len(row) else None
        if any(env[c] is None for c in needed):
            skipped += 1
            continue
        groups.setdefault(key, []).append(evaluate(code, env))
    agg = {"sum": sum, "count": len, "min": min, "max": max, "avg": lambda xs: sum(xs) / len(xs)}[op]
    out = {k: agg(v) for k, v in groups.items() if v}
    total = agg([x for v in groups.values() for x in v]) if any(groups.values()) else 0
    return out, total, n, skipped, op


def run(args, top):
    args = args or {}
    if args.get("table"):
        p = str(args["table"]).strip().replace("\\", "/")
        for head in ("files/",):
            if p.startswith(head):
                p = p[len(head):]
        full = os.path.realpath(os.path.join(top, p.lstrip("/")))
        if not full.startswith(top + os.sep) or not os.path.isfile(full):
            return f"Not worked out: {args['table']} isn't one of their files."
        if not full.lower().endswith((".csv", ".tsv", ".txt")):
            return "Not worked out: a table here is a .csv or .tsv file."
        try:
            groups, total, n, skipped, op = table_totals(full, args.get("value"), args.get("group_by"), args.get("op"))
        except CalcError as e:
            return f"Not worked out: {e}"
        what = f"{op} of {args.get('value') or 'rows'}"
        lines = [f"{what} over {n:,} row(s) of {args['table']}"
                 + (f", by {args['group_by']}" if args.get("group_by") else "") + ":"]
        if args.get("group_by"):
            lines += [f"- {k}: {fmt(v)}" for k, v in sorted(groups.items(), key=lambda kv: str(kv[0]).lower())]
            lines.append(f"All: {fmt(total)}")
        else:
            lines.append(fmt(total))
        if skipped:
            lines.append(f"({skipped} row(s) left out: a value in them isn't a number.)")
        return "\n".join(lines)
    if args.get("expression"):
        try:
            return f"{args['expression']} = {fmt(evaluate(compile_expr(args['expression']), {}))}"
        except CalcError as e:
            return f"Not worked out: {e}"
    return "Nothing to work out: give an expression, or a table with a value."


def install(agent, log=None):
    """calculate beside the file tools (sent every turn). Idempotent."""
    if getattr(agent, "_fc_calc", False):
        return []
    build, run_tool = getattr(agent, "build_file_tools", None), getattr(agent, "_run_tool", None)
    if build is None or run_tool is None:
        return ["agent.build_file_tools / _run_tool"]
    agent._fc_calc = True

    @functools.wraps(build)
    def build_file_tools(*a, **kw):
        tools = build(*a, **kw)
        if not any(agent._tool_name(t) == "calculate" for t in tools):
            tools = list(tools) + [TOOL]
        return tools

    @functools.wraps(run_tool)
    def _run_tool(command_name, args_dict, *a, **kw):
        if command_name != "calculate":
            return run_tool(command_name, args_dict, *a, **kw)
        try:
            import src.users as users
            user = agent._tools_user() or agent._sess().name
            top = os.path.realpath(users.conv_files_dir(user))
        except Exception:                                # noqa: BLE001
            return "Not worked out: couldn't find their files."
        return run(args_dict if isinstance(args_dict, dict) else {}, top)

    agent.build_file_tools = build_file_tools
    agent._run_tool = _run_tool
    return []
