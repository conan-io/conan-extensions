import json
import tempfile
import textwrap
import os
import datetime
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from tools import load, save, run


@pytest.fixture(autouse=True)
def conan_test():
    old_env = dict(os.environ)
    conan_home = tempfile.mkdtemp(suffix='conans')
    env_vars = {"CONAN_HOME": conan_home}
    os.environ.update(env_vars)
    current = tempfile.mkdtemp(suffix="conans")
    cwd = os.getcwd()
    os.chdir(current)

    repo = os.path.join(os.path.dirname(__file__), "..")
    run(f"conan config install {repo}")
    run("conan profile detect")
    try:
        yield
    finally:
        os.chdir(cwd)
        os.environ.clear()
        os.environ.update(old_env)


def _fake_conan_sources(graph):
    # Fake the existence of conan_sources.tgz file to avoid contacting Artifactory for the tests
    for _, node in graph["nodes"].items():
        recipe_folder = node.get("recipe_folder")
        if recipe_folder:
            fake_sources_tgz_path = os.path.join(os.path.dirname(node.get("recipe_folder")), "d", "conan_sources.tgz")
            save(fake_sources_tgz_path, "")
        if node.get("python_requires"):
            for _, pyreq_info in node.get("python_requires").items():
                fake_pyreq_tgz_path = os.path.join(os.path.dirname(pyreq_info.get("path")), "d", "conan_sources.tgz")
                save(fake_pyreq_tgz_path, "")


def test_static_library_skip_binaries():
    """
    Test skip binaries behavior with static and shared libraries
    """
    run("conan new cmake_lib -d name=lib1 -d version=1.0")
    conanfile = load("conanfile.py")
    conanfile = conanfile.replace('package_type = "library"', 'package_type = "static-library"')
    save("conanfile.py", conanfile)
    run("conan create .")

    run("conan new cmake_lib -d name=lib2 -d version=1.0 -d requires=lib1/1.0 --force")
    conanfile = load("conanfile.py")
    conanfile = conanfile.replace('package_type = "library"', 'package_type = "shared-library"')
    #conanfile = conanfile.replace('self.requires("liba/1.0")', 'self.requires("liba/1.0", transitive_libs=True)')
    save("conanfile.py", conanfile)
    run("conan create . -o lib2/*:shared=True")

    run("conan new cmake_lib -d name=lib3 -d version=1.0 -d requires=lib2/1.0 --force")

    run("conan create . -o lib2/1.0:shared=True -f json > create.json")
    graph = json.loads(load("create.json"))["graph"]
    assert graph["nodes"]["3"]["binary"] == "Skip"
    assert graph["nodes"]["3"]["package_folder"] is None

    _fake_conan_sources(graph)
    out = run("conan art:build-info create create.json build_name 1 repo --with-dependencies > bi.json")
    assert "WARN: Package is marked as 'Skip' for lib1/1.0" in out
    build_info = json.loads(load("bi.json"))
    assert "lib3/1.0" in build_info["modules"][1]["id"].split(":")[0]  # libc package
    # Remove package id and rrev leave them as "<name>/<version> :: <file>" to make the asserts platform agnostic
    dependencies_ids = [f"{dep['id'].split('#')[0]} ::{dep['id'].split('::')[-1]}" for dep in build_info["modules"][1]["dependencies"]]
    assert len(dependencies_ids) == 2  # liba package files are not present as binary is skipped
    assert "lib2/1.0 :: conaninfo.txt" in dependencies_ids
    assert "lib2/1.0 :: conanmanifest.txt" in dependencies_ids

    run("conan create . -o lib2/1.0:shared=True -c:a tools.graph:skip_binaries=False -f json > create.json")
    graph = json.loads(load("create.json"))["graph"]
    assert graph["nodes"]["3"]["binary"] == "Cache"
    assert graph["nodes"]["3"]["package_folder"] is not None

    _fake_conan_sources(graph)
    out = run("conan art:build-info create create.json build_name 1 repo --with-dependencies > bi.json")
    assert "WARN: Package is marked as 'Skip' for lib1/1.0" not in out
    build_info = json.loads(load("bi.json"))
    assert "lib3/1.0" in build_info["modules"][1]["id"].split(":")[0]  # libc package
    # Remove package id and rrev leave them as "<name>/<version>#rrev :: <file>" to make the asserts platform agnostic
    dependencies_ids = [f"{dep['id'].split('#')[0]} ::{dep['id'].split('::')[-1]}" for dep in build_info["modules"][1]["dependencies"]]
    assert len(dependencies_ids) == 4  # liba package files now should be present
    assert "lib2/1.0 :: conaninfo.txt" in dependencies_ids
    assert "lib2/1.0 :: conanmanifest.txt" in dependencies_ids
    assert "lib1/1.0 :: conaninfo.txt" in dependencies_ids
    assert "lib1/1.0 :: conanmanifest.txt" in dependencies_ids


def test_tool_require_skip_binaries():
    """
    Test skip binaries behavior on tool require added as cache dependency
    """
    conanfile = textwrap.dedent("""
        from conan import ConanFile

        class Meson(ConanFile):
            name = "meson"
            version = 1.0
            package_type = "application"

            def package_info(self):
                self.cpp_info.includedirs = []
                self.cpp_info.libdirs = []
                self.cpp_info.bindirs = []
        """)
    save(os.path.join(os.curdir, "conanfile.py"), conanfile)
    run("conan create .")

    run("conan new cmake_lib -d name=libb -d version=1.0 --force")
    conanfile = load("conanfile.py")
    conanfile = conanfile.replace('package_type = "library"',
                                  'package_type = "static-library"\n    tool_requires = "meson/1.0"')
    save("conanfile.py", conanfile)
    run("conan create .")

    run("conan new cmake_lib -d name=libc -d version=1.0 -d requires=libb/1.0 --force")

    run("conan create . -f json > create.json")

    graph = json.loads(load("create.json"))["graph"]
    assert graph["nodes"]["3"]["binary"] == "Skip"
    assert graph["nodes"]["3"]["package_folder"] is None

    # Set package revision to null to simulate issue https://github.com/conan-io/conan-extensions/issues/170
    graph["nodes"]["3"]["prev"] = None
    save("create.json", json.dumps({"graph": graph}))

    _fake_conan_sources(graph)
    out = run("conan art:build-info create create.json build_name 1 repo --add-cached-deps --with-dependencies > bi.json")
    assert "WARN: Package is marked as 'Skip' for meson/1.0" in out
    bi = load("bi.json")
    build_info = json.loads(bi)
    # Check libb recipe depends on meson recipe
    assert "meson" in build_info["modules"][2]["dependencies"][0]["id"]
    # Check libb package has no dependencies (meson package not in cache bc is was skipped as not needed)
    assert len(build_info["modules"][3]["dependencies"]) == 0

    run("conan create . -c:a tools.graph:skip_binaries=False -f json > create.json")
    graph = json.loads(load("create.json"))["graph"]
    assert graph["nodes"]["3"]["binary"] == "Cache"
    assert graph["nodes"]["3"]["package_folder"] is not None

    _fake_conan_sources(graph)
    out = run(
        "conan art:build-info create create.json build_name 1 repo --add-cached-deps --with-dependencies > bi.json")
    assert "WARN: Package is marked as 'Skip' for meson/1.0" not in out
    bi = load("bi.json")
    build_info = json.loads(bi)
    # Check libb recipe depends on meson recipe
    assert "meson" in build_info["modules"][2]["dependencies"][0]["id"]
    # Check libb package now has the meson dependency
    build_info["modules"][3]["dependencies"]
    assert len(build_info["modules"][3]["dependencies"]) == 2


def test_python_requires_in_build_info_dependencies():
    pyreq_cf = textwrap.dedent("""
        from conan import ConanFile

        class PyreqConan(ConanFile):
            name = "pyreq"
            version = "1.0"
            package_type = "python-require"
    """)
    save("conanfile.py", pyreq_cf)
    run("conan create .")

    app_cf = textwrap.dedent("""
        from conan import ConanFile

        class AppConan(ConanFile):
            name = "app"
            version = "1.0"
            package_type = "application"
            python_requires = "pyreq/1.0"
    """)
    save("conanfile.py", app_cf)
    run("conan create . -f json > create.json")

    graph = json.loads(load("create.json"))["graph"]
    _fake_conan_sources(graph)

    run("conan art:build-info create create.json build_name 1 repo --with-dependencies > bi.json")
    build_info = json.loads(load("bi.json"))

    modules = build_info["modules"]
    app_recipe_module = [m for m in modules if m["id"] == "app/1.0#697c25af89f95d7c16b88d97972fb7ad"][0]
    app_pkg_module = [m for m in modules if
                      "app/1.0#697c25af89f95d7c16b88d97972fb7ad:19f85b5f0cf7b39158b8bce1a58bcb78449fee9d" in m["id"]][0]

    app_recipe_module_deps = [d["id"] for d in app_recipe_module.get("dependencies")]
    assert "pyreq/1.0#7ff25468818796e3c188019d6db1ff93 :: conan_sources.tgz" in app_recipe_module_deps
    assert "pyreq/1.0#7ff25468818796e3c188019d6db1ff93 :: conanfile.py" in app_recipe_module_deps
    assert "pyreq/1.0#7ff25468818796e3c188019d6db1ff93 :: conanmanifest.txt" in app_recipe_module_deps
    # assert python require is not a dependency of the package
    assert len(app_pkg_module.get("dependencies")) == 0

    # Test no python_requires found if --with-dependencies is not used
    run("conan art:build-info create create.json build_name 1 repo > bi_nodeps.json")
    build_info = json.loads(load("bi_nodeps.json"))

    modules = build_info["modules"]
    app_recipe_module = [m for m in modules if m["id"] == "app/1.0#697c25af89f95d7c16b88d97972fb7ad"][0]
    app_pkg_module = [m for m in modules if
                      "app/1.0#697c25af89f95d7c16b88d97972fb7ad:19f85b5f0cf7b39158b8bce1a58bcb78449fee9d" in m["id"]][0]

    assert "dependencies" not in app_recipe_module
    assert "dependencies" not in app_pkg_module



def test_formatted_time():
    """Compare local timestamp hours from build-info JSON with current timestamp in UTC"""
    run("conan new cmake_lib -d name=lib1 -d version=1.0")
    run("conan create . -f json > create.json")

    graph = json.loads(load("create.json"))["graph"]
    _fake_conan_sources(graph)

    run("conan art:build-info create create.json build_name 1 repo --with-dependencies > bi.json")

    build_info = json.loads(load("bi.json"))
    timestamp = build_info["started"]

    # Parse the timestamp and convert to UTC
    # Format is like: 2025-11-25T14:11:25.980+0100 (3-digit milliseconds, timezone without colon)
    # Use regex to capture all parts
    pattern = r'(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})\.(\d{3})([+-]\d{4})'
    match = re.match(pattern, timestamp)
    assert match, f"Timestamp format does not match expected pattern: {timestamp}"

    year, month, day, hour, minute, second, millis, tz_str = match.groups()

    # Create datetime object
    dt = datetime.datetime(int(year), int(month), int(day), int(hour), int(minute), int(second), int(millis) * 1000)

    # Parse timezone offset like +0100 or -0500
    tz_sign = tz_str[0]
    tz_hours = int(tz_str[1:3])
    tz_minutes = int(tz_str[3:5])
    tz_offset = datetime.timedelta(hours=tz_hours, minutes=tz_minutes)
    if tz_sign == '-':
        tz_offset = -tz_offset
    tz_info = datetime.timezone(tz_offset)
    timestamp_utc = dt.replace(tzinfo=tz_info).astimezone(datetime.timezone.utc)

    # Get current UTC time and compare within the same hour
    current_utc = datetime.datetime.now(datetime.timezone.utc)
    assert timestamp_utc.replace(minute=0, second=0, microsecond=0) == \
           current_utc.replace(minute=0, second=0, microsecond=0)


def test_missing_files_warning():
    """
    Test that there are no warnings about missing compressed files
    """
    run("conan new header_lib -d name=lib1 -d version=1.0")
    run("conan create . -f json > create.json")
    graph = json.loads(load("create.json"))["graph"]
    _fake_conan_sources(graph)
    run("conan upload lib1/1.0 -r conancenter --dry-run")  # Simulate upload to generate the expected .tgz files

    out = run("conan art:build-info create create.json build_name 1 repo --with-dependencies > bi.json")
    assert not "WARN: There are missing compressed files" in out


@pytest.mark.parametrize("compression, extension", [
    ("gz", "tgz"),
    ("xz", "txz"),
    pytest.param("zst", "tzst", marks=pytest.mark.skipif(sys.version_info < (3, 14),
                                                         reason="zst requires Python 3.14")),
])
def test_compression_formats(compression, extension):
    """
    Test that the compressed files are in the Build Info for every compression format
    """
    run("conan new header_lib -d name=lib1 -d version=1.0")
    save("notes.txt", "exported file")
    save("conanfile.py", load("conanfile.py").replace("exports_sources =", 'exports = "notes.txt"\n    exports_sources ='))
    run("conan create . -f json > create.json")
    run(f"conan upload lib1/1.0 -c -r conancenter --dry-run -cc core.upload:compression_format={compression}")

    out = run("conan art:build-info create create.json build_name 1 repo > bi.json")
    assert "There are missing compressed files" not in out

    build_info = json.loads(load("bi.json"))
    artifacts = {artifact["name"]: artifact for module in build_info["modules"] for artifact in module["artifacts"]}
    for name in ("conan_export", "conan_sources", "conan_package"):
        artifact = artifacts[f"{name}.{extension}"]
        assert artifact["type"] == extension
        assert artifact["path"].endswith(f"/{name}.{extension}")


@pytest.fixture
def fake_artifactory():
    """
    Local server that only has the .txz sources of lib1, and keeps track of the requested files
    """
    requested = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requested.append(self.path)
            found = "/lib1/" in self.path and self.path.endswith("/conan_sources.txz")
            body = {"checksums": {"sha1": "sha1", "sha256": "sha256", "md5": "md5"}} if found else {}
            self.send_response(200 if found else 404)
            self.send_header("content-type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/artifactory", requested
    finally:
        server.shutdown()
        server.server_close()


def test_remote_sources_requests(fake_artifactory):
    """
    Test that the sources are found in Artifactory with another compression format, and that
    each file is requested only once, even if it was not found
    """
    url, requested = fake_artifactory
    conanfile = textwrap.dedent("""
        from conan import ConanFile

        class Pkg(ConanFile):
            version = "1.0"
        """)
    save("conanfile.py", conanfile)
    run("conan create . --name=lib1")
    save("conanfile.py", conanfile + '    requires = "lib1/1.0"\n')
    run("conan create . --name=lib2 -f json > create.json")

    # lib1 appears twice: as a module and as a dependency of lib2
    run(f"conan art:build-info create create.json build_name 1 repo --url={url} "
        "--with-dependencies --add-cached-deps > bi.json")

    # The path ends like: <name>/<version>/_/<rrev>/export/<file>
    requested_files = sorted((path.split("/")[-6], path.split("/")[-1]) for path in requested)
    assert requested_files == [("lib1", "conan_sources.tgz"),
                               ("lib1", "conan_sources.txz"),
                               ("lib2", "conan_sources.tgz"),
                               ("lib2", "conan_sources.txz"),
                               ("lib2", "conan_sources.tzst")]

    build_info = json.loads(load("bi.json"))
    entries = [entry for module in build_info["modules"]
               for entry in module["artifacts"] + module.get("dependencies", [])]
    sources = [entry for entry in entries if "conan_sources" in entry.get("name", entry.get("id"))]
    # Once in the lib1 module and once in the dependencies of lib2
    assert len(sources) == 2
    for entry in sources:
        assert entry["type"] == "txz"
        assert entry["sha1"] == "sha1"
