"""Require S3 buckets to have versioning enabled."""

from lunar_policy import Check
from helpers import iter_module_resources, attached_to, block, truthy, address, report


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

        failures, unverified = [], []
        for target in buckets:
            module, _, bname, bcfg = target
            bucket, names = address(module, "aws_s3_bucket", bname), (bcfg.get("bucket"),)
            if object_lock_on(bcfg) or any(truthy(v.get("enabled", False)) for v in block(bcfg, "versioning")):
                continue

            statuses = [
                (vname, vc.get("status"), certain)
                for vname, vcfg, certain in attached_to(versionings, "bucket", target, names)
                for vc in block(vcfg, "versioning_configuration")
            ]
            enabling = [certain for _, status, certain in statuses if status == "Enabled"]
            enabling += [certain for _, _, certain in attached_to(locks, "bucket", target, names)]
            if True in enabling:
                continue

            if enabling:
                unverified.append(bucket)
            elif statuses:
                vname, status, _ = statuses[0]
                failures.append(
                    "{} has versioning status {} (aws_s3_bucket_versioning.{}). "
                    "Set status = \"Enabled\".".format(bucket, _show(status), vname)
                )
            else:
                failures.append(
                    "{} does not enable versioning. Add an aws_s3_bucket_versioning "
                    "with status = \"Enabled\".".format(bucket)
                )
        report(c, failures, "versioning", unverified)
    return c


def _show(value):
    return "\"{}\"".format(value) if isinstance(value, str) else str(value)


if __name__ == "__main__":
    main()
