"""Require Secrets Manager resource policies to be applied with BlockPublicPolicy."""

from lunar_policy import Check
from helpers import iter_module_resources, truthy, not_true_reason, address
from policy_documents import ModuleIndex, resolve


def main(node=None):
    c = Check(
        "aws-secretsmanager-block-public-policy",
        "Secrets Manager resource policies block public access",
        node=node,
    )
    with c:
        native = c.get_node(".iac.native.terraform.files")
        if not native.exists():
            c.skip("No Terraform data found")

        policies = list(iter_module_resources(native, "aws_secretsmanager_secret_policy"))
        # An inline policy on the secret is put without BlockPublicPolicy, and
        # there is no argument to request it. An empty document ("{}") deletes
        # the policy rather than setting one.
        index = ModuleIndex(native)
        inline = []
        for module, _, name, cfg in iter_module_resources(native, "aws_secretsmanager_secret"):
            if cfg.get("policy") is None:
                continue
            doc = resolve(cfg.get("policy"), module, index)
            if doc.statements or not doc.complete:
                inline.append(address(module, "aws_secretsmanager_secret", name))
        if not policies and not inline:
            c.skip("No Secrets Manager resource policies found")

        for module, rtype, name, cfg in policies:
            if not truthy(cfg.get("block_public_policy", False)):
                c.fail(
                    "{} {}. Set block_public_policy = true (public policies are not blocked "
                    "by default).".format(address(module, rtype, name), not_true_reason(cfg, "block_public_policy"))
                )
        for secret in inline:
            c.fail(
                "{} sets its resource policy inline, which cannot block "
                "public policies. Move it to an aws_secretsmanager_secret_policy with "
                "block_public_policy = true.".format(secret)
            )
    return c


if __name__ == "__main__":
    main()
