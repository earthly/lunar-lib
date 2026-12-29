"""Require S3 buckets to abort incomplete multipart uploads with a lifecycle rule."""

from lunar_policy import Check
from helpers import (
    iter_module_resources, attached_to, block, dynamic_blocks, as_int, truthy, is_interpolated, address, report,
)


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


def _gap(enabled, prefix, narrowed):
    """Why a rule that aborts uploads doesn't cover the whole bucket, or None."""
    if enabled is False:
        return "is disabled"
    if enabled is None:
        return "has a status that is not a literal value"
    if narrowed:
        return "is limited to " + narrowed
    if is_interpolated(prefix):
        return "has a prefix that is not a literal value"
    if prefix not in (None, ""):
        return "is limited to prefix \"{}\"".format(prefix)
    return None


def _legacy_rule(rule):
    """``(aborts, gap)`` for an inline aws_s3_bucket lifecycle_rule."""
    enabled = None if is_interpolated(rule.get("enabled")) else truthy(rule.get("enabled", False))
    return (
        _days_set(rule.get("abort_incomplete_multipart_upload_days")),
        _gap(enabled, rule.get("prefix"), "a tag filter" if rule.get("tags") else None),
    )


def _split_rule(rule):
    """``(aborts, gap)`` for an aws_s3_bucket_lifecycle_configuration rule."""
    status = rule.get("status")
    enabled = None if is_interpolated(status) else status == "Enabled"
    aborts = any(_days_set(a.get("days_after_initiation")) for a in block(rule, "abort_incomplete_multipart_upload"))
    filters = block(rule, "filter")
    if filters:
        f = filters[0]
        narrowed = next((phrase for key, phrase in _NARROWING if key in f), None)
        return aborts, _gap(enabled, f.get("prefix"), narrowed)
    # No filter: the provider sends the deprecated rule prefix, or "".
    return aborts, _gap(enabled, rule.get("prefix"), None)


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

        failures, unverified = [], []
        for target in buckets:
            module, _, bname, bcfg = target
            bucket = address(module, "aws_s3_bucket", bname)
            mine = list(attached_to(configs, "bucket", target, (bcfg.get("bucket"),)))
            rules = [(r.get("id"), _legacy_rule(r), True) for r in block(bcfg, "lifecycle_rule")]
            rules.extend((r.get("id"), _split_rule(r), certain) for _, lcfg, certain in mine for r in block(lcfg, "rule"))

            covering = [certain for _, (aborts, gap), certain in rules if aborts and gap is None]
            if True in covering:
                continue
            if covering:
                unverified.append(bucket)
                continue

            near = [(rid, gap) for rid, (aborts, gap), _ in rules if aborts]
            detail = ""
            if near:
                rid, gap = near[0]
                label = "rule \"{}\"".format(rid) if isinstance(rid, str) and rid else "its abort rule"
                detail = " ({} {})".format(label, gap)
            elif dynamic_blocks(bcfg, "lifecycle_rule") or any(dynamic_blocks(lcfg, "rule") for _, lcfg, _ in mine):
                detail = " (its rules come from a dynamic block, which can't be read without running Terraform)"
            failures.append(
                "{} has no enabled lifecycle rule that aborts incomplete multipart "
                "uploads across the whole bucket{}. Add a rule with "
                "abort_incomplete_multipart_upload and an empty filter.".format(bucket, detail)
            )
        report(c, failures, "the abort rule", unverified)
    return c


if __name__ == "__main__":
    main()
