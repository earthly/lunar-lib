"""Check that every npm package packed in CI holds the files its package.json promises."""
from lunar_policy import Check, variable_or_default

RECORDS = ".lang.nodejs.packed_packages"
NO_EVIDENCE = (
    "No packed npm package was inspected in CI for this Node.js project, so its entry points can't be "
    "checked. Run `npm pack`, `pnpm pack` or `yarn pack` in CI on runners with the Lunar CI/CD Tracer, "
    "include the nodejs collector's packed-entrypoints sub-collector for that package manager, and set "
    "its pack_destination input."
)
FIX = "Check the build output and the package's `files` list."


def parse_require(value):
    """Parse the require_packed_entrypoints input; raise ValueError unless it is "true" or "false"."""
    text = str(value).strip().lower()
    if text in ("", "false"):
        return False
    if text == "true":
        return True
    raise ValueError(f'must be "true" or "false", got "{value}"')


def latest_attempts(records):
    """Drop the records a re-run replaced.

    Lunar merges the records of every CI run it collects at a commit and never
    drops one, so every pack of the commit is here, and so are both attempts of a
    re-run. A re-run replaces its own earlier attempt (same run, job and step) but
    never stands in for a different run, job or step.

    The legs of a GitHub matrix share a job name and step, so re-running only some
    legs drops the others' earlier records. Adding the package name to the key
    would stop a fixed re-run from clearing an error record, which has no name, so
    the README tells matrix users to re-run all jobs instead.
    """
    entries = [r for r in records if isinstance(r, dict)]

    def key(r):
        return (r.get("run_id"), r.get("job"), r.get("step"))

    latest = {}
    for r in entries:
        latest[key(r)] = max(latest.get(key(r), 0), r.get("attempt") or 0)
    return [r for r in entries if (r.get("attempt") or 0) == latest[key(r)]]


def describe_missing(package, target):
    """Say which public import, default file or command of the package has no file behind it."""
    field, key, path = target.get("field"), target.get("key"), target.get("target")
    if field == "exports":
        subpath = key[1:] if key and key.startswith("./") else ""
        via = f" for `{target['condition']}`" if target.get("condition") else ""
        return f"`{package}{subpath}` points to `{path}`{via}"
    if field == "bin":
        return f"The `{key}` command of `{package}` points to `{path}`"
    return f"`{field}` of `{package}` points to `{path}`"


def problems_in(record):
    """Describe what is wrong with one inspected archive, naming the package and the run."""
    package = record.get("name") or record.get("archive") or "the npm package"
    run = " / ".join(str(p) for p in (record.get("pipeline"), record.get("job")) if p)
    where = ", ".join(p for p in (record.get("archive"), f"packed in {run}" if run else "") if p)
    where = f" ({where})" if where else ""

    if record.get("error"):
        return [f"The npm package could not be inspected{where}: {record['error']}"]
    return [
        f"{describe_missing(package, t)}, but that file is missing from the package{where}. {FIX}"
        for t in record.get("missing_targets") or []
    ]


def check_packed_entrypoints_exist(node=None, require=None):
    """Check that the packed npm packages hold every file named by main, bin and exports."""
    if require is None:
        require = variable_or_default("require_packed_entrypoints", "false")

    c = Check("packed-entrypoints-exist", "Ensures packed npm packages hold the files they promise", node=node)
    with c:
        records_node = c.get_node(RECORDS)
        # exists() keeps the check pending until collection finishes.
        records = records_node.get_value() if records_node.exists() else None
        records = latest_attempts(records) if isinstance(records, list) else []
        if not records:
            try:
                required = parse_require(require)
            except ValueError as e:
                c.fail(f"require_packed_entrypoints {e}")
                return c
            if not required:
                c.skip("No packed npm package was inspected in CI")
            project = c.get_node(".lang.nodejs.project_exists")
            if not (project.exists() and project.get_value()):
                c.skip("No Node.js project detected and no packed npm package inspected in CI")
            # Pending until collection finishes, then fails. Asserting on the first
            # entry also covers an empty list recorded before CI is done.
            c.assert_exists(f"{RECORDS}[0]", NO_EVIDENCE)
            return c

        # Any pack of this commit with a problem fails, whichever run it came from:
        # one run's good archive says nothing about another run's archive.
        problems = list(dict.fromkeys(p for r in records for p in problems_in(r)))
        if not problems and not any(r.get("checked_target_count") for r in records):
            # No count: the same pack recorded by two runs would be counted twice.
            unsupported = any(r.get("unsupported_targets") for r in records)
            listed = " Entries it can't evaluate yet are listed in unsupported_targets." if unsupported else ""
            c.skip(f"The packed package names no file in main, bin or exports that this check can verify.{listed}")
        # One finding per problem. With none, the assertion records the pass.
        c.assert_true(not problems, problems[0] if problems else "")
        for problem in problems[1:]:
            c.fail(problem)
    return c


if __name__ == "__main__":
    check_packed_entrypoints_exist()
