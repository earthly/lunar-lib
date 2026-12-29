"""Extract Terraform-specific configuration from parsed HCL."""

import posixpath
import re


def get_providers(native_files_node):
    """Extract provider version constraints from required_providers blocks.

    Returns: list of {name, version_constraint, is_pinned}
    """
    providers = {}
    if not native_files_node.exists():
        return []

    for f in native_files_node:
        hcl = f.get_node(".hcl")
        if not hcl.exists():
            continue
        raw = hcl.get_value()
        for tf_block in raw.get("terraform", []):
            if not isinstance(tf_block, dict):
                continue
            for rp_block in tf_block.get("required_providers", []):
                if not isinstance(rp_block, dict):
                    continue
                for name, config in rp_block.items():
                    version = None
                    if isinstance(config, dict):
                        version = config.get("version")
                    elif isinstance(config, str):
                        version = config
                    providers[name] = version

    return [
        {"name": name, "version_constraint": vc, "is_pinned": vc is not None}
        for name, vc in providers.items()
    ]


def get_modules(native_files_node):
    """Extract module sources and version pinning.

    Returns: list of {name, source, version, is_pinned}
    """
    modules = []
    if not native_files_node.exists():
        return []

    for f in native_files_node:
        hcl = f.get_node(".hcl")
        if not hcl.exists():
            continue
        raw = hcl.get_value()
        for mod_name, mod_configs in raw.get("module", {}).items():
            if not isinstance(mod_configs, list):
                continue
            for cfg in mod_configs:
                if not isinstance(cfg, dict):
                    continue
                source = cfg.get("source", "")
                version = cfg.get("version")
                is_pinned = version is not None or "?ref=" in source
                modules.append({
                    "name": mod_name,
                    "source": source,
                    "version": version,
                    "is_pinned": is_pinned,
                })
    return modules


def get_backend(native_files_node):
    """Extract backend configuration.

    Returns: {type, configured} or None
    """
    if not native_files_node.exists():
        return None

    for f in native_files_node:
        hcl = f.get_node(".hcl")
        if not hcl.exists():
            continue
        raw = hcl.get_value()
        for tf_block in raw.get("terraform", []):
            if not isinstance(tf_block, dict):
                continue
            backends = tf_block.get("backend", [])
            if isinstance(backends, list):
                for backend in backends:
                    if isinstance(backend, dict):
                        for backend_type in backend:
                            return {"type": backend_type, "configured": True}
            elif isinstance(backends, dict):
                for backend_type in backends:
                    return {"type": backend_type, "configured": True}
    return None


# ---------------------------------------------------------------------------
# AWS resource traversal — shared by the SOC 2 AWS checks.
#
# hcl2json shape: raw["resource"][<type>][<name>] -> [ { ...attrs... } ]
# Nested blocks (ingress, access_logs, ...) are likewise [ {..} ] (or a bare
# {..}). References like `bucket = aws_s3_bucket.logs.id` render as the string
# "${aws_s3_bucket.logs.id}". These helpers normalize those quirks.
# ---------------------------------------------------------------------------


def as_blocks(value):
    """Normalize an hcl2json body/block to a list of dicts.

    A resource body is ``[ {..} ]``; a nested block may be ``[ {..} ]`` or a
    bare ``{..}``. Anything else yields an empty list.
    """
    if isinstance(value, list):
        return [v for v in value if isinstance(v, dict)]
    if isinstance(value, dict):
        return [value]
    return []


def hcl_files(native_files_node):
    """Yield ``(module, hcl)`` for every parsed file.

    ``module`` is the file's directory: Terraform evaluates every file in a
    directory as one module, so that is the scope a reference resolves in.
    """
    if not native_files_node.exists():
        return
    for f in native_files_node:
        hcl = f.get_node(".hcl")
        if not hcl.exists():
            continue
        raw = hcl.get_value()
        if not isinstance(raw, dict):
            continue
        path = f.get_value_or_default(".path", "")
        yield posixpath.dirname(path if isinstance(path, str) else ""), raw


def iter_module_resources(native_files_node, *rtypes):
    """Yield ``(module, rtype, name, config)`` for every resource of the given types.

    Correlate resources within one ``module`` only. Root modules for different
    environments routinely reuse names (``aws_s3_bucket.this``), and matching
    across them lets one environment's configuration vouch for another's.
    """
    want = set(rtypes)
    for module, raw in hcl_files(native_files_node):
        resources = raw.get("resource", {})
        if not isinstance(resources, dict):
            continue
        for rtype, named in resources.items():
            if want and rtype not in want:
                continue
            if not isinstance(named, dict):
                continue
            for name, configs in named.items():
                for cfg in as_blocks(configs):
                    yield module, rtype, name, cfg


def address(module, rtype, name, suffix=""):
    """``rtype.name`` for a message, naming the directory outside the root so
    two environments' ``aws_s3_bucket.state`` can be told apart."""
    label = "{}.{}{}".format(rtype, name, suffix)
    return "{} ({})".format(label, module) if module else label


def iter_resources(native_files_node, *rtypes):
    """Yield ``(rtype, name, config)`` for every resource of the given types.

    With no ``rtypes`` it yields every resource. Each ``config`` is a dict of
    one resource instance's attributes/blocks.
    """
    for _, rtype, name, cfg in iter_module_resources(native_files_node, *rtypes):
        yield rtype, name, cfg


def has_resource(native_files_node, *rtypes):
    """True if at least one resource of the given types is present."""
    for _ in iter_resources(native_files_node, *rtypes):
        return True
    return False


def iter_module_calls(native_files_node, *source_substrings):
    """Yield ``(name, config)`` for ``module`` blocks whose ``source`` matches.

    With no substrings, yields every module call. Used so checks can evaluate
    module-provisioned infrastructure (e.g. ``terraform-aws-modules/eks``) by
    reading the module's input arguments, rather than skipping because the
    underlying ``aws_*`` resource lives inside the module and isn't in the HCL.
    """
    if not native_files_node.exists():
        return
    for f in native_files_node:
        hcl = f.get_node(".hcl")
        if not hcl.exists():
            continue
        raw = hcl.get_value()
        if not isinstance(raw, dict):
            continue
        modules = raw.get("module")
        if not isinstance(modules, dict):
            continue
        for mname, configs in modules.items():
            for cfg in as_blocks(configs):
                src = str(cfg.get("source", ""))
                if not source_substrings or any(s in src for s in source_substrings):
                    yield mname, cfg


def block(cfg, key):
    """Return nested block(s) under ``key`` as a list of dicts."""
    return as_blocks(cfg.get(key))


def references(value, rtype, name=None):
    """True if an hcl2json value references ``rtype`` (optionally ``.name``).

    Handles interpolation strings (``"${aws_s3_bucket.logs.id}"``) and lists of
    them. With ``name`` omitted, matches any reference to the type.

    Matches on whole address segments so ``aws_lb.web`` does NOT match
    ``${aws_lb.web2.arn}`` — a resource reference always carries a trailing
    attribute/index, or is the bare address itself.
    """
    if isinstance(value, list):
        return any(references(v, rtype, name) for v in value)
    if not isinstance(value, str):
        return False
    if name is None:
        return "{}.".format(rtype) in value or "{}[".format(rtype) in value
    target = "{}.{}".format(rtype, name)
    return (
        (target + ".") in value      # ${aws_lb.web.arn}
        or (target + "[") in value   # ${aws_lb.web[0].arn}
        or value.strip("${} \t") == target  # bare ${aws_lb.web}
    )


def as_int(value):
    """Coerce an hcl2json numeric (int or stringified) to int, or None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return None
    return None


def truthy(value):
    """Interpret an hcl2json scalar as a boolean (handles "true"/"false")."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() == "true"
    return bool(value)


def is_interpolated(value):
    """True if an hcl2json string holds an expression Terraform would evaluate.

    hcl2json keeps the escapes ``$${`` and ``%%{`` verbatim, so they are
    literal text (an IAM policy variable such as ``$${aws:username}``), not
    interpolation.
    """
    if not isinstance(value, str):
        return False
    text = value.replace("$${", "").replace("%%{", "")
    return "${" in text or "%{" in text


def correlates(value, rtype, name, literal_names=()):
    """True if an argument such as ``bucket`` points at ``rtype.name``.

    A reference (``aws_s3_bucket.logs.id``) matches, and so does a string equal
    to one of the resource's own names (``bucket = "acme-logs"`` on both). A
    name built from ``each.``, ``count.`` or ``self.`` means something different
    in every resource that writes it, so equal text proves nothing.
    """
    if references(value, rtype, name):
        return True
    return (
        isinstance(value, str) and value != "" and value in literal_names
        and re.search(r"(?<![\w.])(each|count|self)\.", value) is None
    )


def points_at(cfg, attr, rtype, name, literal_names=()):
    """True if ``cfg[attr]`` points at ``rtype.name``, as ``correlates`` does,
    or through one instance per bucket: ``for_each = aws_s3_bucket.logs`` (or a
    ``for`` expression over it) with ``bucket = each.value.id``.
    """
    value = cfg.get(attr)
    if correlates(value, rtype, name, literal_names):
        return True
    for_each = cfg.get("for_each")
    return (
        isinstance(value, str) and "each." in value and isinstance(for_each, str)
        and re.search(r"(?<![\w.-]){}\.{}(?![\w-])".format(re.escape(rtype), re.escape(name)), for_each)
        is not None
    )


def dynamic_blocks(cfg, key):
    """``dynamic "<key>"`` blocks: their content is generated at plan time."""
    dynamic = cfg.get("dynamic")
    return as_blocks(dynamic.get(key)) if isinstance(dynamic, dict) else []


def not_true_reason(cfg, attr):
    """Why ``cfg[attr]`` is not a literal ``true``, for a failure message."""
    if attr not in cfg:
        return "does not set {}".format(attr)
    value = cfg[attr]
    if is_interpolated(value):
        return "sets {} to an expression that is not a literal value".format(attr)
    if isinstance(value, bool):
        value = "true" if value else "false"
    return "sets {} = {}".format(attr, value)


def parse_list_input(raw):
    """Split a list input on newlines and commas; ``#`` comments out the rest
    of its line, so a rationale can sit next to its entry. Comments are
    stripped per line first so a comma inside one is not read as a separator.
    """
    items = []
    for line in str(raw or "").splitlines():
        for part in line.split("#", 1)[0].split(","):
            part = part.strip()
            if part:
                items.append(part)
    return items


_WORLD_V4 = "0.0.0.0/0"
_WORLD_V6 = "::/0"


def _open_to_world(rule):
    """True if a rule's CIDR fields include 0.0.0.0/0 or ::/0."""
    for key in ("cidr_blocks", "ipv6_cidr_blocks"):
        vals = rule.get(key)
        if isinstance(vals, list) and (_WORLD_V4 in vals or _WORLD_V6 in vals):
            return True
    # aws_vpc_security_group_ingress_rule uses scalar cidr_ipv4 / cidr_ipv6
    return rule.get("cidr_ipv4") == _WORLD_V4 or rule.get("cidr_ipv6") == _WORLD_V6


def _covers_port(rule, port):
    """True if a rule's protocol/port range covers ``port``."""
    proto = str(rule.get("protocol", rule.get("ip_protocol", ""))).lower()
    if proto in ("-1", "all"):
        return True
    frm = as_int(rule.get("from_port"))
    to = as_int(rule.get("to_port"))
    if frm is None or to is None:
        return False
    return frm <= port <= to


def public_ingress_offenders(native_files_node, port):
    """Return labels of ingress rules that expose ``port`` to the whole internet.

    Inspects inline ``aws_security_group`` ingress blocks, standalone
    ``aws_security_group_rule`` (type=ingress), and
    ``aws_vpc_security_group_ingress_rule`` resources.
    """
    offenders = []

    for _, name, cfg in iter_resources(native_files_node, "aws_security_group"):
        for ing in block(cfg, "ingress"):
            if _open_to_world(ing) and _covers_port(ing, port):
                offenders.append("aws_security_group.{}".format(name))
                break

    for _, name, cfg in iter_resources(native_files_node, "aws_security_group_rule"):
        if str(cfg.get("type", "")).lower() != "ingress":
            continue
        if _open_to_world(cfg) and _covers_port(cfg, port):
            offenders.append("aws_security_group_rule.{}".format(name))

    for _, name, cfg in iter_resources(native_files_node, "aws_vpc_security_group_ingress_rule"):
        if _open_to_world(cfg) and _covers_port(cfg, port):
            offenders.append("aws_vpc_security_group_ingress_rule.{}".format(name))

    return offenders


def public_ingress_offenders_for_ports(native_files_node, ports):
    """Map each of ``ports`` to the SG labels that expose it to the whole internet.

    Single traversal over all three security-group shapes (inline
    ``aws_security_group`` ingress blocks, standalone ``aws_security_group_rule``
    ingress, and ``aws_vpc_security_group_ingress_rule``). Returns
    ``{port: [labels]}`` containing only ports with at least one offender.
    A protocol "-1"/"all" world-open rule matches every port (it genuinely
    exposes all of them).
    """
    result = {p: [] for p in ports}

    def scan(label, rule):
        if not _open_to_world(rule):
            return
        for p in ports:
            if _covers_port(rule, p) and label not in result[p]:
                result[p].append(label)

    for _, name, cfg in iter_resources(native_files_node, "aws_security_group"):
        for ing in block(cfg, "ingress"):
            scan("aws_security_group.{}".format(name), ing)

    for _, name, cfg in iter_resources(native_files_node, "aws_security_group_rule"):
        if str(cfg.get("type", "")).lower() == "ingress":
            scan("aws_security_group_rule.{}".format(name), cfg)

    for _, name, cfg in iter_resources(native_files_node, "aws_vpc_security_group_ingress_rule"):
        scan("aws_vpc_security_group_ingress_rule.{}".format(name), cfg)

    return {p: labels for p, labels in result.items() if labels}


def has_any_security_group(native_files_node):
    """True if the config declares any security group or ingress-rule resource."""
    return has_resource(
        native_files_node,
        "aws_security_group",
        "aws_security_group_rule",
        "aws_vpc_security_group_ingress_rule",
    )
