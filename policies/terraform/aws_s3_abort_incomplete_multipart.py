"""Require S3 buckets to abort incomplete multipart uploads with a lifecycle rule."""

from lunar_policy import Check
from helpers import iter_module_resources, points_at, block, dynamic_blocks, as_int, truthy, address


def _days_set(value):
    """A day count is set. An expression counts: any value S3 accepts aborts."""
    if value is None:
        return False
    days = as_int(value)
    return days is None or days >= 1


_NARROWING = (
    ("tag", "a tag filter"),
    ("and", "an and filter"),
    ("object_size_greater_than", "an object size filter"),
    ("object_size_less_than", "an object size filter"),
)


def _scope(prefix, narrowed):
    """``None`` if the rule covers the whole bucket, else what narrows it."""
    if narrowed:
        return narrowed
    if prefix is None or prefix == "":
        return None
    return "prefix \"{}\"".format(prefix)


def _legacy_rule(rule):
    """``(enabled, aborts, scope)`` for an inline aws_s3_bucket lifecycle_rule."""
    return (
        truthy(rule.get("enabled", False)),
        _days_set(rule.get("abort_incomplete_multipart_upload_days")),
        _scope(rule.get("prefix"), "a tag filter" if rule.get("tags") else None),
    )


def _split_rule(rule):
    """``(enabled, aborts, scope)`` for an aws_s3_bucket_lifecycle_configuration rule."""
    aborts = any(_days_set(a.get("days_after_initiation")) for a in block(rule, "abort_incomplete_multipart_upload"))
    filters = block(rule, "filter")
    if filters:
        f = filters[0]
        narrowed = next((phrase for key, phrase in _NARROWING if key in f), None)
        scope = _scope(f.get("prefix"), narrowed)
    else:
        # No filter: the provider sends the deprecated rule prefix, or "".
        scope = _scope(rule.get("prefix"), None)
    return rule.get("status") == "Enabled", aborts, scope


def main(node=None):
    c = Check(
        "aws-s3-abort-incomplete-multipart",
        "S3 buckets abort incomplete multipart uploads",
        node=node,
    )
    with c:
        native = c.get_node(".iac.native.terraform.files")
        if not native.exists():
            c.skip("No Terraform data found")

        buckets = list(iter_module_resources(native, "aws_s3_bucket"))
        if not buckets:
            c.skip("No S3 buckets found")

        configs = list(iter_module_resources(native, "aws_s3_bucket_lifecycle_configuration"))

        for module, _, bname, bcfg in buckets:
            names = (bcfg.get("bucket"),)
            mine = [lcfg for m, _, _, lcfg in configs
                    if m == module and points_at(lcfg, "bucket", "aws_s3_bucket", bname, names)]
            rules = [(r.get("id"), _legacy_rule(r)) for r in block(bcfg, "lifecycle_rule")]
            rules.extend((r.get("id"), _split_rule(r)) for lcfg in mine for r in block(lcfg, "rule"))

            if any(enabled and aborts and scope is None for _, (enabled, aborts, scope) in rules):
                continue

            near = [(rid, enabled, scope) for rid, (enabled, aborts, scope) in rules if aborts]
            detail = ""
            if near:
                rid, enabled, scope = near[0]
                label = "rule \"{}\"".format(rid) if isinstance(rid, str) and rid else "its abort rule"
                detail = " ({} is {})".format(label, "disabled" if not enabled else "limited to " + scope)
            elif dynamic_blocks(bcfg, "lifecycle_rule") or any(dynamic_blocks(lc, "rule") for lc in mine):
                detail = " (its rules come from a dynamic block, which can't be read without running Terraform)"
            c.fail(
                "{} has no enabled lifecycle rule that aborts incomplete multipart "
                "uploads across the whole bucket{}. Add a rule with "
                "abort_incomplete_multipart_upload and an empty filter.".format(
                    address(module, "aws_s3_bucket", bname), detail)
            )
    return c


if __name__ == "__main__":
    main()
