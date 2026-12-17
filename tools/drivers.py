#!/usr/bin/env python3
"""Checks and changes manifest.yaml, the JDBC driver manifest. Run it as ./drivers COMMAND.

  check        check the manifest: its format, its history, and every file it lists
  outdated     list the drivers that have a newer release in the Maven repository
  update       add the newest release of one driver, or of all of them
  add          add a driver the manifest doesn't have yet
  deprecate    mark a release as replaced: it stays safe to keep, but isn't offered any more
  withdraw     mark a release as unsafe: it is never installed again
  restore      offer a deprecated release again, such as the one before a release that broke

Every command that changes the manifest raises its serial and reads checksums, the driver class and
the dependencies from the files themselves. Exits 1 if a check fails.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile

import jsonschema
import yaml
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap
from ruamel.yaml.scalarstring import DoubleQuotedScalarString as Quoted

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
MANIFEST = os.path.join(ROOT, "manifest.yaml")
SCHEMA = os.path.join(ROOT, "schema", "manifest.schema.json")
CENTRAL = "https://repo1.maven.org/maven2"
# Releases such as 12.1.5.0_special_89304 or 4.0.0-rc1 are not general releases.
RELEASE = re.compile(r"[0-9]+(\.[0-9]+)*")
# The oldest Java that IDDM 9 runs on is 21, whose class files have major version 65.
JAVA, CLASS_MAJOR = 21, 65
# Values for urlPattern placeholders, so the driver can be asked whether it accepts the URL.
SAMPLES = {"hostname": "db.example.com", "port": "5000", "dbname": "sample", "account": "acct",
           "warehouse": "wh", "httppath": "/sql/1.0/warehouses/sample"}


class Problem(Exception):
    """Something the person running the command can fix."""


# ---- Versions ----

def key(version):
    parts = [int(p) for p in version.split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def covers(newer, older):
    """True when the newer release runs on every product version the older one runs on."""
    if key(newer["minimumVersions"]["iddm"]) > key(older["minimumVersions"]["iddm"]):
        return False
    broken = older["incompatibleVersions"]["iddm"]
    return all(r in broken for r in newer["incompatibleVersions"]["iddm"])


def newest_active(driver):
    active = [r for r in driver["releases"] if r["status"] == "active"]
    return max(active, key=lambda r: key(r["version"])) if active else None


# ---- Maven repository ----

# Maven Central answers 429 when a CI runner's shared address asks too often; 5xx and dropped
# connections happen too. Each request is tried this many times, waiting longer each time.
ATTEMPTS, FIRST_WAIT, LONGEST_WAIT = 6, 5, 60


def open_url(url):
    """urlopen with retries on 429, 5xx and network errors. Honors Retry-After, up to LONGEST_WAIT."""
    request = urllib.request.Request(url, headers={"User-Agent": "jdbc-drivers"})
    for attempt in range(1, ATTEMPTS + 1):
        try:
            return urllib.request.urlopen(request, timeout=300)
        except urllib.error.HTTPError as e:
            if attempt == ATTEMPTS or not (e.code == 429 or e.code >= 500):
                raise
            asked = e.headers.get("Retry-After", "")
            wait = int(asked) if asked.isdigit() else FIRST_WAIT * 2 ** (attempt - 1)
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if attempt == ATTEMPTS:
                raise
            wait = FIRST_WAIT * 2 ** (attempt - 1)
        wait = min(wait, LONGEST_WAIT)
        print("  ...  %s did not answer; trying again in %ds" % (url, wait), file=sys.stderr)
        time.sleep(wait)


class Repository:
    def __init__(self, url=CENTRAL, cache=None):
        self.url = url.rstrip("/")
        self.cache = cache or os.path.join(os.path.expanduser("~"), ".cache", "jdbc-drivers")
        os.makedirs(self.cache, exist_ok=True)

    def read(self, path):
        try:
            with open_url(self.url + "/" + path) as response:
                return response.read()
        except OSError as e:
            raise Problem("could not read %s/%s (%s)" % (self.url, path, e))

    @staticmethod
    def folder(m):
        return "%s/%s" % (m["groupId"].replace(".", "/"), m["artifactId"])

    def path(self, m, extension="jar"):
        return "%s/%s/%s-%s.%s" % (self.folder(m), m["version"], m["artifactId"], m["version"], extension)

    def jar(self, m):
        """Downloads a JAR once, and checks it against the SHA-1 the repository publishes."""
        target = os.path.join(self.cache, self.path(m).replace("/", "_"))
        url = self.url + "/" + self.path(m)
        try:
            if not os.path.exists(target):
                with open_url(url) as r, open(target + ".part", "wb") as out:
                    while chunk := r.read(1 << 20):
                        out.write(chunk)
                os.replace(target + ".part", target)
            published = self.read(self.path(m) + ".sha1").decode().split()[0].lower()
        except OSError as e:
            raise Problem("could not download %s (%s)" % (url, e))
        if digest(target, "sha1") != published:
            os.remove(target)
            raise Problem("%s does not match the SHA-1 the repository publishes" % url)
        return target

    def versions(self, m):
        tree = ET.fromstring(self.read(self.folder(m) + "/maven-metadata.xml"))
        return sorted((v.text for v in tree.iter("version") if RELEASE.fullmatch(v.text)), key=key)

    def licenses(self, m):
        """The licenses the file's own POM names; empty when it names none."""
        tree = ET.fromstring(self.read(self.path(m, "pom")))
        return [((x.findtext("{*}name") or "").strip(), (x.findtext("{*}url") or "").strip())
                for x in tree.iterfind("{*}licenses/{*}license")]

    def runtime_dependencies(self, m):
        """What Maven itself would add to the classpath for this file, in its order."""
        with tempfile.TemporaryDirectory() as work:
            pom, out = os.path.join(work, "pom.xml"), os.path.join(work, "out.txt")
            with open(pom, "w") as f:
                f.write("<project><modelVersion>4.0.0</modelVersion><groupId>x</groupId>"
                        "<artifactId>x</artifactId><version>1</version><dependencies><dependency>"
                        "<groupId>%(groupId)s</groupId><artifactId>%(artifactId)s</artifactId>"
                        "<version>%(version)s</version></dependency></dependencies></project>" % m)
            if not shutil.which("mvn"):
                raise Problem("Maven (mvn) is not on the PATH; install it or add it to the PATH and try again")
            run = subprocess.run(
                ["mvn", "-B", "-q", "-f", pom, "org.apache.maven.plugins:maven-dependency-plugin:3.8.1:list",
                 "-DincludeScope=runtime", "-DoutputFile=" + out], capture_output=True, text=True)
            if run.returncode:
                raise Problem("Maven could not resolve %s: %s" % (coordinates(m), run.stdout.strip()[:500]))
            with open(out) as f:
                found = re.findall(r"^\s+([\w.-]+):([\w.-]+):jar:([\w.-]+):(?:compile|runtime)", f.read(), re.M)
        return [dict(groupId=g, artifactId=a, version=v) for g, a, v in found
                if (g, a) != (m["groupId"], m["artifactId"])]


_java_major = None


def java_major():
    """The major version of the java on the PATH, read once."""
    global _java_major
    if _java_major is None:
        out = subprocess.run(["java", "-version"], capture_output=True, text=True).stderr
        found = re.search(r'version "(?:1\.)?(\d+)', out)
        _java_major = int(found.group(1)) if found else 0
    return _java_major


def coordinates(m):
    return "%s:%s:%s" % (m["groupId"], m["artifactId"], m["version"])


def digest(path, algorithm):
    h = hashlib.new(algorithm)
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


# ---- What a driver JAR says about itself ----

def driver_classes(jar):
    with zipfile.ZipFile(jar) as z:
        try:
            text = z.read("META-INF/services/java.sql.Driver").decode("utf-8")
        except KeyError:
            return []
    return [name for line in text.splitlines() if (name := line.split("#")[0].strip())]


def class_major(jar, name):
    with zipfile.ZipFile(jar) as z:
        return struct.unpack(">H", z.read(name.replace(".", "/") + ".class")[6:8])[0]


def sample_url(pattern):
    url = pattern.replace("[:port]", ":" + SAMPLES["port"])
    return re.sub(r"\[([a-z]+)\]", lambda g: SAMPLES.get(g.group(1), "sample"), url)


def accepts(driver_class, jars, url):
    """Loads the driver with its dependencies and asks it whether it accepts the URL."""
    if not shutil.which("java"):
        raise Problem("Java (java) is not on the PATH; install Java 21 or add it to the PATH and try again")
    if java_major() < 21:
        raise Problem("the java on the PATH is Java %d; the checks need Java 21, the Java FID runs on" % java_major())
    run = subprocess.run(["java", "-cp", os.pathsep.join(jars), os.path.join(HERE, "Accepts.java"),
                          driver_class, url], capture_output=True, text=True, timeout=120)
    if any(line.startswith("accepts ") and line.endswith(" true") for line in run.stdout.splitlines()):
        return None
    return (run.stderr.strip().splitlines() or ["the driver answered no"])[-1]


# ---- Checks ----

class Report:
    def __init__(self):
        self.failures = 0

    def check(self, ok, label):
        print(("  ok    " if ok else "  FAIL  ") + label)
        self.failures += not ok
        return ok


def check_format(report, data):
    with open(SCHEMA) as f:
        errors = sorted(jsonschema.Draft202012Validator(json.load(f)).iter_errors(data), key=str)
    for e in errors:
        report.check(False, "%s: %s" % (where(data, list(e.path)), e.message))
    return not errors and report.check(True, "matches schema/manifest.schema.json")


def where(data, path):
    """The place of a schema error, with driver ids and versions instead of list positions."""
    names, node = [], data
    for step in path:
        node = node[step]
        if isinstance(step, int) and isinstance(node, dict):
            names.append(str(node.get("id") or node.get("version") or node.get("artifactId") or step))
        elif step not in ("drivers", "releases"):
            names.append(str(step))
    return " ".join(names) or "the manifest"


def check_rules(report, data):
    """The rules of the manifest standard that a schema can't express."""
    ids = [d["id"] for d in data["drivers"]]
    report.check(len(ids) == len(set(ids)), "driver ids are unique")
    for d in data["drivers"]:
        releases = d["releases"]
        versions = [r["version"] for r in releases]
        report.check(len(versions) == len(set(versions)), "%s: each version is listed once" % d["id"])
        for r in releases:
            label = "%s %s" % (d["id"], r["version"])
            if r["driver"]["version"] != r["version"]:
                report.check(False, "%s: driver.version is the release's version" % label)
            ranges = r["incompatibleVersions"]["iddm"]
            last = None
            for i, x in enumerate(ranges):
                until = x.get("until")
                ok = ((until is None and i == len(ranges) - 1) or (until and key(x["from"]) < key(until))) \
                    and (last is None or key(last) <= key(x["from"]))
                if not ok:
                    report.check(False, "%s: incompatibleVersions are in order, don't overlap, and only the"
                                        " last one has no until" % label)
                    break
                last = until
            if r["status"] == "active":
                newer = [n["version"] for n in releases if n["status"] == "active"
                         and key(n["version"]) > key(r["version"]) and covers(n, r)]
                if newer:
                    report.check(False, "%s is deprecated, because %s replaces it (./drivers deprecate %s)"
                                 % (label, newer[0], label))


# What may change in a release after it is listed. Everything else is fixed for good.
CHANGEABLE = {"status", "minimumVersions", "incompatibleVersions", "license", "urlPattern"}


def check_history(report, previous, data):
    print("Compared with the previous manifest (serial %s):" % previous["serial"])
    if previous == data:
        report.check(data["serial"] == previous["serial"], "no change")
        return
    report.check(data["serial"] > previous["serial"],
                 "serial went up (%s to %s)" % (previous["serial"], data["serial"]))
    now = {d["id"]: {r["version"]: r for r in d["releases"]} for d in data["drivers"]}
    for d in previous["drivers"]:
        if d["id"] not in now:
            report.check(False, "%s is still listed (withdraw its releases instead of deleting it)" % d["id"])
            continue
        for r in d["releases"]:
            label = "%s %s" % (d["id"], r["version"])
            new = now[d["id"]].get(r["version"])
            if new is None:
                report.check(False, "%s is still listed (withdraw it instead of deleting it)" % label)
                continue
            changed = [f for f in r if f not in CHANGEABLE and new[f] != r[f]]
            if changed:
                report.check(False, "%s keeps its %s: a listed release never changes" % (label, ", ".join(changed)))
            if r["status"] == "withdrawn" and new["status"] != "withdrawn":
                report.check(False, "%s stays withdrawn" % label)
        old = [r["version"] for r in d["releases"]]
        if set(old) <= set(now[d["id"]]) and list(now[d["id"]])[-len(old):] != old:
            report.check(False, "%s: new releases go at the top of the list, and the others keep their order" % d["id"])


def check_files(report, data, repository):
    for d in data["drivers"]:
        for r in d["releases"]:
            print("%s %s (%s):" % (d["name"], r["version"], r["status"]))
            jars = []
            for m in [r["driver"]] + r["dependencies"]:
                try:
                    jar = repository.jar(m)
                except Problem as e:
                    report.check(False, str(e))
                    continue
                if report.check(digest(jar, "sha256") == m["sha256"],
                                "%s matches its SHA-256" % coordinates(m)):
                    jars.append(jar)
            if len(jars) != 1 + len(r["dependencies"]):
                continue
            classes = driver_classes(jars[0])
            if not report.check(classes[-1:] == [r["driverClass"]],
                                "driverClass is the class FID lists, the last one the JAR names"
                                + ("" if classes[-1:] == [r["driverClass"]] else " (%s)" % ", ".join(classes))):
                continue
            major = class_major(jars[0], r["driverClass"])
            report.check(major <= CLASS_MAJOR, "runs on Java %d (built for Java %d)" % (JAVA, major - 44))
            url = sample_url(r["urlPattern"])
            error = accepts(r["driverClass"], jars, url)
            report.check(error is None, "accepts %s%s" % (url, " (%s)" % error if error else ""))
            wanted = {coordinates(m) for m in repository.runtime_dependencies(r["driver"])}
            listed = {coordinates(m) for m in r["dependencies"]}
            report.check(wanted == listed, "lists the dependencies Maven resolves"
                         + ("" if wanted == listed else ": %s" % (", ".join(sorted(wanted)) or "none")))


# ---- Changes ----

def editor():
    y = YAML()
    y.preserve_quotes = True
    y.width = 4096
    y.indent(mapping=2, sequence=4, offset=2)
    return y


def maven_file(m, sha256):
    return CommentedMap(groupId=m["groupId"], artifactId=m["artifactId"], version=Quoted(m["version"]),
                        sha256=Quoted(sha256))


def build_release(repository, m, minimum_iddm, url_pattern, license):
    """A new release entry, with every fact about the files read from the files."""
    jar = repository.jar(m)
    classes = driver_classes(jar)
    if not classes:
        raise Problem("%s has no META-INF/services/java.sql.Driver, so FID can't list it" % coordinates(m))
    dependencies = repository.runtime_dependencies(m)
    return CommentedMap(
        version=Quoted(m["version"]), status="active",
        minimumVersions=CommentedMap(iddm=Quoted(minimum_iddm)),
        incompatibleVersions=CommentedMap(iddm=[]),
        driverClass=classes[-1], urlPattern=Quoted(url_pattern), license=license,
        driver=maven_file(m, digest(jar, "sha256")),
        dependencies=[maven_file(x, digest(repository.jar(x), "sha256")) for x in dependencies])


def find(data, driver_id):
    for d in data["drivers"]:
        if d["id"] == driver_id:
            return d
    raise Problem("no driver %s; the manifest has %s" % (driver_id, ", ".join(d["id"] for d in data["drivers"])))


def find_release(data, driver_id, version):
    for r in find(data, driver_id)["releases"]:
        if r["version"] == version:
            return r
    raise Problem("no release %s of %s" % (version, driver_id))


def add_release(driver, release):
    """Puts the release first and deprecates the active ones it replaces. Returns their versions.

    An older release that an active one already replaces is itself added as deprecated."""
    if any(r["status"] == "active" and key(r["version"]) > key(release["version"]) and covers(r, release)
           for r in driver["releases"]):
        release["status"] = "deprecated"
    replaced = [r for r in driver["releases"] if r["status"] == "active"
                and key(r["version"]) < key(release["version"]) and covers(release, r)]
    for r in replaced:
        r["status"] = "deprecated"
    driver["releases"].insert(0, release)
    return [str(r["version"]) for r in replaced]


def newer_version(repository, driver):
    """The newest release in the repository, or None when the manifest already has it."""
    newest = max(driver["releases"], key=lambda r: key(r["version"]))
    available = repository.versions(newest["driver"])
    return available[-1] if available and key(available[-1]) > key(newest["version"]) else None


def update(data, repository, driver_id, version):
    """Returns one summary line for each driver that got a new release."""
    lines = []
    for d in [find(data, driver_id)] if driver_id else data["drivers"]:
        base = newest_active(d)
        if base is None:
            if driver_id:
                raise Problem("%s has no active release to copy from; add the new one by hand" % d["id"])
            print("%s: skipped, it has no active release" % d["id"])
            continue
        target = version or newer_version(repository, d)
        if target is None:
            print("%s: %s is the newest release" % (d["id"], base["version"]))
            continue
        if any(r["version"] == target for r in d["releases"]):
            raise Problem("%s %s is already listed" % (d["id"], target))
        old, new = base["driver"], dict(base["driver"], version=target)
        release = build_release(repository, new, base["minimumVersions"]["iddm"], base["urlPattern"],
                                CommentedMap(base["license"]))
        replaced = add_release(d, release)
        line = "**%s** %s to %s" % (d["name"], base["version"], target)
        if release["status"] == "deprecated":
            line = "**%s** %s added as deprecated, because %s replaces it" % (d["name"], target, base["version"])
        if replaced:
            line += "; %s is now deprecated" % ", ".join(replaced)
        notes = []
        if base["license"]["vendor"]:
            notes.append("Vendor license: confirm that [%s](%s) still covers %s."
                         % (base["license"]["name"], base["license"]["url"], target))
        if repository.licenses(old) != repository.licenses(new):
            notes.append("The license in the driver's POM changed. Check it.")
        if release["driverClass"] != base["driverClass"]:
            notes.append("The driver class changed from `%s` to `%s`." % (base["driverClass"], release["driverClass"]))
        before = [coordinates(m) for m in base["dependencies"]]
        after = [coordinates(m) for m in release["dependencies"]]
        if before != after:
            notes.append("Dependencies: %s, was %s." % (", ".join(after) or "none", ", ".join(before) or "none"))
        lines.append("\n".join(["- " + line] + ["  - " + n for n in notes]))
    return lines


def add(data, repository, a):
    if any(d["id"] == a.id for d in data["drivers"]):
        raise Problem("%s is already listed; use ./drivers update %s" % (a.id, a.id))
    parts = a.coordinates.split(":")
    if len(parts) not in (2, 3):
        raise Problem("give the driver as groupId:artifactId or groupId:artifactId:version")
    m = dict(groupId=parts[0], artifactId=parts[1])
    m["version"] = parts[2] if len(parts) == 3 else repository.versions(m)[-1]
    name, url = a.license_name, a.license_url
    if not (name and url):
        found = repository.licenses(m)
        if len(found) != 1 or not all(found[0]):
            raise Problem("the driver's POM doesn't name one license, so give --license-name and --license-url")
        name, url = name or found[0][0], url or re.sub("^http:", "https:", found[0][1])
    release = build_release(repository, m, a.minimum_iddm, a.url_pattern,
                            CommentedMap(name=name, url=url, vendor=a.vendor_license))
    data["drivers"].append(CommentedMap(id=a.id, name=a.name, releases=[release]))
    data["drivers"].yaml_set_comment_before_after_key(len(data["drivers"]) - 1, before="\n")
    line = "- **%s** %s, a new driver" % (a.name, m["version"])
    return [line + "\n  - %s license: [%s](%s). Confirm it." % ("Vendor" if a.vendor_license else "Open source", name, url)]


def set_status(data, driver_id, version, status):
    r = find_release(data, driver_id, version)
    if r["status"] == "withdrawn" and status != "withdrawn":
        raise Problem("%s %s is withdrawn for good" % (driver_id, version))
    if r["status"] == status:
        raise Problem("%s %s is already %s" % (driver_id, version, status))
    if status == "active":
        newer = [n["version"] for n in find(data, driver_id)["releases"] if n["status"] == "active"
                 and key(n["version"]) > key(version) and covers(n, r)]
        if newer:
            raise Problem("%s %s still replaces %s: withdraw it if it is unsafe, or deprecate it, then restore"
                          % (driver_id, newer[0], version))
    was, r["status"] = r["status"], status
    line = "- **%s** %s is now %s, was %s" % (find(data, driver_id)["name"], version, status, was)
    if newest_active(find(data, driver_id)) is None:
        line += "\n  - No active release is left, so the product stops offering this driver."
    return [line]


def change(path, summary, edit):
    """Loads the manifest keeping its comments, applies the edit, raises the serial and saves."""
    y = editor()
    with open(path) as f:
        data = y.load(f)
    lines = edit(data)
    if lines:
        data["serial"] += 1
        with open(path, "w") as f:
            y.dump(data, f)
        print("\n".join(lines))
    if summary:
        with open(summary, "w") as f:
            f.write("\n".join(lines) + ("\n" if lines else ""))


# ---- Command line ----

def arguments(argv):
    p = argparse.ArgumentParser(prog="./drivers", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--manifest", default=MANIFEST, help=argparse.SUPPRESS)
    p.add_argument("--repository", default=CENTRAL, help="Maven repository (default: Maven Central)")
    p.add_argument("--summary", metavar="FILE", help="also write what changed to FILE, as Markdown")
    commands = p.add_subparsers(dest="command", required=True, metavar="COMMAND")
    c = commands.add_parser("check", help="check the manifest and every file it lists")
    c.add_argument("--previous", metavar="FILE", help="the manifest before the change, to check the history rules")
    c.add_argument("--offline", action="store_true", help="check only the format and the rules, download nothing")
    commands.add_parser("outdated", help="list drivers that have a newer release")
    c = commands.add_parser("update", help="add the newest release of one driver, or of all")
    c.add_argument("driver", nargs="?", help="driver id (default: all)")
    c.add_argument("version", nargs="?", help="a given release instead of the newest")
    c = commands.add_parser("add", help="add a new driver")
    c.add_argument("coordinates", help="groupId:artifactId[:version]; the newest version if left out")
    c.add_argument("--id", required=True, help="short permanent id, such as mysql")
    c.add_argument("--name", required=True, help="the name users see")
    c.add_argument("--url-pattern", required=True, help="such as jdbc:mysql://[hostname][:port]/[dbname]")
    c.add_argument("--license-name", help="default: the one the driver's POM names")
    c.add_argument("--license-url", help="default: the one the driver's POM names")
    c.add_argument("--vendor-license", action="store_true", help="the user must accept it before the download")
    c.add_argument("--minimum-iddm", default="9.2.0", help="default: 9.2.0, the first that downloads drivers")
    for name, text in (("deprecate", "mark a release as replaced"), ("withdraw", "mark a release as unsafe"),
                       ("restore", "offer a deprecated release again")):
        c = commands.add_parser(name, help=text)
        c.add_argument("driver")
        c.add_argument("version")
    return p.parse_args(argv)


def main(argv=None):
    a = arguments(argv)
    repository = Repository(a.repository)
    if a.command == "check":
        report = Report()
        with open(a.manifest, "rb") as f:
            data = yaml.safe_load(f)
        print("The manifest:")
        if check_format(report, data):
            check_rules(report, data)
            if a.previous:
                with open(a.previous, "rb") as f:
                    check_history(report, yaml.safe_load(f), data)
            if not a.offline:
                check_files(report, data, repository)
        print("\n%s" % ("%d check(s) failed." % report.failures if report.failures else "All checks passed."))
        return 1 if report.failures else 0
    if a.command == "outdated":
        with open(a.manifest, "rb") as f:
            for d in yaml.safe_load(f)["drivers"]:
                new = newer_version(repository, d)
                print("%-12s %-14s %s" % (d["id"], d["releases"][0]["version"], "-> " + new if new else "newest"))
        return 0
    edits = {"update": lambda data: update(data, repository, a.driver, a.version),
             "add": lambda data: add(data, repository, a),
             "deprecate": lambda data: set_status(data, a.driver, a.version, "deprecated"),
             "withdraw": lambda data: set_status(data, a.driver, a.version, "withdrawn"),
             "restore": lambda data: set_status(data, a.driver, a.version, "active")}
    change(a.manifest, a.summary, edits[a.command])
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Problem as e:
        sys.exit("error: %s" % e)
