"""Realistic grammars and seeded input generators, shared by tests and benchmarks."""

import json
import random

from parsimonious.grammar import Grammar

JSON = Grammar(
    r"""
    value = ws (object / array / string / number / true / false / null) ws
    object = "{" ws (pair (ws "," ws pair)*)? ws "}"
    pair = string ws ":" value
    array = "[" ws (value ("," value)*)? ws "]"
    string = ~r'"(?:[^"\\\x00-\x1f]|\\["\\/bfnrt]|\\u[0-9a-fA-F]{4})*"'
    number = ~r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?"
    true = "true"
    false = "false"
    null = "null"
    ws = ~r"[ \t\n\r]*"
    """
)

ARITHMETIC = Grammar(
    r"""
    expr = ws term (ws add_op ws term)* ws
    term = factor (ws mul_op ws factor)*
    factor = unary / power
    unary = "-" ws factor
    power = atom (ws "**" ws factor)?
    atom = number / call / name / ("(" expr ")")
    call = name "(" (expr ("," expr)*)? ")"
    add_op = "+" / "-"
    mul_op = "*" / "/" / "%"
    number = ~r"[0-9]+(\.[0-9]+)?"
    name = ~r"[a-zA-Z_][a-zA-Z0-9_]*"
    ws = ~r"\s*"
    """
)

INI = Grammar(
    r"""
    file = (blank / comment / section)*
    section = header (blank / comment / setting)*
    header = ws "[" ~r"[^\]\n]+" "]" ws newline
    setting = ws key ws ("=" / ":") ws value newline
    key = ~r"[A-Za-z0-9_.\-]+"
    value = ~r"[^\n]*"
    comment = ws (";" / "#") ~r"[^\n]*" newline
    blank = ws newline
    ws = ~r"[ \t]*"
    newline = "\n" / !~r"[\s\S]"
    """
)

CSV = Grammar(
    r"""
    table = row (newline row)* newline?
    row = field ("," field)*
    field = quoted / bare
    quoted = '"' ~r'(?:[^"]|"")*' '"'
    bare = ~r'[^,"\n]*'
    newline = "\r\n" / "\n"
    """
)

SEXPR = Grammar(
    r"""
    program = ws (form ws)*
    form = list / quote / atom
    list = "(" ws (form ws)* ")"
    quote = "'" form
    atom = string / number / symbol
    string = ~r'"(?:[^"\\]|\\.)*"'
    number = ~r"-?[0-9]+"
    symbol = ~r"[^\s()'\"]+"
    ws = ~r"(\s|;[^\n]*)*"
    """
)

SQL = Grammar(
    r"""
    query = ws select ws from (ws where)? (ws order)? (ws limit)? ws ";"? ws
    select = ~"SELECT"i ws columns
    columns = "*" / (column (ws "," ws column)*)
    column = (function / identifier) (ws ~"AS"i ws identifier)?
    function = identifier "(" ws (identifier / "*") ws ")"
    from = ~"FROM"i ws identifier
    where = ~"WHERE"i ws condition (ws (~"AND"i / ~"OR"i) ws condition)*
    condition = identifier ws comparison ws literal
    comparison = "<=" / ">=" / "<>" / "=" / "<" / ">" / ~"LIKE"i
    order = ~"ORDER"i ws ~"BY"i ws identifier (ws (~"ASC"i / ~"DESC"i))?
    limit = ~"LIMIT"i ws ~"[0-9]+"
    literal = ~r"'(?:[^']|'')*'" / ~r"-?[0-9]+(\.[0-9]+)?"
    identifier = !keyword ~r"[A-Za-z_][A-Za-z0-9_]*"
    keyword = ~r"(?i)(SELECT|FROM|WHERE|AND|OR|ORDER|BY|LIMIT|AS)\b"
    ws = ~r"\s*"
    """
)

URL = Grammar(
    r"""
    url = scheme "://" authority path? query? fragment?
    scheme = ~r"[a-zA-Z][a-zA-Z0-9+.\-]*"
    authority = (userinfo "@")? host (":" port)?
    userinfo = ~r"[^@/?#\s]+"
    host = ~r"\[[0-9a-fA-F:.]+\]" / ~r"[^:/?#\s\[\]@]+"
    port = ~r"[0-9]+"
    path = ~r"/[^?#\s]*"
    query = "?" ~r"[^#\s]*"
    fragment = "#" ~r"\S*"
    """
)

GRAMMARS = {"json": JSON, "arithmetic": ARITHMETIC, "ini": INI, "csv": CSV, "sexpr": SEXPR, "sql": SQL, "url": URL}

WORDS = ["alpha", "beta", "gamma", "délta", "日本", "naïve", "x", "id", "name", "value_2", "😀"]


def _json_value(rng, depth):
    choice = rng.randrange(7 if depth > 0 else 5)
    if choice == 0:
        return rng.choice(WORDS)
    if choice == 1:
        return rng.choice([0, -1, 42, 3.25, -0.5, 1e10, 12345678901234])
    if choice == 2:
        return rng.choice([True, False])
    if choice == 3:
        return None
    if choice == 4:
        return rng.choice(WORDS) + rng.choice(['"', "\\", "\n", "\t", "", "/"])
    if choice == 5:
        return [_json_value(rng, depth - 1) for _ in range(rng.randrange(4))]
    return {rng.choice(WORDS) + str(i): _json_value(rng, depth - 1) for i in range(rng.randrange(4))}


def _arithmetic(rng, depth):
    if depth <= 0 or rng.random() < 0.3:
        return rng.choice(["1", "2.5", "x", "foo_bar", "42", "f(1, x)", "g()"])
    left, right = _arithmetic(rng, depth - 1), _arithmetic(rng, depth - 1)
    return rng.choice(["%s + %s", "%s - %s", "%s * %s", "%s / %s", "(%s) %% %s", "%s ** %s", "-(%s + %s)"]) % (left, right)


def _ini(rng):
    lines = []
    for s in range(rng.randrange(1, 4)):
        lines.append("[section %d]" % s)
        for k in range(rng.randrange(4)):
            lines.append(rng.choice(["", "; comment", "# note"]) or "%s%d = %s" % (rng.choice(WORDS), k, rng.choice(WORDS)))
            lines.append("key%d: %s" % (k, rng.choice(WORDS)))
    return "\n".join(lines) + rng.choice(["", "\n"])


def _csv(rng):
    rows = []
    for _ in range(rng.randrange(1, 5)):
        fields = [rng.choice(WORDS + ['"quoted, field"', '"with ""escaped"" quotes"', ""]) for _ in range(rng.randrange(1, 5))]
        rows.append(",".join(fields))
    return rng.choice(["\n", "\r\n"]).join(rows)


def _sexpr(rng, depth):
    if depth <= 0 or rng.random() < 0.3:
        return rng.choice(["foo", "42", "-7", '"str"', '"esc\\"aped"', "+", "lambda", "naïve"])
    inner = " ".join(_sexpr(rng, depth - 1) for _ in range(rng.randrange(4)))
    return rng.choice(["(%s)", "'(%s)", "(%s) ; comment\n"]) % inner


def _sql(rng):
    columns = rng.choice(["*", "id", "id, name", "count(*) AS n", "name AS label, value"])
    query = "SELECT %s FROM %s" % (columns, rng.choice(["users", "orders", "t1"]))
    if rng.random() < 0.6:
        query += " WHERE id >= 10 AND name LIKE 'a%%'" if rng.random() < 0.5 else " WHERE value <> -2.5"
    if rng.random() < 0.4:
        query += " ORDER BY name " + rng.choice(["ASC", "DESC", ""])
    if rng.random() < 0.3:
        query += " LIMIT %d" % rng.randrange(100)
    return rng.choice([query, query + ";", query.lower(), "  " + query + " ;  "])


def _url(rng):
    return "%s://%s%s%s%s%s" % (
        rng.choice(["http", "https", "ftp", "git+ssh"]),
        rng.choice(["", "user@", "user:pw@"]),
        rng.choice(["example.com", "[::1]", "localhost", "bücher.example"]),
        rng.choice(["", ":8080"]),
        rng.choice(["", "/", "/a/b.html", "/path with space"]),
        rng.choice(["", "?q=1&r=2", "#frag", "?x#y"]),
    )


def generate(name, rng):
    """One random (usually valid) document for grammar ``name``."""
    if name == "json":
        return json.dumps(_json_value(rng, 4), ensure_ascii=rng.random() < 0.5, indent=rng.choice([None, 2]))
    if name == "arithmetic":
        return _arithmetic(rng, 4)
    if name == "ini":
        return _ini(rng)
    if name == "csv":
        return _csv(rng)
    if name == "sexpr":
        return _sexpr(rng, 4)
    if name == "sql":
        return _sql(rng)
    return _url(rng)


NOISE = list("{}[]()\"',:;=#\\ \n\t-+*/.0aZé😀") + ["", "AND", "null", "**"]


def mutate(text, rng):
    """Apply 1-3 random edits, to exercise failure and backtracking paths."""
    chars = list(text)
    for _ in range(rng.randint(1, 3)):
        i = rng.randrange(len(chars) + 1)
        op = rng.random()
        if op < 0.4 and chars:
            del chars[min(i, len(chars) - 1)]
        elif op < 0.8:
            chars.insert(i, rng.choice(NOISE))
        elif len(chars) > 1:
            j = rng.randrange(len(chars))
            i = min(i, len(chars) - 1)
            chars[i], chars[j] = chars[j], chars[i]
    return "".join(chars)


def corpus(name, count, seed=0):
    """``count`` valid documents followed by ``count`` mutated ones."""
    rng = random.Random("%s-%d" % (name, seed))
    valid = [generate(name, rng) for _ in range(count)]
    return valid + [mutate(text, rng) for text in valid]
