#!/usr/bin/env python3
"""Fail unless every Python REST handler in the SHIPPED tarball declares python.required = 3.13.

Reads dist/<app>-<version>.tar.gz, the file the release publishes, so whatever ucc-gen,
patch-build.js or package.js did to restmap.conf is what gets checked. A handler without
python.required = 3.13 runs on whatever Python splunkd picks: AppInspect 4.4 already fails
3.9 alone, and every supported Splunk (10.4+) has 3.13.

Checked: every restmap.conf stanza that runs Python (admin handlertype = python, and every
[script:...] stanza whose script is a .py file or that names a handler class), plus any
inputs.conf scheme stanza, commands.conf or alert_actions.conf stanza that runs Python. Each
must carry python.required = 3.13 exactly (not a list such as "3.9,3.13") and
python.version = python3.

So the check cannot pass by reading nothing, every [script:...] stanza declared in the
source ucc-app/default/restmap.conf must be found in the tarball as a Python handler.

Usage: python3 scripts/verify_python_required.py dist/<app>-<version>.tar.gz [source restmap.conf]
"""
import configparser
import os
import sys
import tarfile

APP = "data_dictionary_for_splunk"
WANT = "3.13"
CONFS = ("restmap.conf", "inputs.conf", "commands.conf", "alert_actions.conf")
SOURCE_RESTMAP = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                              "ucc-app", "default", "restmap.conf")


def parse(raw):
    c = configparser.ConfigParser(interpolation=None, strict=False)
    c.optionxform = str
    c.read_string(raw)
    return c


def runs_python(conf, c, s):
    if conf == "restmap.conf":
        if c.get(s, "handlertype", fallback="") == "python":
            return True
        if not s.startswith("script:"):
            return False
        script = c.get(s, "script", fallback="")
        return script.lower().endswith(".py") or not script or bool(c.get(s, "handler", fallback=""))
    if conf == "inputs.conf":
        return "://" not in s
    if conf == "commands.conf":
        return c.get(s, "filename", fallback="").lower().endswith(".py") or bool(c.get(s, "python.version", fallback=""))
    if conf == "alert_actions.conf":
        return c.get(s, "is_custom", fallback="0").strip() in ("1", "true") and \
            c.get(s, "alert.execute.cmd", fallback="").lower() in ("", "python")
    return False


def main(tarball, source_restmap=SOURCE_RESTMAP):
    with open(source_restmap) as fh:
        expected = {s for s in parse(fh.read()).sections() if s.startswith("script:")}
    if not expected:
        sys.exit(f"{source_restmap} declares no [script:...] handlers: nothing to hold the tarball to")
    bad, seen = [], set()
    with tarfile.open(tarball) as tar:
        for conf in CONFS:
            try:
                raw = tar.extractfile(f"{APP}/default/{conf}").read().decode()
            except KeyError:
                continue
            c = parse(raw)
            for s in c.sections():
                if not runs_python(conf, c, s):
                    continue
                if conf == "restmap.conf":
                    seen.add(s)
                req = c.get(s, "python.required", fallback=None)
                ver = c.get(s, "python.version", fallback=None)
                if req != WANT or ver != "python3":
                    bad.append(f"{conf} [{s}]: python.required = {req!r}, python.version = {ver!r} "
                               f"(want {WANT!r} and 'python3')")
    for s in sorted(expected - seen):
        bad.append(f"restmap.conf [{s}] is in the source but not in the tarball as a Python handler")
    print(f"{tarball}: {len(seen)} Python REST handler(s) checked against {len(expected)} in the source")
    for e in bad:
        print("::error::" + e)
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3):
        sys.exit(__doc__)
    main(*sys.argv[1:])
