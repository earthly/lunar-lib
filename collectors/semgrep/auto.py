#!/usr/bin/env python3
"""semgrep.auto: run Semgrep CE on the checked-out commit and record the attempt.

Every attempt this script controls writes `.sast.scan` and exits 0, failures
included: the hub keeps only a collector's newest run that wrote data, so a
failed rerun must write a record to replace an earlier green one. Coverage is
judged against our own `git ls-files` inventory, never Semgrep's file list.
"""

import datetime
import fnmatch
import hashlib
import json
import math
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

DEFAULT_LANGUAGES = (
    "typescript,javascript,python,go,java,kotlin,ruby,php,csharp,rust,"
    "scala,swift,c,cpp,bash,hcl,dockerfile"
)

EXTENSIONS = {
    ".ts": "typescript", ".tsx": "typescript", ".mts": "typescript", ".cts": "typescript",
    ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript", ".cjs": "javascript",
    ".py": "python", ".pyi": "python",
    ".go": "go",
    ".java": "java",
    ".kt": "kotlin", ".kts": "kotlin",
    ".rb": "ruby",
    ".php": "php",
    ".cs": "csharp",
    ".rs": "rust",
    ".scala": "scala",
    ".swift": "swift",
    ".c": "c", ".h": "c",
    ".cc": "cpp", ".cpp": "cpp", ".cxx": "cpp", ".hh": "cpp", ".hpp": "cpp", ".hxx": "cpp",
    ".sh": "bash", ".bash": "bash",
    ".tf": "hcl", ".hcl": "hcl",
    ".dockerfile": "dockerfile",
    ".yml": "yaml", ".yaml": "yaml",
    ".json": "json",
}

SHEBANGS = {
    "bash": "bash", "sh": "bash", "dash": "bash", "ksh": "bash",
    "python": "python", "python3": "python",
    "node": "javascript", "nodejs": "javascript",
    "ruby": "ruby", "php": "php",
}

# Rule-file language names that mean the same thing as ours.
RULE_LANGUAGE_ALIASES = {
    "ts": "typescript", "js": "javascript", "sh": "bash", "terraform": "hcl",
    "tf": "hcl", "py": "python", "kt": "kotlin", "c#": "csharp", "C#": "csharp",
    "rb": "ruby", "docker": "dockerfile", "c++": "cpp",
}

SEVERITY = {
    "CRITICAL": "critical",
    "ERROR": "high", "HIGH": "high",
    "WARNING": "medium", "MEDIUM": "medium",
    "INFO": "low", "LOW": "low",
}

MAX_ISSUES = 1000


class ScanFailed(Exception):
    """An attempt that ends with a `status: failed` record."""


def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def var(name, default=""):
    # The hub sets LUNAR_VAR_<NAME> and LUNAR_VAR_<UPPERNAME>. `lunar collector dev`
    # applies no manifest defaults, so every input has an in-script one too.
    for key in ("LUNAR_VAR_" + name.upper(), "LUNAR_VAR_" + name):
        if key in os.environ:
            return os.environ[key]
    return default


def log(msg):
    print(f"semgrep.auto: {msg}", file=sys.stderr)


def split_list(value):
    return [p.strip() for p in value.replace("\n", ",").split(",") if p.strip()]


def parse_accepted(value):
    """`glob: reason` per line; the reason is optional."""
    accepted = []
    for line in value.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        glob, _, reason = line.partition(":")
        accepted.append((glob.strip(), reason.strip()))
    return accepted


def matches(path, pattern):
    """gitignore-style match: an unanchored pattern matches at any depth, and a
    pattern matching a directory matches everything under it."""
    pattern = pattern.strip().rstrip("/")
    if not pattern:
        return False
    parts = path.split("/")
    if pattern.startswith("/"):
        pattern = pattern[1:]
        candidates = ["/".join(parts[:j]) for j in range(1, len(parts) + 1)]
    else:
        candidates = [
            "/".join(parts[i:j]) for i in range(len(parts)) for j in range(i + 1, len(parts) + 1)
        ]
    return any(fnmatch.fnmatchcase(c, pattern) for c in candidates)


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


# ---------------------------------------------------------------- ruleset


def github_token():
    app = var("github_app")
    if app:
        r = run(["lunar", "github-app", "get-token", app, "--permission", "contents=read"])
        if r.returncode == 0 and r.stdout.strip():
            log(f"GitHub auth: GitHub App {app}")
            return r.stdout.strip()
        if var("github_app_only", "false") == "true":
            raise ScanFailed(f"no token from GitHub App {app}, and github_app_only is set")
        log(f"GitHub auth: GH_TOKEN secret, because GitHub App {app} minted no token")
    return os.environ.get("LUNAR_SECRET_GH_TOKEN", "")


def ruleset_url(ruleset):
    """(url, headers) for a github://owner/repo/path@ref, an https URL, or a
    registry name such as p/default."""
    if ruleset.startswith("github://"):
        spec = ruleset[len("github://"):]
        if "@" not in spec or spec.count("/") < 2:
            raise ScanFailed(f"ruleset {ruleset} must look like github://owner/repo/path@ref")
        location, ref = spec.rsplit("@", 1)
        owner, repo, path = location.split("/", 2)
        headers = {"Accept": "application/vnd.github.raw"}
        token = github_token()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        url = f"https://api.github.com/repos/{owner}/{repo}/contents/{path}?ref={ref}"
        return url, headers
    if ruleset.startswith("https://"):
        return ruleset, {}
    if ruleset.startswith(("p/", "r/", "s/")):
        return f"https://semgrep.dev/c/{ruleset}", {}
    raise ScanFailed(
        f"ruleset {ruleset} isn't a github:// URI, an https URL, a file:// path or a registry name"
    )


def fetch_ruleset(ruleset, dest):
    if ruleset.startswith("file://"):
        try:
            with open(ruleset[len("file://"):], "rb") as f:
                body = f.read()
        except OSError as e:
            raise ScanFailed(f"ruleset can't be read: {e}") from e
        if not body:
            raise ScanFailed(f"ruleset {ruleset} is empty")
        with open(dest, "wb") as f:
            f.write(body)
        return hashlib.sha256(body).hexdigest()
    url, headers = ruleset_url(ruleset)
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            body = resp.read()
    except urllib.error.HTTPError as e:
        raise ScanFailed(f"ruleset fetch failed: HTTP {e.code} for {ruleset}") from e
    except (urllib.error.URLError, OSError) as e:
        raise ScanFailed(f"ruleset fetch failed: {getattr(e, 'reason', e)} for {ruleset}") from e
    if not body:
        raise ScanFailed(f"ruleset fetch returned an empty file for {ruleset}")
    with open(dest, "wb") as f:
        f.write(body)
    return hashlib.sha256(body).hexdigest()


def rule_counts(path):
    r = run(["yq", "-o=json", "-I=0", ".", path])
    if r.returncode != 0:
        raise ScanFailed(f"the ruleset isn't valid YAML: {r.stderr.strip()[:200]}")
    try:
        rules = (json.loads(r.stdout) or {}).get("rules") or []
    except (ValueError, AttributeError) as e:
        raise ScanFailed(f"the ruleset isn't a Semgrep rules file: {e}") from e
    by_language = {}
    for rule in rules:
        langs = {RULE_LANGUAGE_ALIASES.get(l, l) for l in (rule.get("languages") or [])}
        for lang in langs:
            by_language[lang] = by_language.get(lang, 0) + 1
    ids = {str(rule.get("id")) for rule in rules if rule.get("id")}
    return len(rules), dict(sorted(by_language.items(), key=lambda kv: (-kv[1], kv[0]))), ids


# ---------------------------------------------------------------- inventory


def language_of(path):
    name = os.path.basename(path)
    if name == "Dockerfile" or name.startswith("Dockerfile."):
        return "dockerfile"
    ext = os.path.splitext(name)[1].lower()
    if ext:
        return EXTENSIONS.get(ext)
    try:
        with open(path, "rb") as f:
            first = f.readline(200).decode("utf-8", "replace").strip()
    except OSError:
        return None
    if not first.startswith("#!"):
        return None
    words = first[2:].split()
    if not words:
        return None
    interp = os.path.basename(words[0])
    if interp == "env":
        args = [w for w in words[1:] if not w.startswith("-")]
        interp = args[0] if args else ""
    return SHEBANGS.get(interp)


def inventory():
    """Tracked files under the working directory, plus submodule paths."""
    r = run(["git", "ls-files", "-s", "-z"])
    if r.returncode != 0:
        raise ScanFailed(f"git ls-files failed: {r.stderr.strip()[:200]}")
    files, submodules = [], []
    for entry in r.stdout.split("\0"):
        if not entry:
            continue
        meta, _, path = entry.partition("\t")
        (submodules if meta.startswith("160000") else files).append(path)
    return files, submodules


def prepare_ignore_file():
    """Turn off Semgrep's built-in ignore list unless the repo has its own file.

    An empty .semgrepignore at the project root replaces the built-in list, so
    scope is the inventory minus the central `exclude` in every repo.
    """
    r = run(["git", "rev-parse", "--show-toplevel"])
    root = r.stdout.strip() if r.returncode == 0 else "."
    path = os.path.join(root, ".semgrepignore")
    if os.path.isfile(path):
        with open(path, "rb") as f:
            return {"file": ".semgrepignore", "sha256": hashlib.sha256(f.read()).hexdigest()}
    with open(path, "w"):
        pass
    return None


# ---------------------------------------------------------------- scan


def resource_limits():
    """Workers and per-file memory from the pod's cgroup limits.

    Semgrep sizes --jobs from the node's CPU count, so a 2-CPU pod on a big node
    would start a worker per node CPU and multiply memory past the pod's limit.
    The per-file cap turns a runaway file into an out_of_memory gap instead of
    an OOM-kill, which would leave no record at all.
    """
    jobs = os.cpu_count() or 1
    try:
        with open("/sys/fs/cgroup/cpu.max") as f:
            quota, period = f.read().split()[:2]
        if quota != "max":
            jobs = math.ceil(int(quota) / int(period))
    except (OSError, ValueError):
        pass
    jobs = max(1, min(jobs, 4))
    max_memory_mb = 0
    try:
        with open("/sys/fs/cgroup/memory.max") as f:
            raw = f.read().strip()
        if raw != "max":
            max_memory_mb = int(int(raw) * 0.7 / jobs / (1024 * 1024))
    except (OSError, ValueError):
        pass
    return jobs, max_memory_mb


def run_semgrep(rules_path, excludes, budget, out_path, jobs, max_memory_mb):
    cmd = [
        "semgrep", "scan", "--config", rules_path, "--json-output", out_path,
        "--verbose", "--metrics=off", "--disable-version-check", "--disable-nosem",
        "--jobs", str(jobs),
    ]
    if max_memory_mb > 0:
        cmd += ["--max-memory", str(max_memory_mb)]
    for pattern in excludes:
        cmd += ["--exclude", pattern]
    cmd.append(".")
    with tempfile.TemporaryFile(mode="w+") as errlog:
        try:
            proc = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=errlog, timeout=budget)
        except subprocess.TimeoutExpired as e:
            raise ScanFailed(f"time budget of {budget} s exceeded") from e
        if proc.returncode != 0:
            errlog.seek(0)
            tail = [l.strip() for l in errlog.read().splitlines() if l.strip()][-1:]
            raise ScanFailed(f"semgrep exited {proc.returncode}: {tail[0][:300] if tail else 'no output'}")
    try:
        with open(out_path) as f:
            return json.load(f)
    except (OSError, ValueError) as e:
        raise ScanFailed(f"semgrep's JSON output can't be read: {e}") from e


ERROR_REASONS = {
    "PartialParsing": "partial_parse",
    "Syntax error": "partial_parse",
    "Lexical error": "partial_parse",
    "Timeout": "timeout",
    "Out of memory": "out_of_memory",
    "OutOfMemory": "out_of_memory",
}


def error_type(err):
    t = err.get("type")
    return t[0] if isinstance(t, list) and t else (t or "")


def classify(files, in_scope_langs, excludes, accepted, report):
    """Coverage for each in-scope inventory file, judged against what Semgrep did."""
    scanned = set(report.get("paths", {}).get("scanned") or [])
    skipped = {}
    for s in report.get("paths", {}).get("skipped") or []:
        skipped.setdefault(s.get("path"), s.get("reason", ""))
    errors = {}
    for err in report.get("errors") or []:
        if err.get("path") and err["path"] not in errors:
            errors[err["path"]] = err

    by_language, gaps, excluded, other = {}, [], {}, 0
    analyzed = 0
    for path in files:
        lang = language_of(path)
        if lang not in in_scope_langs:
            other += 1
            continue
        hit = next((p for p in excludes if matches(path, p)), None)
        if hit or skipped.get(path) == "cli_exclude_flags_match":
            excluded.setdefault(hit or "(semgrep --exclude)", []).append(path)
            continue
        by_language[lang] = by_language.get(lang, 0) + 1
        gap = None
        if path in errors:
            err = errors[path]
            gap = {"file": path, "language": lang,
                   "reason": ERROR_REASONS.get(error_type(err), "analysis_failed")}
            spans = err.get("spans") or []
            if spans and spans[0].get("start", {}).get("line"):
                gap["line"] = spans[0]["start"]["line"]
        elif path in skipped:
            reason = skipped[path]
            if reason == "semgrepignore_patterns_match":
                gap = {"file": path, "language": lang, "reason": "ignored_by_repo"}
            elif "big" in reason or "size" in reason or "large" in reason:
                gap = {"file": path, "language": lang, "reason": "too_large"}
            else:
                gap = {"file": path, "language": lang, "reason": "analysis_failed", "detail": reason}
        elif path not in scanned:
            gap = {"file": path, "language": lang, "reason": "not_targeted"}
        if gap is None:
            analyzed += 1
            continue
        reason = next((r for g, r in accepted if matches(path, g)), None)
        if reason is not None:
            gap["accepted"] = True
            gap["accepted_reason"] = reason
        gaps.append(gap)

    if not gaps:
        status = "complete"
    elif all(g.get("accepted") for g in gaps):
        status = "complete_with_exceptions"
    else:
        status = "incomplete"
    return {
        "status": status,
        "inventory": {
            "files": len(files),
            "in_scope": sum(by_language.values()),
            "excluded": sum(len(v) for v in excluded.values()),
            "other": other,
            "by_language": dict(sorted(by_language.items())),
        },
        "analyzed": analyzed,
        "gaps": gaps,
        "excluded": [{"pattern": p, "files": sorted(v)} for p, v in sorted(excluded.items())],
    }


def suppressed(result):
    """A result on a line carrying a nosem/nosemgrep comment. CE's JSON reports
    `extra.lines` as "requires login", so read the lines from the checkout."""
    try:
        with open(result["path"], encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError:
        return False
    start = result.get("start", {}).get("line", 1)
    end = result.get("end", {}).get("line", start)
    return any("nosem" in lines[i - 1] for i in range(start, end + 1) if 0 < i <= len(lines))


def rule_id(check_id, ids):
    """Semgrep prefixes a local rules file's IDs with its directory; report the
    ID the ruleset declares."""
    if check_id in ids:
        return check_id
    tails = [i for i in ids if check_id.endswith("." + i)]
    return max(tails, key=len) if tails else check_id


def findings(report, ids=frozenset()):
    counts = {"critical": 0, "high": 0, "medium": 0, "low": 0}
    issues, quiet = [], []
    for res in report.get("results") or []:
        entry = {
            "rule": rule_id(res.get("check_id", ""), ids),
            "file": res.get("path", ""),
            "line": res.get("start", {}).get("line"),
        }
        if suppressed(res):
            quiet.append(entry)
            continue
        sev = SEVERITY.get(str(res.get("extra", {}).get("severity", "")).upper(), "low")
        counts[sev] += 1
        entry = {"severity": sev, **entry, "message": res.get("extra", {}).get("message", "")}
        issues.append(entry)
    counts["total"] = sum(counts.values())
    order = ["critical", "high", "medium", "low"]
    issues.sort(key=lambda i: (order.index(i["severity"]), i["file"], i["line"] or 0))
    return counts, issues, quiet


# ---------------------------------------------------------------- main


def collect(payload):
    r = subprocess.run(["lunar", "collect", "-j", ".sast", "-"], input=json.dumps(payload),
                       text=True)
    return r.returncode


def main():
    # Semgrep's curated registry set unless config says otherwise. It's fetched
    # per scan, never shipped: Semgrep's rules may not be redistributed.
    ruleset = var("ruleset", "p/default").strip()
    if not ruleset:
        log("ruleset is set to empty, so auto is off")
        return 0

    started = now()
    t0 = time.monotonic()
    sha = os.environ.get("LUNAR_COMPONENT_GIT_SHA") or run(["git", "rev-parse", "HEAD"]).stdout.strip()
    version = run(["semgrep", "--version"]).stdout.strip() or "unknown"
    source = {"tool": "semgrep", "version": version, "integration": "code"}
    scan = {
        "git_sha": sha,
        "started_at": started,
        "scanner": {"name": "semgrep", "version": version},
        "ruleset": {"source": ruleset},
    }
    payload = {"source": source}
    workdir = tempfile.mkdtemp(prefix="semgrep-auto-")
    try:
        rules_path = os.path.join(workdir, "rules.yaml")
        digest = fetch_ruleset(ruleset, rules_path)
        scan["ruleset"]["sha256"] = digest
        pinned = var("ruleset_sha256").strip().lower()
        if pinned and pinned != digest:
            raise ScanFailed(f"ruleset sha256 mismatch: pinned {pinned}, fetched {digest}")
        total, by_lang, ids = rule_counts(rules_path)
        if total == 0:
            raise ScanFailed("the ruleset has no rules")
        scan["ruleset"].update({"rules": total, "rules_by_language": by_lang})

        files, submodules = inventory()
        in_scope = set(split_list(var("languages", DEFAULT_LANGUAGES)))
        excludes = split_list(var("exclude"))
        accepted = parse_accepted(var("accepted_gaps"))
        repo_ignore = prepare_ignore_file()

        try:
            budget = int(var("time_budget_sec", "1200") or "1200")
        except ValueError:
            budget = 1200
        jobs, max_memory_mb = resource_limits()
        scan["limits"] = {"jobs": jobs, "max_memory_mb": max_memory_mb, "time_budget_sec": budget}
        report = run_semgrep(rules_path, excludes, budget, os.path.join(workdir, "out.json"),
                             jobs, max_memory_mb)
        if not (report.get("paths", {}).get("scanned") or []):
            raise ScanFailed("semgrep scanned 0 files")

        coverage = classify(files, in_scope, excludes, accepted, report)
        coverage["repo_ignore"] = repo_ignore
        if submodules:
            coverage["submodules"] = sorted(submodules)
        counts, issues, quiet = findings(report, ids)
        coverage["suppressed"] = quiet

        scan.update({"status": "completed", "error": "", "coverage": coverage})
        payload.update({
            "findings": counts,
            "summary": {f"has_{s}": counts[s] > 0 for s in ("critical", "high", "medium", "low")},
            "issues": issues[:MAX_ISSUES],
        })
        if len(issues) > MAX_ISSUES:
            scan["issues_truncated"] = len(issues) - MAX_ISSUES
        log(f"scanned {coverage['analyzed']}/{coverage['inventory']['in_scope']} in-scope files, "
            f"coverage {coverage['status']}, {counts['total']} findings")
    except ScanFailed as e:
        scan.update({"status": "failed", "error": str(e)})
        log(f"scan failed: {e}")
    finally:
        scan["finished_at"] = now()
        scan["duration_ms"] = int((time.monotonic() - t0) * 1000)

    payload["scan"] = scan
    rc = collect(payload)
    if rc != 0:
        log(f"lunar collect exited {rc}; the attempt couldn't be recorded")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
