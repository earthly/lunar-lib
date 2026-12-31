"""Forbid IAM permission policies from granting wildcard actions."""

from lunar_policy import Check
from helpers import is_interpolated
from policy_documents import ModuleIndex, identity_policies, resolve


def is_wildcard_action(action):
    """``*`` or ``<service>:*``. Action names are case-insensitive."""
    if not isinstance(action, str) or is_interpolated(action):
        return False
    action = action.strip()
    service, sep, rest = action.partition(":")
    return action == "*" or (sep == ":" and service != "" and rest == "*")


def main(node=None):
    c = Check("aws-iam-no-wildcard-actions", "IAM policies grant no wildcard actions", node=node)
    with c:
        native = c.get_node(".iac.native.terraform.files")
        if not native.exists():
            c.skip("No Terraform data found")

        policies = list(identity_policies(native))
        if not policies:
            c.skip("No IAM permission policies found")

        # A policy we cannot read (file(), a variable) is not evidence of a
        # wildcard, so only what resolves is judged.
        index = ModuleIndex(native)
        for label, module, value in policies:
            wildcards, not_action = [], False
            for st in resolve(value, module, index).statements:
                if not st.effect_is("Allow"):
                    continue
                for action in st.action or []:
                    if is_wildcard_action(action) and action.strip() not in wildcards:
                        wildcards.append(action.strip())
                not_action = not_action or st.not_action is not None

            if wildcards:
                c.fail("{} allows {}. Grant the specific actions it needs.".format(
                    label, ", ".join("\"{}\"".format(a) for a in wildcards)))
            if not_action:
                c.fail("{} uses Allow with NotAction, which grants every action not listed. "
                       "List the allowed actions instead.".format(label))
    return c


if __name__ == "__main__":
    main()
