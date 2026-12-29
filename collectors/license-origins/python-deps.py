"""Write the project's Python requirements to <dir>/requirements.txt and their
constraints to <dir>/constraints.txt, one plain `name[extras]spec` per line,
read statically from requirements.txt or else pyproject.toml.

These collectors run on pull requests, so pip must never build or import code
from the checkout. Only named requirements reach pip: URLs, local paths and pip
options are dropped, and nested -r and -c files must stay inside the checkout.
"""
import os
import re
import sys

try:
    from pip._vendor.packaging.requirements import Requirement
except ImportError:
    sys.exit("Warning: pip isn't installed; skipping Python dependencies")

try:
    import tomllib
except ImportError:  # Python < 3.11
    from pip._vendor import tomli as tomllib


def inside(path, root):
    real = os.path.realpath(path)
    return real if real.startswith(root + os.sep) and os.path.isfile(real) else None


# What pip gets: one token. In a space, quote, slash or newline pip could find an
# option, a path or another line, and `x===/../checkout` is a valid requirement.
SAFE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._,\[\]<>=!~*+-]*")
FLAGS = {"-r": "requirements", "--requirement": "requirements", "-c": "constraints", "--constraint": "constraints"}
ARCHIVES = (".whl", ".zip", ".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz", ".tar.xz", ".txz", ".tlz", ".tar.lz", ".tar.lzma")


def plain(text):
    try:
        req = Requirement(text.strip())
        # Evaluated here, never passed on: a marker string can hold any character.
        if req.url or (req.marker and not req.marker.evaluate()):
            return None
    except (ValueError, SyntaxError):
        return None
    extras = f"[{','.join(sorted(req.extras))}]" if req.extras else ""
    line = f"{req.name}{extras}{req.specifier}"
    # A bare file name such as foo-1.0.tar.gz is a local archive to pip.
    if req.name.lower().endswith(ARCHIVES) or line.lower().endswith(ARCHIVES):
        return None
    return line if SAFE.fullmatch(line) else None


def from_requirements(path, root, seen, kind="requirements"):
    real = inside(path, root)
    if not real or (kind, real) in seen:
        return
    seen.add((kind, real))
    # Like pip: byte-order marks count (PowerShell writes UTF-16), and a comment
    # line never continues onto the next.
    with open(real, "rb") as f:
        utf16 = f.read(2) in (b"\xff\xfe", b"\xfe\xff")
    with open(real, encoding="utf-16" if utf16 else "utf-8-sig", errors="replace") as f:
        text = re.sub(r"(?m)^[ \t]*#.*$", "", f.read())
    for line in text.replace("\\\n", "").splitlines():
        line = line.split(" #", 1)[0].split("\t#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("-"):
            for flag, nested_kind in FLAGS.items():
                if line.startswith(flag):
                    nested = os.path.join(os.path.dirname(real), line[len(flag):].lstrip(" \t=").strip("\"'"))
                    yield from from_requirements(nested, root, seen, nested_kind)
                    break
            continue
        # Per-requirement options such as --hash.
        req = plain(line.split(" --", 1)[0])
        if req:
            yield kind, req


def from_pyproject(path, root):
    real = inside(path, root)
    if not real:
        return
    with open(real, "rb") as f:
        data = tomllib.load(f)
    project = data.get("project")
    deps = project.get("dependencies") if isinstance(project, dict) else None
    for dep in deps if isinstance(deps, list) else []:
        req = plain(dep) if isinstance(dep, str) else None
        if req:
            yield req
    tool = data.get("tool")
    poetry = tool.get("poetry") if isinstance(tool, dict) else None
    deps = poetry.get("dependencies") if isinstance(poetry, dict) else None
    # Names only: Poetry's ^ and ~ constraints aren't PEP 440. Path, git and
    # URL dependencies aren't on the index, so a name lookup would be wrong.
    for name, spec in deps.items() if isinstance(deps, dict) else ():
        local = isinstance(spec, dict) and spec.keys() & {"path", "git", "url", "file"}
        req = plain(name) if name.lower() != "python" and not local else None
        if req:
            yield req


def main(out):
    root = os.path.realpath(".")
    try:
        if os.path.isfile("requirements.txt"):
            reqs = list(from_requirements("requirements.txt", root, set()))
        elif os.path.isfile("pyproject.toml"):
            reqs = [("requirements", req) for req in from_pyproject("pyproject.toml", root)]
        else:
            reqs = []
    except Exception as e:
        print(f"Warning: could not read Python requirements ({type(e).__name__}: {e})", file=sys.stderr)
        return
    files = {
        "requirements.txt": [req for kind, req in reqs if kind == "requirements"],
        # The requirements too, so packages installed one by one keep to every
        # pin. pip allows no extras here.
        "constraints.txt": [re.sub(r"\[.*\]", "", req) for _, req in reqs],
    }
    for name, lines in files.items():
        with open(os.path.join(out, name), "w") as f:
            f.writelines(f"{line}\n" for line in dict.fromkeys(lines))


main(sys.argv[1])
