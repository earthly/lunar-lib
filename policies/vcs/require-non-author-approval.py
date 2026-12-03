from lunar_policy import Check, variable_or_default

from settings_hint import BRANCH_PROTECTION, with_hint

POLICIES_NOTE = "Central GitLab approval policies aren't checked yet."


def is_true(name):
    return variable_or_default(name, "false").strip().lower() == "true"


def main(node=None):
    c = Check(
        "require-non-author-approval",
        "Merging into the default branch should need an approval from someone other than the author",
        node=node,
    )
    with c:
        if not is_true("require_non_author_approval"):
            # Opt-in: GitLab lets authors edit their own approval rules by default,
            # so a whole-policy import would otherwise start failing GitLab projects.
            c.skip('Not enabled. Set the `require_non_author_approval` input to "true" to check non-author approval.')

        if not c.get_node(".vcs.branch_protection").exists():
            c.fail("Could not verify: no branch protection data. Check that the github or gitlab collector's branch-protection runs.")
            return c

        branch = c.get_value_or_default(".vcs.branch_protection.branch", "the default branch")
        if not c.get_value(".vcs.branch_protection.enabled"):
            c.fail(with_hint(c, f"Branch protection is not enabled on {branch}, so changes can skip review", BRANCH_PROTECTION))
            return c

        if c.get_value_or_default(".vcs.branch_protection.source", "") != "gitlab":
            # GitHub never counts the author's own approval, so one required
            # approval is a non-author approval.
            if (c.get_value_or_default(".vcs.branch_protection.required_approvals", 0) or 0) < 1:
                c.fail(with_hint(c, f"Merging into {branch} doesn't require an approval", BRANCH_PROTECTION))
            return c

        settings = c.get_node(".vcs.branch_protection.approval_settings")
        if not settings.exists():
            c.fail("Could not verify: the gitlab collector recorded no approval settings. Update it, or check its branch-protection runs.")
            return c
        data = settings.get_value()
        status = data.get("status") if isinstance(data, dict) else None

        if status == "forbidden":
            raise ValueError(
                "GitLab denied Lunar's token the project's approval rules or settings (HTTP 403). "
                "Reading both needs a token whose user is a Maintainer of the project."
            )
        if status == "unsupported":
            c.fail("Required approvals unsupported: this GitLab (Free or CE) can't require approvals.")
            return c
        flags = ("allow_author_approval", "allow_committer_approval", "allow_rule_overrides")
        if status != "ok" or not all(isinstance(data.get(f), bool) for f in flags):
            c.fail("Could not verify: GitLab didn't return the project's approval settings. Check the gitlab collector's branch-protection runs.")
            return c

        problems = []
        if (data.get("enforced_rule_approvals") or 0) < 1:
            problems.append(f"No approval rule requires an approval for merges into {branch}. Add one, for example All eligible users with one approval.")
        if data["allow_author_approval"]:
            problems.append("Merge request authors can approve their own merge requests. Turn on Prevent approval by merge request creator.")
        if data["allow_rule_overrides"]:
            problems.append("Authors can edit or remove the approval rules of their own merge requests. Turn on Prevent editing approval rules in merge requests.")
        if is_true("committers_count_as_authors") and data["allow_committer_approval"]:
            problems.append("People who add commits to a merge request can approve it. Turn on Prevent approvals by users who add commits.")

        if problems:
            c.fail(f"Merging into {branch} doesn't need an approval from someone other than the author. {POLICIES_NOTE}")
            for problem in problems:
                c.fail(with_hint(c, problem, BRANCH_PROTECTION))
    return c


if __name__ == "__main__":
    main()
