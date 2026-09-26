"""Require S3 buckets to have versioning enabled."""

from lunar_policy import Check
from helpers import iter_module_resources, points_at, block, truthy, address


def object_lock_on(bcfg):
    """Object Lock is on the bucket itself. S3 enables versioning with it and
    will not let it be suspended."""
    if truthy(bcfg.get("object_lock_enabled", False)):
        return True
    return any(
        ol.get("object_lock_enabled") == "Enabled" for ol in block(bcfg, "object_lock_configuration")
    )


def main(node=None):
    c = Check("aws-s3-versioning-enabled", "S3 buckets have versioning enabled", node=node)
    with c:
        native = c.get_node(".iac.native.terraform.files")
        if not native.exists():
            c.skip("No Terraform data found")

        buckets = list(iter_module_resources(native, "aws_s3_bucket"))
        if not buckets:
            c.skip("No S3 buckets found")

        versionings = list(iter_module_resources(native, "aws_s3_bucket_versioning"))
        locks = list(iter_module_resources(native, "aws_s3_bucket_object_lock_configuration"))

        for module, _, bname, bcfg in buckets:
            names = (bcfg.get("bucket"),)
            if any(truthy(v.get("enabled", False)) for v in block(bcfg, "versioning")):
                continue
            if object_lock_on(bcfg) or any(
                m == module and points_at(lk, "bucket", "aws_s3_bucket", bname, names)
                for m, _, _, lk in locks
            ):
                continue

            statuses = [
                (vname, vc.get("status"))
                for m, _, vname, vcfg in versionings
                if m == module and points_at(vcfg, "bucket", "aws_s3_bucket", bname, names)
                for vc in block(vcfg, "versioning_configuration")
            ]
            if any(status == "Enabled" for _, status in statuses):
                continue

            if statuses:
                vname, status = statuses[0]
                c.fail(
                    "{} has versioning status {} (aws_s3_bucket_versioning.{}). "
                    "Set status = \"Enabled\".".format(address(module, "aws_s3_bucket", bname), _show(status), vname)
                )
            else:
                c.fail(
                    "{} does not enable versioning. Add an aws_s3_bucket_versioning "
                    "with status = \"Enabled\".".format(address(module, "aws_s3_bucket", bname))
                )
    return c


def _show(value):
    return "\"{}\"".format(value) if isinstance(value, str) else str(value)


if __name__ == "__main__":
    main()
