"""Tests for the manifest rules. They download nothing: python -m pytest tools"""
import copy

import pytest

import drivers


def release(version, status="active", minimum="9.2.0", broken=()):
    m = dict(groupId="com.example", artifactId="driver", version=version, sha256="a" * 64)
    return dict(version=version, status=status, minimumVersions=dict(iddm=minimum),
                incompatibleVersions=dict(iddm=list(broken)), driverClass="com.example.Driver",
                urlPattern="jdbc:example://[hostname]",
                license=dict(name="Apache", url="https://example.com", vendor=False), driver=m, dependencies=[])


def manifest(*releases, serial=1):
    return dict(schemaVersion="1.0", serial=serial,
                drivers=[dict(id="example", name="Example", releases=list(releases))])


def failures(check, *args):
    report = drivers.Report()
    check(report, *args)
    return report.failures


def history(before, edit):
    after = copy.deepcopy(before)
    after["serial"] += 1
    edit(after)
    return failures(drivers.check_history, before, after)


def test_a_complete_manifest_passes():
    data = manifest(release("2.0"), release("1.0", "deprecated"))
    assert failures(drivers.check_format, data) == 0
    assert failures(drivers.check_rules, data) == 0


@pytest.mark.parametrize("field", list(release("1.0")))
def test_every_release_field_is_required(field):
    data = manifest(release("1.0"))
    del data["drivers"][0]["releases"][0][field]
    assert failures(drivers.check_format, data) == 1


def test_a_hash_that_yaml_read_as_a_number_fails():
    data = manifest(release("1.0"))
    data["drivers"][0]["releases"][0]["driver"]["sha256"] = 0
    assert failures(drivers.check_format, data) == 1


def test_a_replaced_release_must_be_deprecated():
    assert failures(drivers.check_rules, manifest(release("2.0"), release("1.0"))) == 1


def test_a_release_stays_active_for_products_the_newer_one_does_not_run_on():
    assert failures(drivers.check_rules, manifest(release("2.0", minimum="9.3.0"), release("1.0"))) == 0
    newer = release("2.0", broken=[{"from": "9.4.0"}])
    assert failures(drivers.check_rules, manifest(newer, release("1.0"))) == 0


@pytest.mark.parametrize("ranges, expected", [
    ([{"from": "9.2.0", "until": "9.3.0"}, {"from": "9.4.0"}], 0),
    ([{"from": "9.3.0", "until": "9.2.0"}], 1),
    ([{"from": "9.2.0"}, {"from": "9.4.0"}], 1),
    ([{"from": "9.2.0", "until": "9.5.0"}, {"from": "9.4.0"}], 1),
])
def test_incompatible_ranges_are_ordered_and_do_not_overlap(ranges, expected):
    assert failures(drivers.check_rules, manifest(release("1.0", broken=ranges))) == expected


def test_a_driver_id_is_used_once():
    data = manifest(release("1.0"))
    data["drivers"] *= 2
    assert failures(drivers.check_rules, data) == 1


def test_history_accepts_a_new_release_and_a_status_change():
    def edit(data):
        data["drivers"][0]["releases"][0]["status"] = "deprecated"
        data["drivers"][0]["releases"].insert(0, release("2.0"))
    assert history(manifest(release("1.0")), edit) == 0


@pytest.mark.parametrize("edit", [
    lambda d: d.update(serial=1, schemaVersion="1.1"),
    lambda d: d["drivers"][0].update(id="renamed"),
    lambda d: d["drivers"][0]["releases"].pop(0),
    lambda d: d["drivers"][0]["releases"][0]["driver"].update(sha256="b" * 64),
    lambda d: d["drivers"][0]["releases"][0].update(driverClass="com.example.Other"),
    lambda d: d["drivers"][0]["releases"][1].update(status="active"),
    lambda d: d["drivers"][0]["releases"].reverse(),
    lambda d: d["drivers"][0]["releases"].append(release("0.9", "deprecated")),
], ids=["serial not raised", "driver renamed", "release deleted", "file changed", "class changed",
        "withdrawn release brought back", "reordered", "new release at the bottom"])
def test_history_refuses(edit):
    before = manifest(release("2.0"), release("1.0", "withdrawn"))
    assert history(before, edit) == 1


def test_adding_a_release_deprecates_the_one_it_replaces():
    driver = manifest(release("1.1"), release("1.0", "withdrawn"))["drivers"][0]
    assert drivers.add_release(driver, release("1.2")) == ["1.1"]
    assert [(r["version"], r["status"]) for r in driver["releases"]] == [
        ("1.2", "active"), ("1.1", "deprecated"), ("1.0", "withdrawn")]


def test_adding_an_older_release_adds_it_as_deprecated():
    driver = manifest(release("2.0"))["drivers"][0]
    assert drivers.add_release(driver, release("1.0")) == []
    assert [(r["version"], r["status"]) for r in driver["releases"]] == [("1.0", "deprecated"), ("2.0", "active")]


def test_a_withdrawn_release_stays_withdrawn():
    with pytest.raises(drivers.Problem):
        drivers.set_status(manifest(release("1.0", "withdrawn")), "example", "1.0", "deprecated")


def test_restore_brings_back_the_release_before_a_withdrawn_one():
    data = manifest(release("2.0", "withdrawn"), release("1.0", "deprecated"))
    drivers.set_status(data, "example", "1.0", "active")
    assert drivers.newest_active(data["drivers"][0])["version"] == "1.0"
    assert failures(drivers.check_rules, data) == 0


def test_restore_is_refused_while_a_newer_active_release_replaces_it():
    data = manifest(release("2.0"), release("1.0", "deprecated"))
    with pytest.raises(drivers.Problem, match="2.0 still replaces 1.0"):
        drivers.set_status(data, "example", "1.0", "active")


def test_restore_of_a_withdrawn_release_is_refused():
    with pytest.raises(drivers.Problem, match="withdrawn for good"):
        drivers.set_status(manifest(release("1.0", "withdrawn")), "example", "1.0", "active")


def test_versions_compare_by_number():
    assert drivers.key("26.10.0") > drivers.key("26.7.0") > drivers.key("9.7.0")
    assert drivers.key("4.0") == drivers.key("4.0.0")
    assert not drivers.RELEASE.fullmatch("12.1.5.0_special_89304")


def test_saving_keeps_comments_and_raises_the_serial(tmp_path):
    path, text = tmp_path / "manifest.yaml", open(drivers.MANIFEST).read()
    path.write_text(text)
    with open(path) as f:
        data = drivers.editor().load(f)
    r = data["drivers"][0]["releases"][0]
    was = 'status: %s' % r["status"]
    drivers.change(str(path), None, lambda d: drivers.set_status(d, d["drivers"][0]["id"], r["version"], "withdrawn"))
    assert path.read_text() == text.replace("serial: %d" % data["serial"], "serial: %d" % (data["serial"] + 1)) \
        .replace(was, "status: withdrawn", 1)


def test_downloads_retry_after_too_many_requests(monkeypatch):
    import io
    import urllib.error
    calls, waits = [], []

    def fake_urlopen(request, timeout):
        calls.append(request.full_url)
        if len(calls) < 3:
            raise urllib.error.HTTPError(request.full_url, 429, "Too Many Requests", {"Retry-After": "2"}, None)
        return io.BytesIO(b"ok")

    monkeypatch.setattr(drivers.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(drivers.time, "sleep", waits.append)
    assert drivers.open_url("https://repo.example/x").read() == b"ok"
    assert len(calls) == 3 and waits == [2, 2]


def test_a_missing_file_is_not_retried(monkeypatch):
    import urllib.error
    calls = []

    def fake_urlopen(request, timeout):
        calls.append(1)
        raise urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, None)

    monkeypatch.setattr(drivers.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(urllib.error.HTTPError):
        drivers.open_url("https://repo.example/x")
    assert calls == [1]
