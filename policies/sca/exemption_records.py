"""Exemption records read at run time from `.compliance.vulnerability_exemptions`.

The `vulnerability-exemptions` collector copies them from a register kept in
one compliance repository. A record covers a finding while all of these hold:
the record names the component being checked, today (UTC) is not past `until`,
and the record's `cve` is the finding's id (ignoring case), or every one of the
finding's aliases has a record. A record is an approved risk acceptance, so it
covers a finding whether or not a fix exists; the register's `until` bounds it.
"""

import datetime
import os

RECORDS_PATH = ".compliance.vulnerability_exemptions.records"


class ExemptionRecord:
    """One register entry that applies to this component today."""

    def __init__(self, cve, until):
        self.cve = cve
        self.until = until

    def _key(self):
        return (self.cve.upper(), self.until)

    def __eq__(self, other):
        return isinstance(other, ExemptionRecord) and self._key() == other._key()

    def __hash__(self):
        return hash(self._key())

    def __str__(self):
        return f"{self.cve} (until {self.until.isoformat()})"


def load_records(check, component=None, today=None):
    """Return the records that cover this component today, each once.

    Malformed, expired and other components' records are dropped. Without a
    component id nothing applies, so a missing id can't widen what's exempt.
    """
    if component is None:
        component = os.environ.get("LUNAR_COMPONENT_ID", "")
    if today is None:
        today = datetime.datetime.now(datetime.timezone.utc).date()
    node = check.get_node(RECORDS_PATH)
    if not component or not node.exists():
        return []
    raw = node.get_value()
    records = []
    for entry in raw if isinstance(raw, list) else []:
        if not isinstance(entry, dict) or entry.get("component") != component:
            continue
        cve = entry.get("cve")
        until = entry.get("until")
        if not isinstance(cve, str) or not cve.strip() or not isinstance(until, str):
            continue
        try:
            until = datetime.date.fromisoformat(until.strip())
        except ValueError:
            continue
        record = ExemptionRecord(cve.strip(), until)
        if today <= until and record not in records:
            records.append(record)
    return records


def find_record(records, vuln_id, aliases=()):
    """Return the record covering a finding, or None.

    A record for the finding's own id covers it. Its aliases cover it only all
    together: a distro advisory (ALAS, ELSA, ...) can bundle several CVEs, so
    one accepted CVE must not carry the others with it.
    """
    by_id = {}
    for record in records:
        by_id.setdefault(record.cve.upper(), record)
    if vuln_id and vuln_id.upper() in by_id:
        return by_id[vuln_id.upper()]
    alias_ids = [a.strip().upper() for a in aliases or () if isinstance(a, str) and a.strip()]
    if alias_ids and all(a in by_id for a in alias_ids):
        return by_id[alias_ids[0]]
    return None
