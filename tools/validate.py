#!/usr/bin/env python3
"""Checks jdbc-drivers.yaml before it is merged or published.

Usage: validate.py LIST [--previous FILE] [--repository URL] [--cache DIR]

  LIST          the driver list to check (jdbc-drivers.yaml)
  --previous    the last list (the base branch's, or the published one). When given, the
                serial must be higher if anything changed, and no driver may disappear.
  --repository  Maven repository to download from (default Maven Central)
  --cache       where downloaded JARs are kept between checks

For every driver it checks, and prints one line per check:
  - the file matches the JSON schema, and ids are unique
  - each JAR downloads, matches the SHA-1 the repository publishes, and matches the SHA-256 in the list
  - driverClass is the last class in the JAR's META-INF/services/java.sql.Driver (the one FID lists)
  - the driver class, loaded with its dependencies, accepts urlPattern with the placeholders filled in
Exits 1 if any check fails.
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
import zipfile

import jsonschema
import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
SCHEMA = os.path.join(HERE, "..", "schema", "jdbc-drivers.schema.json")
CENTRAL = "https://repo1.maven.org/maven2"
# Values used to fill urlPattern placeholders, so the driver can be asked whether it accepts the URL.
SAMPLES = {"hostname": "db.example.com", "port": "5000", "dbname": "sample", "account": "acct",
           "warehouse": "wh", "httppath": "/sql/1.0/warehouses/sample"}

failures = []


def check(ok, label):
    print(("  ok    " if ok else "  FAIL  ") + label)
    if not ok:
        failures.append(label)
    return ok


def load(path):
    with open(path, "rb") as f:
        raw = f.read()
    return raw, yaml.safe_load(raw)


def repo_path(m):
    return "%s/%s/%s/%s-%s.jar" % (m["groupId"].replace(".", "/"), m["artifactId"], m["version"],
                                   m["artifactId"], m["version"])


def fetch(url, dest):
    req = urllib.request.Request(url, headers={"User-Agent": "jdbc-drivers-validate"})
    with urllib.request.urlopen(req, timeout=300) as r, open(dest + ".part", "wb") as out:
        while chunk := r.read(1 << 20):
            out.write(chunk)
    os.replace(dest + ".part", dest)


def digest(path, algo):
    h = hashlib.new(algo)
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def download(m, repository, cache):
    """Downloads one file and checks both checksums. Returns its path, or None."""
    coords = "%s:%s:%s" % (m["groupId"], m["artifactId"], m["version"])
    path = os.path.join(cache, repo_path(m).replace("/", "_"))
    url = repository + "/" + repo_path(m)
    try:
        if not os.path.exists(path):
            fetch(url, path)
        sha1_path = path + ".sha1"
        if not os.path.exists(sha1_path):
            fetch(url + ".sha1", sha1_path)
    except Exception as e:  # noqa: BLE001 - any download failure is a failed check
        check(False, "%s downloads from %s (%s)" % (coords, url, e))
        return None
    with open(sha1_path) as f:
        published_sha1 = f.read().split()[0].strip().lower()
    ok1 = check(digest(path, "sha1") == published_sha1, "%s matches the repository's SHA-1" % coords)
    ok2 = check(digest(path, "sha256") == m["sha256"], "%s matches the SHA-256 in the list" % coords)
    return path if ok1 and ok2 else None


def service_classes(jar):
    with zipfile.ZipFile(jar) as z:
        try:
            text = z.read("META-INF/services/java.sql.Driver").decode("utf-8")
        except KeyError:
            return []
    return [l.split("#")[0].strip() for l in text.splitlines() if l.split("#")[0].strip()]


def fill(pattern):
    url = pattern.replace("[:port]", ":" + SAMPLES["port"])
    return re.sub(r"\[([a-z]+)\]", lambda g: SAMPLES.get(g.group(1), "sample"), url)


def compile_accepts(work):
    subprocess.run(["javac", "-d", work, os.path.join(HERE, "Accepts.java")], check=True)


def accepts(driver_class, classpath, url, work):
    r = subprocess.run(["java", "-cp", os.pathsep.join([work] + classpath), "Accepts", driver_class, url],
                       capture_output=True, text=True, timeout=120)
    line = next((l for l in r.stdout.splitlines() if l.startswith("accepts ")), "")
    return line.endswith(" true"), (r.stderr.strip().splitlines() or [""])[-1]


def compare(previous, data, raw, previous_raw):
    print("Against the previous list (serial %s):" % previous.get("serial"))
    if raw == previous_raw:
        check(True, "no change")
        return
    check(data["serial"] > previous["serial"],
          "serial went up (%s -> %s)" % (previous["serial"], data["serial"]))
    now = {d["id"] for d in data["drivers"]}
    for d in previous["drivers"]:
        check(d["id"] in now, "%s is still listed (withdraw a driver with status: withdrawn, never delete it)"
              % d["id"])


def main():
    p = argparse.ArgumentParser()
    p.add_argument("list")
    p.add_argument("--previous")
    p.add_argument("--repository", default=CENTRAL)
    p.add_argument("--cache", default=os.path.join(tempfile.gettempdir(), "jdbc-drivers-cache"))
    a = p.parse_args()
    os.makedirs(a.cache, exist_ok=True)

    raw, data = load(a.list)
    with open(SCHEMA) as f:
        errors = sorted(jsonschema.Draft202012Validator(json.load(f)).iter_errors(data), key=str)
    print("The file:")
    check(not errors, "matches schema/jdbc-drivers.schema.json")
    for e in errors:
        print("        at %s: %s" % ("/".join(map(str, e.path)) or "(top)", e.message))
    if errors:
        sys.exit(1)
    ids = [d["id"] for d in data["drivers"]]
    check(len(ids) == len(set(ids)), "driver ids are unique")

    if a.previous:
        previous_raw, previous = load(a.previous)
        compare(previous, data, raw, previous_raw)

    work = tempfile.mkdtemp()
    compile_accepts(work)
    for d in data["drivers"]:
        print("%s (%s %s):" % (d["id"], d["name"], d["driver"]["version"]))
        jars = [download(m, a.repository.rstrip("/"), a.cache) for m in [d["driver"]] + d["dependencies"]]
        if not jars[0]:
            continue
        classes = service_classes(jars[0])
        check(bool(classes) and classes[-1] == d["driverClass"],
              "driverClass %s is the last class in META-INF/services/java.sql.Driver %s"
              % (d["driverClass"], classes))
        if all(jars):
            url = fill(d["urlPattern"])
            ok, err = accepts(d["driverClass"], jars, url, work)
            check(ok, "accepts %s%s" % (url, "" if ok or not err else " (" + err + ")"))

    print()
    if failures:
        print("%d check(s) failed." % len(failures))
        sys.exit(1)
    print("All checks passed.")


if __name__ == "__main__":
    main()
