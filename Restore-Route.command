#!/usr/bin/env bash
set -eu
cd "$(dirname "$0")"
exec "${QORKMODEM_PYTHON:-python3}" -B restore_route.py
