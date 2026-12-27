"""Ground truth for an Android project, without an Android SDK.

Usage: python android_verify.py            (cwd = the project)

  1. core/  - plain Java: compile, run its JUnit tests.
  2. app/   - aapt2 links the manifest and resources (so a bad layout or a
              missing string fails here), javac compiles against the real AOSP
              classes, and Robolectric launches the app's screens in the JVM.

What this does NOT prove: packaging, signing, or behaviour on a physical phone.
The generated GitHub Actions workflow builds the actual APK.

Prints COMPILE ERROR when a stage does not build, so the red-first gate can tell
"the tests failed" from "the tests never ran".
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

TC = Path(os.environ.get("MINIFACTORY_ANDROID_TOOLCHAIN",
                         # not inside the repo: Robolectric breaks on a space in this path
                         Path(os.environ.get("LOCALAPPDATA", Path.home())) / "minifactory/android"))
JDK = Path(os.environ.get("MINIFACTORY_JDK", "C:/Program Files/Java/jdk-17")) / "bin"
SEP = os.pathsep
API = "35"


def run(cmd, cwd, timeout=200):
    p = subprocess.run([str(c) for c in cmd], cwd=str(cwd), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=timeout)
    return p.returncode, (p.stdout + "\n" + p.stderr).strip()


def javac(sources, out: Path, cp, cwd):
    out.mkdir(parents=True, exist_ok=True)
    args = out.parent / f"{out.name}.args"
    args.write_text("\n".join('"' + Path(s).as_posix() + '"' for s in sources), encoding="utf-8")
    return run([JDK / "javac", "-encoding", "UTF-8", "--release", "17", "-nowarn", "-proc:none",
                "-cp", SEP.join(map(str, cp)) or ".", "-d", out, f"@{args}"], cwd)


def java_files(d: Path):
    return sorted(d.rglob("*.java")) if d.exists() else []


def test_classes(root: Path):
    return [f.relative_to(root).with_suffix("").as_posix().replace("/", ".")
            for f in java_files(root) if "@Test" in f.read_text(encoding="utf-8")]


def trim(text: str) -> str:
    """Drop JUnit/Robolectric stack frames; keep the failures themselves."""
    noise = re.compile(r"^\s*at (?:org\.junit|org\.robolectric|java\.|jdk\.|sun\.|android\.)"
                       r"|^WARNING|^\s*\.\.\. \d+ (?:more|trimmed)")
    return "\n".join(ln for ln in text.splitlines() if not noise.match(ln))[:7000]


def junit(classes, cp, cwd, extra=()):
    if not classes:
        return 1, "no test classes found"
    return run([JDK / "java", "-Dfile.encoding=UTF-8", "-Dstdout.encoding=UTF-8",
                "-Dstderr.encoding=UTF-8", "-Xmx900m", *extra, "-cp", SEP.join(map(str, cp)),
                "org.junit.runner.JUnitCore", *classes], cwd)


def main() -> int:
    proj = Path.cwd()
    tmp = Path(tempfile.mkdtemp(prefix="mf-android-"))
    try:
        return verify(proj, tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def verify(proj: Path, tmp: Path) -> int:
    libs = sorted((TC / "lib").glob("*.jar"))
    junit_libs = [j for j in libs if j.name.startswith(("junit-4", "hamcrest"))]
    android = TC / "dl" / "android-all.jar"

    # --- compile core and link resources side by side ----------------------
    core_main, core_test = tmp / "core-main", tmp / "core-test"
    appsrc = proj / "app/src/main"
    manifest = appsrc / "AndroidManifest.xml"
    has_app = manifest.exists()

    def build_core():
        rc, out = javac(java_files(proj / "core/src/main/java"), core_main, [], proj)
        if rc:
            return rc, "core/src/main\n" + out
        rc, out = javac(java_files(proj / "core/src/test/java"), core_test,
                        [core_main, *junit_libs], proj)
        return rc, "core/src/test\n" + out if rc else ""

    def link_resources():
        if not has_app:
            return 0, ""
        gradle = (proj / "app/build.gradle").read_text(encoding="utf-8")
        ns = re.search(r"namespace\s*=?\s*['\"]([\w.]+)", gradle)
        if not ns:
            return 1, "app/build.gradle declares no namespace"
        (tmp / "ns").write_text(ns.group(1))
        text = manifest.read_text(encoding="utf-8")
        if not re.search(r"<manifest[^>]*\bpackage=", text):
            text = text.replace("<manifest", f'<manifest package="{ns.group(1)}"', 1)
        (tmp / "AndroidManifest.xml").write_text(text, encoding="utf-8")
        cmd = [TC / "aapt2.exe", "link", "-I", android, "--manifest", tmp / "AndroidManifest.xml",
               "--java", tmp / "gen", "-o", tmp / "res.apk", "--auto-add-overlay",
               "--min-sdk-version", "26", "--target-sdk-version", API,
               "--version-code", "1", "--version-name", "1.0"]
        if (appsrc / "res").exists():
            rc, out = run([TC / "aapt2.exe", "compile", "--dir", appsrc / "res",
                           "-o", tmp / "res.zip"], proj)
            if rc:
                return rc, "app/src/main/res\n" + out
            cmd.append(tmp / "res.zip")
        rc, out = run(cmd, proj)
        return rc, "aapt2 link (manifest + resources)\n" + out if rc else ""

    with ThreadPoolExecutor(2) as pool:
        a, b = pool.submit(build_core), pool.submit(link_resources)
        for rc, out in (a.result(), b.result()):
            if rc:
                print("COMPILE ERROR in " + out[:7000])
                return 1

    app_main, app_test = tmp / "app-main", tmp / "app-test"
    if has_app:
        rc, out = javac(java_files(appsrc / "java") + java_files(tmp / "gen"), app_main,
                        [android, core_main], proj)
        if rc:
            print("COMPILE ERROR in app/src/main\n" + out[:7000])
            return 1
        tests = java_files(proj / "app/src/test/java")
        if tests:
            rc, out = javac(tests, app_test, [app_main, core_main, *libs, android], proj)
            if rc:
                print("COMPILE ERROR in app/src/test\n" + out[:7000])
                return 1

    # --- run both suites side by side ---------------------------------------
    jobs = {"core": lambda: junit(test_classes(proj / "core/src/test/java"),
                                  [core_test, core_main, *junit_libs], proj)}
    if has_app and java_files(proj / "app/src/test/java"):
        cfg = app_test / "com/android/tools"
        cfg.mkdir(parents=True, exist_ok=True)
        esc = lambda p: Path(p).as_posix()
        (cfg / "test_config.properties").write_text(
            f"android_merged_manifest={esc(tmp / 'AndroidManifest.xml')}\n"
            f"android_resource_apk={esc(tmp / 'res.apk')}\n"
            f"android_merged_assets={esc(tmp)}\n"
            f"android_custom_package={(tmp / 'ns').read_text()}\n", encoding="utf-8")
        (app_test / "robolectric.properties").write_text(f"sdk={API}\n", encoding="utf-8")
        jobs["app"] = lambda: junit(
            test_classes(proj / "app/src/test/java"),
            [app_test, app_main, core_main, *libs, android], proj,
            ["-Drobolectric.offline=true",
             f"-Drobolectric.dependency.dir={(TC / 'dl').as_posix()}"])

    ok = True
    with ThreadPoolExecutor(2) as pool:
        futures = {k: pool.submit(v) for k, v in jobs.items()}
        for name, fut in futures.items():
            rc, out = fut.result()
            ok &= rc == 0
            for t in sorted(set(re.findall(r"^\d+\) (.+)$", out, re.M))):
                print(f"FAILED-TEST {t}")       # names first, so clipping never hides one
            print(f"=== {name}: {'PASS' if rc == 0 else 'FAIL'} ===\n{trim(out)}\n")
    print("ALL PASS" if ok else "TESTS FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
