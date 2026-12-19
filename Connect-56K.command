#!/usr/bin/env bash
set -eu
cd "$(dirname "$0")"
exec ./QORKMODEM.command localweb --protocol v91
