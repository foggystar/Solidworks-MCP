"""Bounded arithmetic for independent checks. No Python or VBA execution."""
import math
import re

from .sw_cancellation import checkpoint

_TOKEN = re.compile(r'\s*(?:"([^"\r\n]+)"|((?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*(mm|deg|rad)?|([()+*/-]))', re.I)


def dependencies(expression):
    return list(dict.fromkeys(re.findall(r'"([^"]+)"', expression)))


def inventory(equations):
    """References within this equation table only, including repeated occurrences."""
    rows = []
    users = {}
    for index, row in enumerate(equations):
        if row.get("comment"):
            continue
        name = row["name"]
        expression = row["expression"].partition("=")[2].strip()
        refs = re.findall(r'"([^"]+)"', expression)
        rows.append(dict(index=index, name=name, expression=expression, is_global=row["is_global"],
                         state=row["state"], dependencies=list(dict.fromkeys(refs))))
        for ref in refs:
            users.setdefault(ref.casefold(), []).append(name)
    for row in rows:
        refs = users.get(row["name"].casefold(), [])
        row.update(reference_count=len(refs), used_by=list(dict.fromkeys(refs)))
    return dict(scope="enumerated_equations_only", rows=rows)


def evaluate(expression, lookup):
    """Return (value, unit). Bare numbers stay scalar, never silently converted to mm."""
    tokens = []
    pos = 0
    expression = expression.strip()
    while pos < len(expression):
        match = _TOKEN.match(expression, pos)
        if not match or len(tokens) >= 512:
            raise ValueError("unsupported syntax or expression too long")
        name, literal, unit, operator = match.groups()
        tokens.append((operator, name, literal, (unit or "").lower()))
        pos = match.end()
    tokens.append((None, None, None, ""))
    index = 0
    precedence = {"+": 1, "-": 1, "*": 2, "/": 2}

    def parse(minimum=1, depth=0):
        nonlocal index
        if depth > 40:
            raise ValueError("nesting limit")
        op, name, literal, unit = tokens[index]
        index += 1
        if name:
            value, unit = lookup(name)
        elif literal:
            value = float(literal)
        elif op in ("-", "+"):
            value, unit = parse(3, depth + 1)
            if op == "-":
                value = -value
        elif op == "(":
            value, unit = parse(1, depth + 1)
            if tokens[index][0] != ")":
                raise ValueError("missing closing parenthesis")
            index += 1
        else:
            raise ValueError("missing operand")
        while precedence.get(tokens[index][0], 0) >= minimum:
            op = tokens[index][0]
            index += 1
            rhs, other = parse(precedence[op] + 1, depth + 1)
            if op in ("+", "-"):
                if unit != other:
                    raise ValueError("incompatible units")
                value += rhs if op == "+" else -rhs
            elif op == "*":
                if unit and other:
                    raise ValueError("unsupported compound units")
                value *= rhs
                unit = unit or other
            else:
                if rhs == 0 or (other and other != unit):
                    raise ValueError("invalid division")
                value /= rhs
                if other:
                    unit = ""
        if not math.isfinite(value):
            raise ValueError("non-finite value")
        return value, unit

    result = parse()
    if index != len(tokens) - 1:
        raise ValueError("unexpected trailing input")
    return result


def solve(rows):
    """Resolve quoted global dependencies in any order. Failures stay local to the branch."""
    values, unsupported, active = {}, {}, set()

    def lookup(name):
        key = name.casefold()
        if key in values:
            return values[key]
        if key in unsupported:
            raise ValueError("unverified dependency " + name)
        if key not in rows or not rows[key]["variable"]:
            raise ValueError("unknown global " + name)
        if key in active or len(active) >= 120:
            raise ValueError("cycle or dependency depth limit at " + name)
        return resolve(key)

    def resolve(key):
        checkpoint()
        active.add(key)
        try:
            values[key] = evaluate(rows[key]["expression"], lookup)
            return values[key]
        except ValueError as exc:
            unsupported[key] = str(exc)
            raise
        finally:
            active.discard(key)

    for key in rows:
        if key not in values and key not in unsupported:
            try:
                resolve(key)
            except ValueError:
                continue
    return values, unsupported
