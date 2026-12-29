#!/bin/bash
# Runs Semgrep CE on the checked-out commit; all logic lives in auto.py.
exec python3 "$(dirname "$0")/auto.py"
