"""Require every Secrets Manager secret to have automatic rotation configured."""

from lunar_policy import Check
from helpers import iter_module_resources, points_at, block, dynamic_blocks, address


def main(node=None):
    c = Check(
        "aws-secretsmanager-rotation-enabled",
        "Secrets Manager secrets have rotation configured",
        node=node,
    )
    with c:
        native = c.get_node(".iac.native.terraform.files")
        if not native.exists():
            c.skip("No Terraform data found")

        secrets = list(iter_module_resources(native, "aws_secretsmanager_secret"))
        if not secrets:
            c.skip("No Secrets Manager secrets found")

        rotations = list(iter_module_resources(native, "aws_secretsmanager_secret_rotation"))
        for module, _, sname, scfg in secrets:
            secret = address(module, "aws_secretsmanager_secret", sname)
            # Provider v4 and earlier configured rotation on the secret itself,
            # and only turned it on when rotation_lambda_arn was set.
            legacy = block(scfg, "rotation_rules")
            if legacy and scfg.get("rotation_lambda_arn") not in (None, ""):
                continue

            mine = [
                (rname, rcfg)
                for m, _, rname, rcfg in rotations
                if m == module and points_at(rcfg, "secret_id", "aws_secretsmanager_secret", sname, (scfg.get("name"),))
            ]
            # The provider requires rotation_rules unless rotation_enabled is
            # false, and rejects them when it is, so rules mean rotation is on.
            if any(block(rcfg, "rotation_rules") for _, rcfg in mine):
                continue

            if mine:
                rname, rcfg = mine[0]
                if str(rcfg.get("rotation_enabled")).strip().lower() == "false":
                    why = "sets rotation_enabled = false"
                elif dynamic_blocks(rcfg, "rotation_rules"):
                    why = "builds rotation_rules in a dynamic block, which can't be read without running Terraform"
                else:
                    why = "has no rotation_rules"
                c.fail(
                    "{} is not rotated: aws_secretsmanager_secret_rotation.{} {}.".format(
                        secret, rname, why)
                )
            elif legacy:
                c.fail(
                    "{} sets rotation_rules without rotation_lambda_arn, which provider v4 and "
                    "earlier ignore. Use an aws_secretsmanager_secret_rotation.".format(secret)
                )
            else:
                c.fail(
                    "{} has no aws_secretsmanager_secret_rotation. Configure automatic "
                    "rotation with rotation_rules.".format(secret)
                )
    return c


if __name__ == "__main__":
    main()
