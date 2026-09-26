"""Require S3 Object Lock on the buckets the object_lock_buckets input names."""

from fnmatch import fnmatchcase

from lunar_policy import Check, variable_or_default
from helpers import iter_module_resources, points_at, block, truthy, parse_list_input, address, not_true_reason


def in_scope(bname, bcfg, patterns):
    """Patterns match the resource name or the bucket's name/prefix argument."""
    candidates = [bname, "aws_s3_bucket." + bname]
    candidates += [bcfg.get(k) for k in ("bucket", "bucket_prefix") if isinstance(bcfg.get(k), str)]
    return any(fnmatchcase(cand, p) for cand in candidates for p in patterns)


def main(node=None):
    c = Check("aws-s3-object-lock-enabled", "Designated S3 buckets have Object Lock enabled", node=node)
    with c:
        native = c.get_node(".iac.native.terraform.files")
        if not native.exists():
            c.skip("No Terraform data found")

        patterns = parse_list_input(variable_or_default("object_lock_buckets", ""))
        # Which data needs WORM retention is the organisation's call; there is
        # no bucket we could safely assume on its behalf.
        if not patterns:
            c.skip("No buckets configured in object_lock_buckets")

        buckets = [
            (module, bname, bcfg)
            for module, _, bname, bcfg in iter_module_resources(native, "aws_s3_bucket")
            if in_scope(bname, bcfg, patterns)
        ]
        if not buckets:
            c.skip("No S3 buckets match object_lock_buckets")

        locks = list(iter_module_resources(native, "aws_s3_bucket_object_lock_configuration"))
        for module, bname, bcfg in buckets:
            if truthy(bcfg.get("object_lock_enabled", False)):
                continue
            if any(ol.get("object_lock_enabled") == "Enabled" for ol in block(bcfg, "object_lock_configuration")):
                continue  # legacy inline block
            names = (bcfg.get("bucket"),)
            if any(
                m == module
                and points_at(lk, "bucket", "aws_s3_bucket", bname, names)
                and lk.get("object_lock_enabled", "Enabled") == "Enabled"  # the only valid value, and the default
                for m, _, _, lk in locks
            ):
                continue
            why = ("does not enable Object Lock" if "object_lock_enabled" not in bcfg
                   else not_true_reason(bcfg, "object_lock_enabled"))
            c.fail(
                "{} matches object_lock_buckets but {}. Set object_lock_enabled = true or add an "
                "aws_s3_bucket_object_lock_configuration.".format(address(module, "aws_s3_bucket", bname), why)
            )
    return c


if __name__ == "__main__":
    main()
