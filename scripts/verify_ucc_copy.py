#!/usr/bin/env python3
"""Gate: the package ships ucc-gen's output exactly as ucc-gen built it.

webpack copies build/<app>/ (ucc-gen + patch-build.js) into stage/ next to the
React pages it compiles. Its minimizer must leave those copies alone: the
appserver templates are Mako, not HTML, and ucc-gen's JavaScript is already
built. webpack 5.113 widened its default minimizer to .html assets and failed
on the templates' inline scripts; up to 5.107 it re-minified ucc-gen's
JavaScript with terser. Either way the shipped file is no longer the one
ucc-gen produced, so this compares every copied file with its source, byte for
byte, in the packaged tarball.

Usage: python3 scripts/verify_ucc_copy.py build/<app> dist/<app>-<version>.tar.gz
"""
import os
import sys
import tarfile

# Produced by webpack itself, not copied (webpack.config.js ignores it in the copy).
WEBPACK_OUTPUT = "appserver/static/pages/"
# Packaging drops these (scripts/package.js rsync excludes).
PACKAGE_EXCLUDES = ("__pycache__/",)


def source_files(build_dir):
    for root, _dirs, files in os.walk(build_dir):
        for name in files:
            full = os.path.join(root, name)
            rel = os.path.relpath(full, build_dir).replace(os.sep, "/")
            if rel.startswith(WEBPACK_OUTPUT) or name.startswith(".") or name.endswith(".pyc"):
                continue
            if any(part in rel for part in PACKAGE_EXCLUDES):
                continue
            yield rel, full


def main(build_dir, tarball):
    app = os.path.basename(os.path.normpath(build_dir))
    problems = []
    checked = 0
    with tarfile.open(tarball) as tar:
        for rel, full in sorted(source_files(build_dir)):
            try:
                member = tar.extractfile(f"{app}/{rel}")
            except KeyError:
                member = None
            if member is None:
                problems.append(f"missing from the package: {rel}")
                continue
            with open(full, "rb") as fh:
                if member.read() != fh.read():
                    problems.append(f"changed by the build: {rel}")
            checked += 1
    if checked == 0:
        sys.exit(f"no ucc-gen files found under {build_dir}; nothing was checked")
    if problems:
        print("\n".join(problems))
        sys.exit(f"{len(problems)} ucc-gen file(s) do not ship as ucc-gen built them")
    print(f"OK: {checked} ucc-gen files ship byte-identical")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2])
