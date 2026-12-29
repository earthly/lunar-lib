"""Require DynamoDB tables and their replicas to enable deletion protection.

This is the AWS-side setting. It is not Terraform's lifecycle prevent_destroy
(checked by the iac policy's datastore-destroy-protection), which only guards
against `terraform destroy` and does nothing about a delete from anywhere else.
"""

from lunar_policy import Check
from helpers import iter_module_resources, block, dynamic_blocks, truthy, not_true_reason, address

_ATTR = "deletion_protection_enabled"


def main(node=None):
    c = Check("aws-dynamodb-deletion-protection", "DynamoDB tables have deletion protection", node=node)
    with c:
        native = c.get_node(".iac.native.terraform.files")
        if not native.exists():
            c.skip("No Terraform data found")

        tables = list(iter_module_resources(native, "aws_dynamodb_table", "aws_dynamodb_table_replica"))
        if not tables:
            c.skip("No DynamoDB tables found")

        offenders = []
        for module, rtype, name, cfg in tables:
            if not truthy(cfg.get(_ATTR, False)):
                offenders.append("{} {}".format(address(module, rtype, name), not_true_reason(cfg, _ATTR)))
            # Each replica of a global table has its own setting (default false).
            for replica in block(cfg, "replica"):
                if not truthy(replica.get(_ATTR, False)):
                    offenders.append("{} {}".format(
                        address(module, rtype, name, " replica in {}".format(replica.get("region_name", "?"))),
                        not_true_reason(replica, _ATTR)))
            # Replicas a dynamic block generates all take its content's setting.
            for d in dynamic_blocks(cfg, "replica"):
                for content in block(d, "content"):
                    if not truthy(content.get(_ATTR, False)):
                        offenders.append("{} {}".format(
                            address(module, rtype, name, " replicas from a dynamic block"),
                            not_true_reason(content, _ATTR)))

        for offender in offenders:
            c.fail("{}. Set {} = true.".format(offender, _ATTR))
    return c


if __name__ == "__main__":
    main()
