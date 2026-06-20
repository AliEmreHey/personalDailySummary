#!/usr/bin/env bash
# execute.sh - full tweetscan pipeline: fetch -> score -> digest.
# Linux/Pi counterpart of execute.ps1. Used as the container entrypoint and by
# cron. Scoring backend comes from SCORE_PROVIDER in the environment / .env.
set -euo pipefail

echo "== tweetscan: fetch -> score -> digest =="

echo "[1/3] fetch"
tweetscan tweets

echo "[2/3] score"
tweetscan score

echo "[3/3] digest"
tweetscan digest

echo "Done."
