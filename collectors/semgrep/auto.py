#!/usr/bin/env python3
"""semgrep.auto: run Semgrep CE on the checked-out commit and record the attempt.

Every attempt this script controls writes `.sast.scan` and exits 0, failures
included: the hub keeps only a collector's newest run that wrote data, so a
failed rerun must write a record to replace an earlier green one. Coverage is
judged against our own `git ls-files` inventory, never Semgrep's file list, and
only language rules count toward it: generic/regex rules touch every file.
"""

import datetime
import fnmatch
import hashlib
import json
import math
import os
import re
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

# Rules in these languages match text, not a parsed file, so they add findings
# but never count as having scanned a file.
TEXT_LANGUAGES = {"generic", "regex"}

# Semgrep 1.188's own nosemgrep patterns (semgrep/constants.py). --disable-nosem
# reports every result, so suppression is re-applied here the same way.
_NOSEM_IDS = r"(?:[:=][\s]?(?P<ids>([^,\s](?:[,\s]+)?)+))?"
NOSEM_INLINE = re.compile(r" nosem(?:grep)?" + _NOSEM_IDS, re.IGNORECASE)
NOSEM_PREVIOUS_LINE = re.compile(r"^[^a-zA-Z0-9]* nosem(?:grep)?" + _NOSEM_IDS, re.IGNORECASE)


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


def semgrep_env():
    """Semgrep opens ~/.semgrep/settings.yml and its log on every start and exits 2
    when it can't, e.g. when the pod's uid doesn't own them. Give it its own."""
    state = tempfile.mkdtemp(prefix="semgrep-state-")
    env = dict(os.environ)
    env.update({
        "SEMGREP_SETTINGS_FILE": os.path.join(state, "settings.yml"),
        "SEMGREP_LOG_FILE": os.path.join(state, "semgrep.log"),
        "SEMGREP_VERSION_CACHE_PATH": os.path.join(state, "version"),
    })
    return env


# ---------------------------------------------------------------- ruleset


def github_token(owner, repo):
    app = var("github_app")
    if app:
        # Mint for the ruleset's repo, not the component's org: narrower, and it
        # works when the ruleset lives in another org.
        r = run(["lunar", "github-app", "get-token", app, "--permission", "contents=read",
                 "--owner", owner, "--repo", repo])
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
        token = github_token(owner, repo)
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
    except Exception as e:  # URLError, OSError, http.client.IncompleteRead, ...
        raise ScanFailed(f"ruleset fetch failed: {getattr(e, 'reason', e)} for {ruleset}") from e
    if not body:
        raise ScanFailed(f"ruleset fetch returned an empty file for {ruleset}")
    with open(dest, "wb") as f:
        f.write(body)
    return hashlib.sha256(body).hexdigest()


def load_rules(path):
    r = run(["yq", "-o=json", "-I=0", ".", path])
    if r.returncode != 0:
        raise ScanFailed(f"the ruleset isn't valid YAML: {r.stderr.strip()[:200]}")
    try:
        rules = (json.loads(r.stdout) or {}).get("rules") or []
    except (ValueError, AttributeError) as e:
        raise ScanFailed(f"the ruleset isn't a Semgrep rules file: {e}") from e
    if not isinstance(rules, list) or not all(isinstance(x, dict) for x in rules):
        raise ScanFailed("the ruleset isn't a Semgrep rules file: `rules` isn't a list of rules")
    return rules


def rule_counts(rules):
    by_language = {}
    for rule in rules:
        langs = {RULE_LANGUAGE_ALIASES.get(l, l) for l in (rule.get("languages") or [])}
        for lang in langs:
            by_language[lang] = by_language.get(lang, 0) + 1
    ids = {str(rule.get("id")) for rule in rules if rule.get("id")}
    return dict(sorted(by_language.items(), key=lambda kv: (-kv[1], kv[0]))), ids


def is_text_rule(rule):
    langs = set(rule.get("languages") or [])
    return bool(langs) and langs <= TEXT_LANGUAGES


def write_rules(path, rules):
    # JSON is valid YAML, so Semgrep reads it as a rules file.
    with open(path, "w") as f:
        json.dump({"rules": rules}, f)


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
    """Tracked files under the working directory, plus submodules and symlinks.

    Names are bytes to git; os.fsdecode keeps a non-UTF-8 name usable as a path.
    """
    r = subprocess.run(["git", "ls-files", "-s", "-z"], capture_output=True)
    if r.returncode != 0:
        raise ScanFailed(f"git ls-files failed: {os.fsdecode(r.stderr).strip()[:200]}")
    files, submodules, symlinks = [], [], []
    for entry in r.stdout.split(b"\0"):
        if not entry:
            continue
        meta, _, raw = entry.partition(b"\t")
        path = os.fsdecode(raw)
        if meta.startswith(b"160000"):
            submodules.append(path)
        elif meta.startswith(b"120000"):
            symlinks.append(path)
        else:
            files.append(path)
    return files, submodules, symlinks


def describe_symlinks(symlinks, files):
    """Semgrep skips symlinks, so a link is never a gap: a tracked target is
    judged on its own, and one outside the inventory is listed as untracked."""
    tracked = set(files)
    out = []
    for link in sorted(symlinks):
        try:
            dest = os.readlink(link)
        except OSError:
            dest = ""
        target = os.path.normpath(os.path.join(os.path.dirname(link), dest)) if dest else ""
        out.append({"link": link, "target": target, "target_tracked": target in tracked})
    return out


def prepare_ignore_file():
    """Turn off Semgrep's built-in ignore list unless the repo has its own file.

    An empty .semgrepignore at the project root replaces the built-in list, so
    scope is the inventory minus the central `exclude` in every repo. Returns the
    repo's file (if any) and the path this run created, to remove afterwards.
    """
    r = run(["git", "rev-parse", "--show-toplevel"])
    root = r.stdout.strip() if r.returncode == 0 else "."
    path = os.path.join(root, ".semgrepignore")
    if os.path.isfile(path):
        tracked = bool(run(["git", "-C", root, "ls-files", "--", ".semgrepignore"]).stdout.strip())
        with open(path, "rb") as f:
            info = {"file": ".semgrepignore", "sha256": hashlib.sha256(f.read()).hexdigest()}
        if not tracked:
            info["tracked"] = False
        return info, None
    with open(path, "w"):
        pass
    return None, path


# ---------------------------------------------------------------- scan


def resource_limits():
    """Workers and per-file memory from the pod's cgroup limits.

    Semgrep already sizes its workers from the CPU quota; passing the same figure
    puts it in the record. The per-file memory cap is the guard: a runaway file
    becomes an out_of_memory gap instead of an OOM-kill that would leave no record.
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


def run_semgrep(rules_path, excludes, budget, out_path, jobs, max_memory_mb, env=None):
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
            proc = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=errlog, timeout=budget, env=env)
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


def _nosem_covers(match, rule_ids):
    if not match:
        return False
    ids = match.group("ids")
    if not ids:
        return True
    return any(any(r == i or r.endswith("." + i) for r in rule_ids)
               for i in re.split(r"[,\s]+", ids.strip()) if i)


def suppressed(result, rule_ids, cache):
    """Semgrep's rule: a nosem comment on the match's first line, or alone on the
    line above, optionally scoped to rule IDs. CE's JSON reports `extra.lines` as
    "requires login", so the lines come from the checkout."""
    path = result.get("path", "")
    if path not in cache:
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                cache[path] = f.read().splitlines()
        except OSError:
            cache[path] = []
    lines = cache[path]
    start = result.get("start", {}).get("line", 0)
    if not 0 < start <= len(lines):
        return False
    if _nosem_covers(NOSEM_INLINE.search(lines[start - 1]), rule_ids):
        return True
    return start > 1 and _nosem_covers(NOSEM_PREVIOUS_LINE.match(lines[start - 2]), rule_ids)


def rule_id(check_id, ids):
    """Semgrep prefixes a local rules file's IDs with its directory; report the
    ID the ruleset declares."""
    if check_id in ids:
        return check_id
    tails = [i for i in ids if check_id.endswith("." + i)]
    return max(tails, key=len) if tails else check_id


def findings(results, ids=frozenset()):
    counts = {"critical": 0, "high": 0, "medium": 0, "low": 0}
    issues, quiet, cache = [], [], {}
    for res in results:
        entry = {
            "rule": rule_id(res.get("check_id", ""), ids),
            "file": res.get("path", ""),
            "line": res.get("start", {}).get("line"),
        }
        if suppressed(res, {entry["rule"], res.get("check_id", "")}, cache):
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
    # No default ruleset: nothing is scanned or fetched until config names one,
    # and the run fails so the missing setting is visible. Writing nothing keeps
    # every Component JSON and verdict as it was.
    ruleset = var("ruleset", "").strip()
    if not ruleset:
        log("no ruleset configured. Set the `ruleset` input to a ruleset you own or "
            "are licensed to use (for example p/default where Semgrep's license permits), "
            "or leave auto out with `exclude: [auto]`.")
        return 1

    started = now()
    t0 = time.monotonic()
    sha = os.environ.get("LUNAR_COMPONENT_GIT_SHA") or run(["git", "rev-parse", "HEAD"]).stdout.strip()
    senv = semgrep_env()
    version = run(["semgrep", "--version"], env=senv).stdout.strip() or "unknown"
    source = {"tool": "semgrep", "version": version, "integration": "code"}
    scan = {
        "git_sha": sha,
        "started_at": started,
        "scanner": {"name": "semgrep", "version": version},
        "ruleset": {"source": ruleset},
    }
    payload = {"source": source}
    workdir = tempfile.mkdtemp(prefix="semgrep-auto-")
    created_ignore = None
    try:
        rules_path = os.path.join(workdir, "rules.yaml")
        digest = fetch_ruleset(ruleset, rules_path)
        scan["ruleset"]["sha256"] = digest
        pinned = var("ruleset_sha256").strip().lower()
        if pinned and pinned != digest:
            raise ScanFailed(f"ruleset sha256 mismatch: pinned {pinned}, fetched {digest}")
        rules = load_rules(rules_path)
        if not rules:
            raise ScanFailed("the ruleset has no rules")
        by_lang, ids = rule_counts(rules)
        scan["ruleset"].update({"rules": len(rules), "rules_by_language": by_lang})

        files, submodules, symlinks = inventory()
        in_scope = set(split_list(var("languages", DEFAULT_LANGUAGES)))
        excludes = split_list(var("exclude"))
        accepted = parse_accepted(var("accepted_gaps"))
        repo_ignore, created_ignore = prepare_ignore_file()

        try:
            budget = int(var("time_budget_sec", "1200") or "1200")
        except ValueError:
            budget = 1200
        deadline = t0 + budget
        jobs, max_memory_mb = resource_limits()
        scan["limits"] = {"jobs": jobs, "max_memory_mb": max_memory_mb, "time_budget_sec": budget}

        # Two passes: language rules decide coverage, because generic/regex
        # rules reach every file and would mark it scanned whether or not a rule
        # for its language ran. Text rules still add findings.
        reports = {}
        for kind, subset in (("lang", [r for r in rules if not is_text_rule(r)]),
                             ("text", [r for r in rules if is_text_rule(r)])):
            if not subset:
                reports[kind] = {}
                continue
            remaining = int(deadline - time.monotonic())
            if remaining <= 0:
                raise ScanFailed(f"time budget of {budget} s exceeded")
            subset_path = os.path.join(workdir, f"rules-{kind}.json")
            write_rules(subset_path, subset)
            reports[kind] = run_semgrep(subset_path, excludes, remaining,
                                        os.path.join(workdir, f"out-{kind}.json"), jobs, max_memory_mb, senv)
        if not any(r.get("paths", {}).get("scanned") for r in reports.values()):
            raise ScanFailed("semgrep scanned 0 files")
        report = reports["lang"]

        coverage = classify(files, in_scope, excludes, accepted, report)
        coverage["repo_ignore"] = repo_ignore
        if submodules:
            coverage["submodules"] = sorted(submodules)
        if symlinks:
            coverage["symlinks"] = describe_symlinks(symlinks, files)
        results = (reports["lang"].get("results") or []) + (reports["text"].get("results") or [])
        counts, issues, quiet = findings(results, ids)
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
    except Exception as e:  # anything unexpected still records a failed attempt
        scan.update({"status": "failed", "error": f"{type(e).__name__}: {str(e)[:300]}"})
        log(f"scan failed unexpectedly: {type(e).__name__}: {e}")
    finally:
        if created_ignore:
            try:
                os.remove(created_ignore)
            except OSError:
                pass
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
