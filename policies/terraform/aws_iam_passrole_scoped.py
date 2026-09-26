"""Require iam:PassRole grants to name the roles, not every role."""

import re

from lunar_policy import Check
from helpers import is_interpolated
from policy_documents import ModuleIndex, identity_policies, resolve, allows_action

_IAM_ARN = re.compile(r"\Aarn:[^:]*:iam::[^:]*:(.*)\Z")


def is_unscoped_role(resource):
    """``*``, or an IAM ARN whose resource part matches every role
    (``role/*``). A name or path prefix (``role/app-*``) is scoped."""
    if not isinstance(resource, str):
        return False
    resource = resource.strip()
    if resource == "*":
        return True
    m = _IAM_ARN.match(resource)
    if not m or is_interpolated(m.group(1)):
        return False
    return "*" in m.group(1) and re.fullmatch(r"(role)?[/*?]*", m.group(1)) is not None


def main(node=None):
    c = Check("aws-iam-passrole-scoped", "iam:PassRole is scoped to specific roles", node=node)
    with c:
        native = c.get_node(".iac.native.terraform.files")
        if not native.exists():
            c.skip("No Terraform data found")

        policies = list(identity_policies(native))
        if not policies:
            c.skip("No IAM permission policies found")

        index = ModuleIndex(native)
        for label, module, value in policies:
            broad, not_resource = [], False
            for st in resolve(value, module, index).statements:
                if not allows_action(st, "iam:PassRole"):
                    continue
                if st.not_resource is not None:
                    not_resource = True
                for r in st.resource or []:
                    if is_unscoped_role(r) and r.strip() not in broad:
                        broad.append(r.strip())

            # iam:PassedToService narrows which service receives the role, not
            # which roles can be passed, so a condition does not scope this.
            if broad:
                c.fail("{} allows iam:PassRole on {}. Scope it to the role ARNs, or a role "
                       "name or path prefix, that it needs to pass.".format(
                           label, ", ".join("\"{}\"".format(r) for r in broad)))
            if not_resource:
                c.fail("{} allows iam:PassRole with NotResource, which covers every role not "
                       "listed. Name the roles it may pass in Resource.".format(label))
    return c


if __name__ == "__main__":
    main()
