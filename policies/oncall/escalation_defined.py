from lunar_policy import Check

from lookup import explain_missing


def main(node=None):
    c = Check("escalation-defined", "Service has an escalation policy", node=node)
    with c:
        escalation_node = c.get_node(".oncall.escalation.exists")
        if not escalation_node.exists() and explain_missing(c, "Whether it has an escalation policy"):
            return c
        c.assert_true(
            escalation_node.exists() and bool(escalation_node.get_value()),
            "Service has no escalation policy configured. Define an "
            "escalation policy in your on-call tool so incidents can be "
            "escalated when the primary responder does not acknowledge.",
        )
    return c


if __name__ == "__main__":
    main()
