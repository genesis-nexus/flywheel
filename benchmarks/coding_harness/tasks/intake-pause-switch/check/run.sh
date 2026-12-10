#!/bin/sh
# Runs from the reconstructed candidate checkout.
exec python3 "$(dirname "$0")/check.py"
