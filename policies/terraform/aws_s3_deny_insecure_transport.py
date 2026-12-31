"""Require S3 bucket policies to deny requests that do not use TLS."""

from lunar_policy import Check
from helpers import iter_module_resources, attached_to, address, is_interpolated, report
from policy_documents import ModuleIndex, resolve

YES, NO, UNKNOWN = "yes", "no", "unknown"


def _listed(value):
    return value if isinstance(value, list) else [value]


def _verdict(ok, *values):
    """YES if ``ok``; UNKNOWN if any value is an expression that might make it so."""
    if ok:
        return YES
    return UNKNOWN if any(is_interpolated(v) for v in values) else NO


def _principal(st):
    p = st.principal
    everyone = (isinstance(p, str) and p.strip() == "*") or (
        isinstance(p, dict) and any(isinstance(a, str) and a.strip() == "*" for a in _listed(p.get("AWS"))))
    if st.not_principal is not None:
        return NO
    return _verdict(everyone, *([p] if not isinstance(p, dict) else _listed(p.get("AWS"))))


def _condition(condition):
    """Exactly Bool/BoolIfExists aws:SecureTransport = false. Conditions are
    ANDed, so any further key would narrow the deny and let some plaintext
    requests through."""
    if is_interpolated(condition):
        return UNKNOWN
    if not isinstance(condition, dict) or len(condition) != 1:
        return NO
    (operator, keys), = condition.items()
    if is_interpolated(operator) or is_interpolated(keys):
        return UNKNOWN
    if str(operator).lower() not in ("bool", "boolifexists") or not isinstance(keys, dict) or len(keys) != 1:
        return NO
    (key, value), = keys.items()
    if is_interpolated(key):
        return UNKNOWN
    if key.lower() != "aws:securetransport":  # condition keys are case-insensitive
        return NO
    values = _listed(value)
    return _verdict(any(v is False or (isinstance(v, str) and v.strip().lower() == "false") for v in values), *values)


def tls_deny(st):
    """Whether a statement is AWS's canonical deny: Deny s3:* to everyone on
    the bucket's objects when aws:SecureTransport is false."""
    if st.action is None or st.resource is None or st.not_resource is not None:
        return NO
    # A reference to the bucket itself is its bare ARN, which object requests don't match.
    objects = [r for r in st.resource if not (isinstance(r, str) and "aws_s3_bucket." in r and not r.rstrip().endswith("*"))]
    parts = [
        _verdict(st.effect_is("Deny"), st.effect),
        _principal(st),
        _verdict(any(isinstance(a, str) and a.strip().lower() in ("*", "s3:*") for a in st.action), *st.action),
        _verdict(any(isinstance(r, str) and r.rstrip().endswith("*") for r in objects), *objects),
        _condition(st.condition),
    ]
    return NO if NO in parts else UNKNOWN if UNKNOWN in parts else YES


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

        failures, unverified = [], []
        for target in buckets:
            module, _, bname, bcfg = target
            bucket = address(module, "aws_s3_bucket", bname)
            policies = []
            if bcfg.get("policy") is not None:  # legacy inline argument
                policies.append(("aws_s3_bucket.{}".format(bname), bcfg.get("policy"), True))
            policies.extend(
                ("aws_s3_bucket_policy.{}".format(pname), pcfg.get("policy"), certain)
                for pname, pcfg, certain in attached_to(bucket_policies, "bucket", target, (bcfg.get("bucket"),))
            )

            if not policies:
                failures.append(
                    "{} has no bucket policy denying requests where "
                    "aws:SecureTransport is false.".format(bucket)
                )
                continue

            denying, unread = [], []
            for label, value, certain in policies:
                doc = resolve(value, module, index)
                verdicts = [tls_deny(st) for st in doc.statements]
                if YES in verdicts:
                    denying.append(certain)
                elif UNKNOWN in verdicts or not doc.complete:
                    unread.append(label)
            if True in denying:
                continue

            if denying:
                unverified.append(bucket)
            elif unread:
                failures.append(
                    "{}: the bucket policy in {} can't be fully read without "
                    "running Terraform, so its TLS deny can't be verified. Declare the deny "
                    "statically, with jsonencode() or an aws_iam_policy_document "
                    "statement.".format(bucket, ", ".join(unread))
                )
            else:
                failures.append(
                    "{}: the bucket policy ({}) does not deny s3:* to Principal "
                    "\"*\" on the bucket's objects when aws:SecureTransport is false.".format(
                        bucket, ", ".join(label for label, _, _ in policies))
                )
        report(c, failures, "the TLS deny", unverified)
    return c


if __name__ == "__main__":
    main()
