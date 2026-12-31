"""Resolve IAM policy documents from parsed Terraform HCL.

A ``policy`` argument arrives from hcl2json in one of these shapes:

* a heredoc or quoted JSON string             -> parsed as JSON
* ``"${jsonencode({...})}"``                  -> the HCL object, parsed below
* ``"${data.aws_iam_policy_document.x.json}"`` -> that data source's statements
* ``"${local.x}"``                             -> whatever the local holds

Anything else (``file()``, ``templatefile()``, a variable, a module output)
needs Terraform to evaluate and comes back unresolved. Values inside a document
that are expressions stay as hcl2json renders them, a ``"${...}"`` string, so
callers can tell them apart with ``helpers.is_interpolated``.
"""

import json
import re

from helpers import (
    address, as_blocks, block, dynamic_blocks, hcl_files, is_interpolated, iter_module_resources,
    references,
)


# ---------------------------------------------------------------------------
# HCL literal reader, for the argument of jsonencode().
# ---------------------------------------------------------------------------

class _Unparseable(Exception):
    pass


_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")
_NUMBER = re.compile(r"-?[0-9]+(\.[0-9]+)?([eE][+-]?[0-9]+)?")
_HEREDOC = re.compile(r"<<(-?)([A-Za-z_][A-Za-z0-9_-]*)[ \t]*\r?\n")
_ESCAPES = {"n": "\n", "r": "\r", "t": "\t", '"': '"', "\\": "\\"}
# A literal followed by one of these is part of a larger expression
# ("a" == var.b, [x][0], {..}.k), so the whole thing is not a literal.
_CONTINUES = set("?=!<>&|+-*/%.[")


class _Reader:
    """Reads HCL objects, tuples, strings, numbers, booleans and null.

    Any other expression (a reference, a function call, a conditional, a for
    expression) is returned as its source text wrapped in ``"${...}"`` — the
    way hcl2json renders non-literal expressions everywhere else.
    """

    def __init__(self, src):
        self.s = src
        self.i = 0

    def peek(self, k=0):
        j = self.i + k
        return self.s[j] if j < len(self.s) else ""

    def skip_space(self, newlines=True):
        s = self.s
        while self.i < len(s):
            c = s[self.i]
            if c in " \t\r" or (newlines and c == "\n"):
                self.i += 1
            elif c == "#" or s.startswith("//", self.i):
                end = s.find("\n", self.i)
                self.i = len(s) if end < 0 else end
            elif s.startswith("/*", self.i):
                end = s.find("*/", self.i + 2)
                if end < 0:
                    raise _Unparseable("unterminated comment")
                self.i = end + 2
            else:
                break

    def value(self, ctx):
        """Read one value. ``ctx`` is "object", "tuple" or "paren": inside an
        object a newline ends the item, elsewhere it is whitespace."""
        start = self.i
        c = self.peek()
        if c in "{[":
            if self._for_follows():
                return self._opaque(ctx)
            v = self._object() if c == "{" else self._tuple()
        elif c == '"':
            v = self._quoted()
        elif self.s.startswith("<<", self.i):
            v = self._heredoc()
        else:
            m = _NUMBER.match(self.s, self.i)
            ident = _IDENT.match(self.s, self.i)
            if m and not ident:
                text = m.group(0)
                v = float(text) if m.group(1) or m.group(2) else int(text)
                self.i = m.end()
            elif ident and ident.group(0) in ("true", "false", "null"):
                v = {"true": True, "false": False, "null": None}[ident.group(0)]
                self.i = ident.end()
            else:
                return self._opaque(ctx)
        after = self.i
        self.skip_space(newlines=ctx != "object")
        if self.peek() and self.peek() in _CONTINUES:
            self.i = start
            return self._opaque(ctx)
        self.i = after
        return v

    def _for_follows(self):
        save = self.i
        self.i += 1
        self.skip_space()
        m = _IDENT.match(self.s, self.i)
        self.i = save
        return bool(m) and m.group(0) == "for"

    def _object(self):
        self.i += 1
        out = {}
        while True:
            self.skip_space()
            c = self.peek()
            if c == "}":
                self.i += 1
                return out
            if not c:
                raise _Unparseable("unterminated object")
            key = self._key()
            self.skip_space(newlines=False)
            if self.peek() not in ("=", ":") or self.peek(1) == "=":
                raise _Unparseable("expected = or : after object key")
            self.i += 1
            self.skip_space()
            out[key] = self.value("object")
            self.skip_space(newlines=False)
            c = self.peek()
            if c in (",", "\n"):
                self.i += 1
            elif c != "}":
                raise _Unparseable("expected a newline, comma or }")

    def _key(self):
        c = self.peek()
        if c == '"':
            return self._quoted()
        if c == "(":
            start = self.i
            self._skip_balanced()
            return "${" + self.s[start:self.i] + "}"
        m = _IDENT.match(self.s, self.i)
        if not m:
            raise _Unparseable("bad object key")
        self.i = m.end()
        return m.group(0)

    def _tuple(self):
        self.i += 1
        out = []
        while True:
            self.skip_space()
            c = self.peek()
            if c == "]":
                self.i += 1
                return out
            if not c:
                raise _Unparseable("unterminated tuple")
            out.append(self.value("tuple"))
            self.skip_space()
            c = self.peek()
            if c == ",":
                self.i += 1
            elif c != "]":
                raise _Unparseable("expected , or ]")

    def _quoted(self):
        s = self.s
        self.i += 1
        out = []
        while self.i < len(s):
            c = s[self.i]
            if c == '"':
                self.i += 1
                return "".join(out)
            if c == "\\":
                nxt = s[self.i + 1:self.i + 2]
                if nxt in _ESCAPES:
                    out.append(_ESCAPES[nxt])
                    self.i += 2
                elif nxt in ("u", "U"):
                    width = 4 if nxt == "u" else 8
                    try:
                        out.append(chr(int(s[self.i + 2:self.i + 2 + width], 16)))
                    except ValueError:
                        raise _Unparseable("bad unicode escape")
                    self.i += 2 + width
                else:
                    raise _Unparseable("bad escape")
            elif s.startswith("$${", self.i) or s.startswith("%%{", self.i):
                out.append(s[self.i:self.i + 3])  # kept verbatim, as hcl2json does
                self.i += 3
            elif s.startswith("${", self.i) or s.startswith("%{", self.i):
                end = self._template_end(self.i + 2)
                out.append(s[self.i:end])
                self.i = end
            elif c == "\n":
                raise _Unparseable("newline in a quoted string")
            else:
                out.append(c)
                self.i += 1
        raise _Unparseable("unterminated string")

    def _template_end(self, j):
        """Index just past the ``}`` closing a ``${``/``%{`` opened before ``j``."""
        s = self.s
        depth = 0
        while j < len(s):
            c = s[j]
            if c == '"':
                save = self.i
                self.i = j
                self._quoted()
                j, self.i = self.i, save
                continue
            if c == "{":
                depth += 1
            elif c == "}":
                if depth == 0:
                    return j + 1
                depth -= 1
            j += 1
        raise _Unparseable("unterminated interpolation")

    def _heredoc(self):
        m = _HEREDOC.match(self.s, self.i)
        if not m:
            raise _Unparseable("bad heredoc")
        indented, marker = m.group(1) == "-", m.group(2)
        lines = []
        j = m.end()
        while True:
            end = self.s.find("\n", j)
            line = self.s[j:] if end < 0 else self.s[j:end]
            if line.strip() == marker:
                self.i = len(self.s) if end < 0 else end
                break
            if end < 0:
                raise _Unparseable("unterminated heredoc")
            lines.append(line)
            j = end + 1
        if indented:
            widths = [len(ln) - len(ln.lstrip()) for ln in lines if ln.strip()]
            cut = min(widths) if widths else 0
            lines = [ln[cut:] for ln in lines]
        return "".join(ln + "\n" for ln in lines)

    def _skip_balanced(self):
        """Skip from an opening bracket to just past its partner."""
        depth = 0
        s = self.s
        while self.i < len(s):
            c = s[self.i]
            if c == '"':
                self._quoted()
                continue
            if s.startswith("<<", self.i) and _HEREDOC.match(s, self.i):
                self._heredoc()
                continue
            if c in "#/" and (c == "#" or s.startswith("//", self.i) or s.startswith("/*", self.i)):
                self.skip_space(newlines=False)
                continue
            if c in "([{":
                depth += 1
            elif c in ")]}":
                depth -= 1
                if depth == 0:
                    self.i += 1
                    return
            self.i += 1
        raise _Unparseable("unbalanced brackets")

    def _opaque(self, ctx):
        """Skip a non-literal expression; return it as ``"${<source>}"``."""
        s = self.s
        start = end = self.i
        while self.i < len(s):
            c = s[self.i]
            if c in "([{":
                self._skip_balanced()
            elif c in ")]}" or c == ",":
                break
            elif c == "\n" and ctx == "object":
                break
            elif c == '"':
                self._quoted()
            elif s.startswith("<<", self.i) and _HEREDOC.match(s, self.i):
                self._heredoc()
            elif c == "#" or s.startswith("//", self.i) or s.startswith("/*", self.i):
                self.skip_space(newlines=False)
                continue  # a comment is not part of the expression's text
            elif c in " \t\r\n":
                self.i += 1
                continue
            else:
                self.i += 1
            end = self.i
        text = s[start:end].strip()
        if not text:
            raise _Unparseable("expected a value")
        return "${" + text + "}"


def parse_hcl_value(src):
    """Parse one HCL expression; non-literal parts come back as ``"${...}"``.

    Raises ``ValueError`` if the text is not a well-formed expression.
    """
    r = _Reader(src)
    try:
        r.skip_space()
        v = r.value("paren")
        r.skip_space()
    except _Unparseable as e:
        raise ValueError(str(e))
    if r.i != len(src):
        raise ValueError("trailing input after the expression")
    return v


# ---------------------------------------------------------------------------
# Policy documents
# ---------------------------------------------------------------------------

class Statement:
    """One statement, with every element normalized to a list (or ``None``)."""

    __slots__ = ("sid", "effect", "action", "not_action", "resource",
                 "not_resource", "principal", "not_principal", "condition")

    def __init__(self, sid=None, effect=None, action=None, not_action=None,
                 resource=None, not_resource=None, principal=None,
                 not_principal=None, condition=None):
        self.sid = sid
        self.effect = effect
        self.action = action
        self.not_action = not_action
        self.resource = resource
        self.not_resource = not_resource
        self.principal = principal
        self.not_principal = not_principal
        self.condition = condition

    def effect_is(self, effect):
        return isinstance(self.effect, str) and self.effect.strip().lower() == effect.lower()


class Document:
    """The statements we could read, and whether that is all of them."""

    def __init__(self, statements=None, complete=True):
        self.statements = statements or []
        self.complete = complete


def _unresolved():
    return Document(complete=False)


def _listed(value):
    if value is None:
        return None
    return value if isinstance(value, list) else [value]


def _json_statement(st):
    return Statement(
        sid=st.get("Sid"),
        effect=st.get("Effect"),
        action=_listed(st.get("Action")),
        not_action=_listed(st.get("NotAction")),
        resource=_listed(st.get("Resource")),
        not_resource=_listed(st.get("NotResource")),
        principal=st.get("Principal"),
        not_principal=st.get("NotPrincipal"),
        condition=st.get("Condition"),
    )


def _json_document(doc):
    if not isinstance(doc, dict):
        return _unresolved()
    statements = doc.get("Statement")
    if statements is None:
        return Document()
    if isinstance(statements, dict):
        statements = [statements]
    if not isinstance(statements, list):
        return _unresolved()  # the statement list is itself an expression
    out = [_json_statement(st) for st in statements if isinstance(st, dict)]
    return Document(out, complete=len(out) == len(statements))


def _principals(blocks):
    """Principal element from aws_iam_policy_document principals blocks."""
    if not blocks:
        return None
    merged = {}
    for b in blocks:
        ptype = b.get("type")
        ids = _listed(b.get("identifiers")) or []
        if ptype == "*":
            return "*"  # type = "*" renders "Principal": "*"
        merged.setdefault(ptype, []).extend(ids)
    return merged


def _conditions(blocks):
    if not blocks:
        return None
    merged = {}
    for b in blocks:
        merged.setdefault(str(b.get("test")), {})[str(b.get("variable"))] = b.get("values")
    return merged


def _data_statement(b):
    return Statement(
        sid=b.get("sid"),
        effect=b.get("effect", "Allow"),  # the data source defaults to Allow
        action=_listed(b.get("actions")),
        not_action=_listed(b.get("not_actions")),
        resource=_listed(b.get("resources")),
        not_resource=_listed(b.get("not_resources")),
        principal=_principals(block(b, "principals")),
        not_principal=_principals(block(b, "not_principals")),
        condition=_conditions(block(b, "condition")),
    )


class ModuleIndex:
    """Data sources and locals, looked up in the module that references them."""

    def __init__(self, native_files_node):
        self._data = {}
        self._locals = {}
        for module, raw in hcl_files(native_files_node):
            data = raw.get("data")
            if isinstance(data, dict):
                for dtype, named in data.items():
                    if not isinstance(named, dict):
                        continue
                    for name, cfgs in named.items():
                        self._data.setdefault((module, dtype, name), []).extend(as_blocks(cfgs))
            for lb in as_blocks(raw.get("locals")):
                for key, value in lb.items():
                    self._locals[(module, key)] = value

    def data(self, module, dtype, name):
        return self._data.get((module, dtype, name), [])

    def local(self, module, name):
        return self._locals.get((module, name), _MISSING)


_MISSING = object()
_MAX_DEPTH = 8
_JSONENCODE = re.compile(r"\A\$\{\s*jsonencode\s*\((.*)\)\s*\}\Z", re.S)
_TRAVERSAL = re.compile(
    r"\A\$\{\s*([A-Za-z_][\w-]*(?:\[[^\]]*\])?(?:\.[A-Za-z_][\w-]*(?:\[[^\]]*\])?)*)\s*\}\Z"
)


def _traversal(value):
    """``"${data.x.y[0].json}"`` -> ``["data", "x", "y", "json"]``, else None."""
    if not isinstance(value, str):
        return None
    m = _TRAVERSAL.match(value.strip())
    if not m:
        return None
    return re.sub(r"\[[^\]]*\]", "", m.group(1)).split(".")


def _local_name(value):
    """``"${local.x}"`` -> ``"x"``. An indexed local (``local.x["k"]``) is
    one element of a collection we would otherwise mistake for the whole."""
    parts = _traversal(value)
    if parts and len(parts) == 2 and parts[0] == "local" and "[" not in value:
        return parts[1]
    return None


def _inline_locals(value, module, index, depth):
    """Substitute ``"${local.x}"`` leaves with the local's value."""
    if depth > _MAX_DEPTH:
        return value
    if isinstance(value, dict):
        return {k: _inline_locals(v, module, index, depth) for k, v in value.items()}
    if isinstance(value, list):
        return [_inline_locals(v, module, index, depth) for v in value]
    name = _local_name(value)
    if name is not None:
        found = index.local(module, name)
        if found is not _MISSING:
            return _inline_locals(found, module, index, depth + 1)
    return value


def _load_json(text):
    """Parse JSON holding Terraform interpolations, keeping each as text.

    One can contain quotes (``"${aws_s3_bucket.logs["arn"]}/*"``) or stand for a
    whole value (``"Resource": ${jsonencode(var.arns)}``), and neither is JSON
    until Terraform has rendered it.
    """
    reader = _Reader(text)
    out, in_string, i = [], False, 0
    while i < len(text):
        if text.startswith("${", i):
            end = reader._template_end(i + 2)
            quoted = json.dumps(text[i:end])
            out.append(quoted[1:-1] if in_string else quoted)
            i = end
            continue
        width = 2 if in_string and text[i] == "\\" else 1
        if text[i] == '"':
            in_string = not in_string
        out.append(text[i:i + width])
        i += width
    return json.loads("".join(out))


def resolve(value, module, index, depth=0):
    """Resolve a ``policy`` argument to a ``Document``."""
    if depth > _MAX_DEPTH or value is None:
        return _unresolved()
    if isinstance(value, dict):
        return _json_document(value)
    if not isinstance(value, str):
        return _unresolved()

    text = value.strip()
    if text in ("", "{}"):
        return Document()
    if text.startswith("{"):
        try:
            return _json_document(_load_json(text))
        except (ValueError, _Unparseable):
            return _unresolved()

    m = _JSONENCODE.match(text)
    if m:
        try:
            doc = parse_hcl_value(m.group(1))
        except Exception:  # one odd policy must not error the whole check
            return _unresolved()
        if isinstance(doc, str):  # jsonencode(local.doc)
            name = _local_name(doc)
            doc = _MISSING if name is None else index.local(module, name)
            if doc is _MISSING or isinstance(doc, str):
                return _unresolved()
        return _json_document(_inline_locals(doc, module, index, depth + 1))

    name = _local_name(text)
    if name is not None:
        found = index.local(module, name)
        return _unresolved() if found is _MISSING else resolve(found, module, index, depth + 1)
    parts = _traversal(text)
    if not parts:
        return _unresolved()
    if (len(parts) == 4 and parts[0] == "data" and parts[1] == "aws_iam_policy_document"
            and parts[3] in ("json", "minified_json")):
        cfgs = index.data(module, "aws_iam_policy_document", parts[2])
        if len(cfgs) != 1:
            return _unresolved()
        return _data_document(cfgs[0], module, index, depth + 1)
    return _unresolved()


def _data_document(cfg, module, index, depth):
    """Statements an aws_iam_policy_document renders, merging source and
    override documents as the provider does: a later statement with the same
    non-empty sid replaces an earlier one in place."""
    cfg = _inline_locals(cfg, module, index, depth)  # actions = local.admin_actions, and the like
    merged = []
    complete = [True]

    def add(statements):
        for st in statements:
            if isinstance(st.sid, str) and st.sid:
                for k, existing in enumerate(merged):
                    if existing.sid == st.sid:
                        merged[k] = st
                        break
                else:
                    merged.append(st)
            else:
                merged.append(st)

    def add_documents(values):
        if values is None:
            return
        if not isinstance(values, list):
            complete[0] = False  # the list itself is an expression
            return
        for v in values:
            doc = resolve(v, module, index, depth + 1)
            complete[0] = complete[0] and doc.complete
            add(doc.statements)

    # source_json / override_json are the pre-v5 single-document forms.
    add_documents(cfg.get("source_policy_documents"))
    add_documents(_listed(cfg.get("source_json")))
    own = [_data_statement(b) for b in block(cfg, "statement")]
    for d in dynamic_blocks(cfg, "statement"):
        own.extend(_data_statement(b) for b in block(d, "content"))
    add(own)
    add_documents(cfg.get("override_policy_documents"))
    add_documents(_listed(cfg.get("override_json")))
    return Document(merged, complete[0])


# ---------------------------------------------------------------------------
# IAM permission policies
# ---------------------------------------------------------------------------

_POLICY_TYPES = ("aws_iam_policy", "aws_iam_role_policy", "aws_iam_user_policy", "aws_iam_group_policy")


def identity_policies(native_files_node):
    """Yield ``(label, module, policy)`` for every IAM permissions policy.

    A policy used only as a permissions boundary is left out: a boundary caps
    what a role or user may be granted and grants nothing itself, so service
    wildcards in one are the expected shape rather than a finding. One that is
    also attached somewhere is a grant and stays in.
    """
    uses = list(_policy_uses(native_files_node))
    for module, rtype, name, cfg in iter_module_resources(native_files_node, *_POLICY_TYPES):
        if rtype == "aws_iam_policy" and _only_a_boundary(module, name, cfg, uses):
            continue
        yield address(module, rtype, name), module, cfg.get("policy")

    for module, _, name, cfg in iter_module_resources(native_files_node, "aws_iam_role"):
        for inline in block(cfg, "inline_policy"):
            if inline.get("policy") is None:
                continue  # an empty inline_policy {} only clears out-of-band policies
            yield address(module, "aws_iam_role", name, " inline_policy"), module, inline.get("policy")


_ATTACHMENT_KEYS = ("policy_arn", "policy_arns", "managed_policy_arns")


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)


def _policy_uses(native_files_node):
    """``(module, key, is_boundary, text)`` for every resource or module-call
    argument that could name an IAM policy."""
    for module, raw in hcl_files(native_files_node):
        calls = []
        resources = raw.get("resource")
        if isinstance(resources, dict):
            for named in resources.values():
                if isinstance(named, dict):
                    calls.extend((cfg, False) for cfgs in named.values() for cfg in as_blocks(cfgs))
        modules = raw.get("module")
        if isinstance(modules, dict):
            calls.extend((cfg, True) for cfgs in modules.values() for cfg in as_blocks(cfgs))
        for cfg, is_module_call in calls:
            for key, value in cfg.items():
                if key == "depends_on":
                    continue
                # A module passes a boundary on under its own name, e.g. role_permissions_boundary_arn.
                boundary = key == "permissions_boundary" or (is_module_call and "permissions_boundary" in key)
                for text in _strings(value):
                    if "aws_iam_policy." in text or ":policy/" in text:
                        yield module, key, boundary, text


def _arn_names(text, tail):
    """``text`` is a policy ARN ending in ``tail`` (``/<path><name>``). The
    account may be an expression; the path and name must be literal."""
    m = re.search(r":policy(/[^:]*)\Z", text.strip())
    return bool(m) and not is_interpolated(m.group(1)) and m.group(1) == tail


def _only_a_boundary(module, name, cfg, uses):
    policy_name, path = cfg.get("name"), cfg.get("path", "/")
    tail = None
    if (isinstance(policy_name, str) and policy_name and not is_interpolated(policy_name)
            and isinstance(path, str) and path.startswith("/") and path.endswith("/")
            and not is_interpolated(path)):
        tail = path + policy_name

    boundary = granted = False
    for m, key, is_boundary, text in uses:
        named = (m == module and references(text, "aws_iam_policy", name)) or (
            tail is not None and _arn_names(text, tail) and (is_boundary or key in _ATTACHMENT_KEYS))
        if named:
            if is_boundary:
                boundary = True
            else:
                granted = True
    return boundary and not granted


def action_matches(pattern, action):
    """IAM action matching: case-insensitive, with ``*`` and ``?`` wildcards."""
    if not isinstance(pattern, str) or is_interpolated(pattern):
        return False
    rx = "".join(".*" if ch == "*" else "." if ch == "?" else re.escape(ch) for ch in pattern.strip())
    return re.fullmatch(rx, action, re.IGNORECASE) is not None


def allows_action(st, action):
    """True if an Allow statement grants ``action``.

    A NotAction entry that is an expression might exclude it, so it does not.
    """
    if not st.effect_is("Allow"):
        return False
    if st.action is not None:
        return any(action_matches(p, action) for p in st.action)
    if st.not_action is not None:
        if any(not isinstance(p, str) or is_interpolated(p) for p in st.not_action):
            return False
        return not any(action_matches(p, action) for p in st.not_action)
    return False
