#!/bin/sh
# Install the locked dependencies of workspace packages: exactly the versions and
# files uv.lock names, nothing resolved on the day of the build.
#
# Usage: install-locked.sh PREFIX PACKAGE...      (run in the folder with uv.lock)
# Needs: uv, uv.lock, the root pyproject.toml and every member's pyproject.toml.
#
# The packages themselves are not installed; the Dockerfile adds them with
# `pip install --no-deps`. A dependency added to a pyproject.toml without `uv lock`
# stops the build here (--locked).
set -eu

prefix="$1"
shift
for package in "$@"; do
    set -- "$@" --package "$package"
    shift
done

requirements="$(mktemp)"
uv export --locked --quiet --no-dev --no-emit-workspace --format requirements-txt \
    "$@" --output-file "$requirements"

# --ignore-installed: a package that the build tools already brought in (packaging)
# must still be written into PREFIX, which is all the final image gets.
pip install --prefix="$prefix" --ignore-installed --no-deps --require-hashes \
    --extra-index-url https://download.pytorch.org/whl/cpu \
    --requirement "$requirements"
rm -f "$requirements"

# The lock must be complete: every requirement of every installed package is there.
site="$(python -c 'import sys, sysconfig; print(sysconfig.get_path("purelib", vars={"base": sys.argv[1]}))' "$prefix")"
PYTHONPATH="$site" python -m pip check
