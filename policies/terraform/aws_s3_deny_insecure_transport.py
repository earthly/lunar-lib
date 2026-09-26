"""Require S3 bucket policies to deny requests that do not use TLS."""

from lunar_policy import Check
from helpers import iter_module_resources, points_at, address
from policy_documents import ModuleIndex, resolve


def _everyone(principal):
    if isinstance(principal, str):
        return principal.strip() == "*"
    if isinstance(principal, dict):
        aws = principal.get("AWS")
        return any(isinstance(p, str) and p.strip() == "*" for p in (aws if isinstance(aws, list) else [aws]))
    return False


def _insecure_transport_only(condition):
    """The condition is exactly Bool/BoolIfExists aws:SecureTransport = false.

    Conditions are ANDed, so any further key would narrow the deny and let
    some plaintext requests through.
    """
    if not isinstance(condition, dict) or len(condition) != 1:
        return False
    (operator, keys), = condition.items()
    if str(operator).lower() not in ("bool", "boolifexists"):
        return False
    if not isinstance(keys, dict) or len(keys) != 1:
        return False
    (key, value), = keys.items()
    if str(key).lower() != "aws:securetransport":  # condition keys are case-insensitive
        return False
    values = value if isinstance(value, list) else [value]
    return any(v is False or (isinstance(v, str) and v.strip().lower() == "false") for v in values)


def denies_insecure_transport(st):
    """A statement shaped like AWS's canonical example: Deny s3:* to everyone
    on the bucket's objects when aws:SecureTransport is false."""
    return (
        st.effect_is("Deny")
        and st.not_principal is None
        and _everyone(st.principal)
        and st.action is not None
        and any(isinstance(a, str) and a.strip().lower() in ("*", "s3:*") for a in st.action)
        and st.not_resource is None
        and st.resource is not None
        and any(isinstance(r, str) and r.rstrip().endswith("*") for r in st.resource)
        and _insecure_transport_only(st.condition)
    )


def main(node=None):
    c = Check("aws-s3-deny-insecure-transport", "S3 bucket policies deny non-TLS requests", node=node)
    with c:
        native = c.get_node(".iac.native.terraform.files")
        if not native.exists():
            c.skip("No Terraform data found")

        buckets = list(iter_module_resources(native, "aws_s3_bucket"))
        if not buckets:
            c.skip("No S3 buckets found")

        index = ModuleIndex(native)
        bucket_policies = list(iter_module_resources(native, "aws_s3_bucket_policy"))

        for module, _, bname, bcfg in buckets:
            bucket = address(module, "aws_s3_bucket", bname)
            names = (bcfg.get("bucket"),)
            policies = []
            if bcfg.get("policy") is not None:  # legacy inline argument
                policies.append(("aws_s3_bucket.{}".format(bname), bcfg.get("policy")))
            policies.extend(
                ("aws_s3_bucket_policy.{}".format(pname), pcfg.get("policy"))
                for m, _, pname, pcfg in bucket_policies
                if m == module and points_at(pcfg, "bucket", "aws_s3_bucket", bname, names)
            )

            if not policies:
                c.fail(
                    "{} has no bucket policy denying requests where "
                    "aws:SecureTransport is false.".format(bucket)
                )
                continue

            docs = [(label, resolve(value, module, index)) for label, value in policies]
            if any(denies_insecure_transport(st) for _, doc in docs for st in doc.statements):
                continue

            unread = [label for label, doc in docs if not doc.complete]
            if unread:
                c.fail(
                    "{}: the bucket policy in {} can't be fully read without "
                    "running Terraform, so its TLS deny can't be verified. Declare the deny "
                    "statically, with jsonencode() or an aws_iam_policy_document "
                    "statement.".format(bucket, ", ".join(unread))
                )
            else:
                c.fail(
                    "{}: the bucket policy ({}) does not deny s3:* to Principal "
                    "\"*\" on the bucket's objects when aws:SecureTransport is false.".format(
                        bucket, ", ".join(label for label, _ in docs))
                )
    return c


if __name__ == "__main__":
    main()
