"""Require every declared resource to be of an allowed type."""

from fnmatch import fnmatchcase

from lunar_policy import Check, variable_or_default
from helpers import iter_module_resources, parse_list_input, address


def main(node=None):
    c = Check("allowed-resource-types", "Only allowed resource types are declared", node=node)
    with c:
        native = c.get_node(".iac.native.terraform.files")
        if not native.exists():
            c.skip("No Terraform data found")

        allowed = parse_list_input(variable_or_default("allowed_resource_types", ""))
        # The allowed set is each organisation's own scope decision.
        if not allowed:
            c.skip("No resource types configured in allowed_resource_types")

        resources = list(iter_module_resources(native))
        if not resources:
            c.skip("No Terraform resources found")

        outside = {}
        for module, rtype, name, _ in resources:
            if not any(fnmatchcase(rtype, pattern) for pattern in allowed):
                addresses = outside.setdefault(rtype, [])
                if address(module, rtype, name) not in addresses:
                    addresses.append(address(module, rtype, name))

        for rtype in sorted(outside):
            c.fail("{} is not in allowed_resource_types ({}).".format(rtype, ", ".join(sorted(outside[rtype]))))
    return c


if __name__ == "__main__":
    main()
