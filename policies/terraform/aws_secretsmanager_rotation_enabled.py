"""Require every Secrets Manager secret to have automatic rotation configured."""

from lunar_policy import Check
from helpers import iter_module_resources, correlates, block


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
            # Provider v4 and earlier configured rotation on the secret itself.
            if block(scfg, "rotation_rules"):
                continue

            mine = [
                (rname, rcfg)
                for m, _, rname, rcfg in rotations
                if m == module and correlates(rcfg.get("secret_id"), "aws_secretsmanager_secret", sname, (scfg.get("name"),))
            ]
            # The provider requires rotation_rules unless rotation_enabled is
            # false, and rejects them when it is, so rules mean rotation is on.
            if any(block(rcfg, "rotation_rules") for _, rcfg in mine):
                continue

            if mine:
                rname, rcfg = mine[0]
                why = ("sets rotation_enabled = false" if rcfg.get("rotation_enabled") is False
                       or str(rcfg.get("rotation_enabled")).strip().lower() == "false"
                       else "has no rotation_rules")
                c.fail(
                    "aws_secretsmanager_secret.{} is not rotated: "
                    "aws_secretsmanager_secret_rotation.{} {}.".format(sname, rname, why)
                )
            else:
                c.fail(
                    "aws_secretsmanager_secret.{} has no aws_secretsmanager_secret_rotation. "
                    "Configure automatic rotation with rotation_rules.".format(sname)
                )
    return c


if __name__ == "__main__":
    main()
