#!/bin/sh
# 金博士接活 — start the agent (zero dependencies, Python 3 stdlib only)
cd "$(dirname "$0")"
exec python3 server.py
