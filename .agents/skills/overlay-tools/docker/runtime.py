"""Run with Gentoo's system Python inside a disposable container."""

import contextlib
import ctypes
import os
import re
import shutil
import signal
import subprocess as sp
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from overlay_tools.core.staged_assertions import load_json
from overlay_tools.core.update_policy import EXACT_ATOM_RE, VERSION_SUFFIX_RE


def recipes(path):
    data = load_json(path.read_text())
    if (
        not isinstance(data, dict)
        or set(data) != {"version", "packages"}
        or type(data["version"]) is not int
        or data["version"] != 1
        or not isinstance(data["packages"], dict)
    ):
        raise ValueError("Invalid runtime registry")
    for atom, r in data["packages"].items():
        if (
            not EXACT_ATOM_RE.fullmatch(atom)
            or VERSION_SUFFIX_RE.search(atom)
            or not isinstance(r, dict)
        ):
            raise ValueError(atom)
        if set(r) in ({"install_only"}, {"exempt"}):
            reason = next(iter(r.values()))
            if not isinstance(reason, str) or not reason.strip():
                raise ValueError(atom)
            continue
        cmd = r.get("command")
        env = r.get("env")
        ready = set(r) & {"window", "output", "survive"}
        if (
            len(ready) != 1
            or set(r) - ready - {"command", "env", "timeout", "reason"}
            or not isinstance(cmd, list)
            or not cmd
            or not all(isinstance(a, str) and a.strip() for a in cmd)
            or not isinstance(env, dict)
            or not all(
                re.fullmatch("[A-Z_][A-Z_0-9]*", k) and isinstance(v, str) for k, v in env.items()
            )
            or type(r.get("timeout")) is not int
            or not 1 <= r["timeout"] <= 300
            or not isinstance(r.get("reason", ""), str)
            or ("--no-sandbox" in cmd and not r.get("reason", "").strip())
        ):
            raise ValueError(atom)
        value = r[ready.pop()]
        if "survive" in r:
            if type(value) is not int or not 0 < value < r["timeout"]:
                raise ValueError(atom)
        elif not isinstance(value, str) or not value.strip():
            raise ValueError(atom)
        else:
            re.compile(value)
    return data["packages"]


def closure(cpv, trees):
    import portage
    from portage._sets import load_default_config

    db = trees["vartree"].dbapi
    system = load_default_config(portage.settings, trees).getSets()["system"]
    pending = [cpv, *(p for a in system.getAtoms() for p in db.match(a))]
    seen = set()
    while pending:
        pkg = pending.pop()
        if pkg in seen:
            continue
        seen.add(pkg)
        deps, use = db.aux_get(pkg, ["RDEPEND", "USE"])
        ok, atoms = portage.dep_check(
            deps, None, portage.settings, myuse=use.split(), trees=portage.db
        )
        if not ok:
            raise ValueError(atoms)
        for atom in atoms:
            if not atom.blocker:
                pending.extend(db.match(atom))
    return seen


def elfs(paths):
    for path in paths:
        if path.is_file() and not path.is_symlink():
            with path.open("rb") as f:
                if f.read(4) == b"\x7fELF":
                    yield path


def candidates(files):
    return {
        m.decode()
        for f in files
        for m in re.findall(rb"lib[\w+.-]+?\.so(?:\.\d+)*", f.read_bytes())
    }


def audit(cpv, previous):
    import portage

    trees = portage.db["/"]
    db = trees["vartree"].dbapi
    allowed = closure(cpv, trees)
    files = list(elfs(map(Path, db._dblink(cpv).getcontents())))
    cache = {}
    for line in sp.check_output(["ldconfig", "-p"], text=True).splitlines():
        if " => " in line and "x86-64" in line:
            cache.setdefault(line.split()[0], Path(line.split(" => ")[1]))
    owners = {}
    for pkg in db.cpv_all():
        for path, entry in db._dblink(pkg).getcontents().items():
            if entry[0] == "obj" and ".so" in path:
                owners[Path(path).resolve()] = pkg

    def owner(name, dirs):
        path = next((d / name for d in dirs if (d / name).is_file()), cache.get(name))
        return owners.get(path.resolve()) if path and path.is_file() else None

    failures = []
    for f in files:
        dynamic = sp.check_output(["readelf", "-dW", f], text=True)
        dirs = [
            Path(d.replace("${ORIGIN}", str(f.parent)).replace("$ORIGIN", str(f.parent)))
            for paths in re.findall(r"\(R(?:UN)?PATH\).*?\[(.*?)\]", dynamic)
            for d in paths.split(":")
            if d
        ]
        for lib in re.findall(r"\(NEEDED\).*?\[(.*?)\]", dynamic):
            pkg = owner(lib, dirs)
            print(f"{f}: {lib} -> {pkg}")
            if pkg not in allowed:
                failures.append(f"{f}: {lib} unresolved or undeclared ({pkg})")
    if previous:
        for lib in sorted(candidates(files) - candidates(elfs(previous.rglob("*")))):
            pkg = owner(lib, [f.parent for f in files])
            print(
                f"::warning::new dlopen candidate {lib}: owner={pkg}, in closure={pkg in allowed}"
            )
    if failures:
        raise RuntimeError("\n".join(failures))


def reap_children():
    # D-Bus can exit before Electron flushes its profile or reaps its helpers.
    deadline = time.monotonic() + 3
    while True:
        try:
            pid, _ = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return
        if not pid:
            if time.monotonic() >= deadline:
                for child in Path("/proc/thread-self/children").read_text().split():
                    with contextlib.suppress(ProcessLookupError):
                        os.kill(int(child), signal.SIGKILL)
            time.sleep(0.05)


def launch(r, out):
    # Linux PR_SET_CHILD_SUBREAPER keeps orphaned GUI processes under our supervision.
    if ctypes.CDLL(None).prctl(36, 1, 0, 0, 0):
        raise RuntimeError("Cannot supervise launch descendants")
    with tempfile.TemporaryDirectory() as home, (out / "launch.log").open("w") as log:
        display = str(100 + os.getpid() % 900)
        env = {
            **r["env"],
            "PATH": "/usr/bin:/bin",
            "HOME": home,
            "XDG_RUNTIME_DIR": home,
            "DISPLAY": f":{display}",
            "LIBGL_ALWAYS_SOFTWARE": "1",
            "GALLIUM_DRIVER": "llvmpipe",
        }
        icds = list(Path("/usr/share/vulkan/icd.d").glob("lvp*.json"))
        if icds:
            env["VK_DRIVER_FILES"] = str(icds[0])

        def start(args):
            return sp.Popen(
                args, env=env, cwd=home, stdout=log, stderr=sp.STDOUT, start_new_session=True
            )

        x = start(
            [
                "Xvfb",
                env["DISPLAY"],
                "-noreset",
                "-screen",
                "0",
                "1280x800x24",
                "-nolisten",
                "tcp",
                "-fbdir",
                home,
            ]
        )
        processes = [x]
        try:
            begin = time.monotonic()

            def check():
                if x.poll() is not None or time.monotonic() - begin >= r["timeout"]:
                    raise RuntimeError("display failed or launch timed out")
                time.sleep(0.2)

            while not Path(f"/tmp/.X11-unix/X{display}").exists():
                check()
            app = start(["dbus-run-session", "--", *r["command"]])
            processes.append(app)
            started = time.monotonic()
            visible = None
            while True:
                check()
                code = app.poll()
                output = (out / "launch.log").read_text(errors="replace")
                if re.search(
                    "error while loading shared libraries|symbol lookup error|"
                    "cannot open shared object file",
                    output,
                ):
                    raise RuntimeError("dynamic loader error")
                if code is not None:
                    if code == 0 and "output" in r and re.search(r["output"], output):
                        return
                    raise RuntimeError(f"unexpected exit {code}")
                if "survive" in r and time.monotonic() - started >= r["survive"]:
                    return
                if "window" in r:
                    found = sp.run(
                        ["xdotool", "search", "--onlyvisible", "--name", "--class", r["window"]],
                        check=False,
                        env=env,
                        stdout=sp.DEVNULL,
                        stderr=log,
                        timeout=3,
                    )
                    if found.returncode:
                        visible = None
                    elif visible is None:
                        visible = time.monotonic()
                    elif time.monotonic() - visible >= 5:
                        return
        finally:
            frame = Path(home) / "Xvfb_screen0"
            try:
                shutil.copyfile(frame, out / "screen.xwd")
            finally:
                stop(processes)


def stop(processes):
    for p in reversed(processes):
        try:
            os.killpg(p.pid, signal.SIGTERM)
            p.wait(timeout=3)
        except sp.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            p.wait()
        except ProcessLookupError:
            pass
    reap_children()


def run(path, out):
    import pwd

    from overlay_tools.core.ebuilds import find_ebuilds, parse_ebuild_filename, select_latest_ebuild
    from overlay_tools.core.versions import compare_versions

    atom = str(path.parent)
    recipe = recipes(Path("metadata/runtime.json"))[atom]
    if "exempt" in recipe:
        print(recipe["exempt"])
        return
    cpv = f"{path.parts[0]}/{path.stem}"
    exact = f"={cpv}::turbo-overlay"
    for directory, value in (("package.accept_keywords", "~amd64"), ("package.license", "*")):
        folder = Path("/etc/portage") / directory
        folder.mkdir(exist_ok=True)
        (folder / "runtime").write_text(f"{atom}::turbo-overlay {value}\n")
    sp.run(
        ["emerge", "--oneshot", "--getbinpkg", "--quiet-build", "--usepkg-exclude", atom, exact],
        check=True,
    )
    version = parse_ebuild_filename(path).pv
    older = select_latest_ebuild(
        [e for e in find_ebuilds(path.parent) if compare_versions(e.pv, version) < 0]
    )
    previous = None
    if older:
        tmp = sp.check_output(["portageq", "envvar", "PORTAGE_TMPDIR"], text=True).strip()
        image = Path(tmp) / "portage" / path.parts[0] / older.path.stem / "image"
        if (
            sp.run(["ebuild", older.path.absolute(), "clean", "install"], check=False).returncode
            or not image.is_dir()
        ):
            print(f"::warning::No dlopen baseline for {older.path}")
        else:
            previous = image
    audit(cpv, previous)
    if "install_only" in recipe:
        print(recipe["install_only"])
        return
    print(recipe)
    user = pwd.getpwnam("nobody")
    os.chown(out, user.pw_uid, user.pw_gid)
    os.setgroups([])
    os.setgid(user.pw_gid)
    os.setuid(user.pw_uid)
    launch(recipe, out)


if __name__ == "__main__":
    run(Path(sys.argv[1]), Path(sys.argv[2]))
