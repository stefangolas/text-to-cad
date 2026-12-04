"""Build a text-to-cad part script on the look / truck123d kernel instead of OCCT.

usage:
    python look/run.py PART.py [--entry NAME] [--glb OUT.glb] [--png OUT.png]
                       [--surface-tol MM]

Prints one JSON line: ok, build and export seconds, volume, faces, or the
error and the first frame outside the drop-in. Exit status is 0 on success.

Environment:
    LOOK_ROOT   a checkout of https://github.com/stefangolas/look
                (default: a `look` directory next to this repository)
    LOOK_PYEXT  the directory holding the built `truck123d` extension
                (default: already importable)
    LOOK_EXE    the `look` renderer used by --png (default: `look` on PATH,
                then LOOK_ROOT/target/release/look)
"""
import argparse
import importlib.abc
import importlib.machinery
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
import traceback
import types

HERE = os.path.dirname(os.path.abspath(__file__))
LOOK_ROOT = os.environ.get(
    "LOOK_ROOT", os.path.join(os.path.dirname(os.path.dirname(HERE)), "look")
)


def parse_args():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("part", help="a part script, e.g. models/examples/src/circular_flange.py")
    p.add_argument("--entry", help="the function to call (default: the script's name)")
    p.add_argument("--glb", help="write a colored GLB here")
    p.add_argument("--png", help="render an iso view with look (implies a GLB)")
    p.add_argument("--surface-tol", type=float, default=None,
                   help="end-to-end surface accuracy budget for the GLB, model units")
    return p.parse_args()


def install_kernel():
    """Answer `import build123d` with the look drop-in on the truck engine."""
    if os.environ.get("LOOK_PYEXT"):
        sys.path.insert(0, os.environ["LOOK_PYEXT"])
    door_dir = os.path.join(LOOK_ROOT, "corpus", "ttc")
    if not os.path.exists(os.path.join(door_dir, "door.py")):
        sys.exit(f"look checkout not found at {LOOK_ROOT}; set LOOK_ROOT")
    sys.path.insert(0, door_dir)
    import door

    door.ENGINE = "truck"
    door._REALIZE = True
    sys.modules["build123d"] = door.install_truck_alias()
    sys.meta_path.insert(0, _StubFinder())
    sys.meta_path.insert(0, _SoundnessFinder(door._Shape))
    return door


# Upstream soundness helpers walk OCC topology (`TopExp`, `BRep_Tool`) and run
# `BRepAlgoAPI_Check` on `shape.wrapped`. A look shape has no OCC topology:
# its `wrapped` is a box built from the certified bounds, so those walks are
# vacuous at best. Under OCP < 8 they fail to import `OCP.collections`, catch
# the error and call every shape unsound, which makes `fuse_all` silently drop
# operands. For a look shape the helpers below answer from the kernel instead:
# `is_valid` is the realization's constructive certificate (a body whose
# shells failed to close is refused at assembly, never certified), and every
# solid must enclose positive volume. Any other shape runs upstream's check.
_SOUNDNESS_HELPERS = {
    "castings": ("is_sound", "_is_closed"),  # w16, radial
    "geo": ("sound",),                       # w16, radial
    "mvt_chrono": ("_bop_clean",),           # moonwatch
}


def _look_sound(shape):
    valid = shape.is_valid
    if callable(valid):
        valid = valid()
    if not valid:
        return False
    solids = shape.solids()
    return bool(solids) and all(s.volume > 1e-9 for s in solids)


def _answer_look_shapes(fn, look_type):
    def check(shape, *args, **kwargs):
        if isinstance(shape, look_type):
            try:
                return _look_sound(shape)
            except Exception:  # noqa: BLE001 - upstream's contract: unsound, never raise
                return False
        return fn(shape, *args, **kwargs)

    check.__wrapped__ = fn
    return check


# `geo.cut_fuzzy` / `common_fuzzy` (w16, radial) drive OCC's BRepAlgoAPI with a
# fuzzy value. For look shapes they run the kernel's exact boolean, the same
# answer `fuse(..., tol=)` gives: the kernel decides near-coincidence by its own
# graded rules rather than a caller's fuzz, and the request is kept on the
# result as `requested_fuzzy`.
_FUZZY_BOOLEANS = {"cut_fuzzy": "cut", "common_fuzzy": "intersect"}


def _exact_for_look_shapes(fn, method, look_type):
    def boolean(shape, tools, fuzzy=1e-3, *args, **kwargs):
        if not isinstance(shape, look_type):
            return fn(shape, tools, fuzzy, *args, **kwargs)
        result = getattr(shape, method)(*tools)
        result.requested_fuzzy = float(fuzzy)
        solids = result.solids()
        return solids[0] if len(solids) == 1 else result

    boolean.__wrapped__ = fn
    return boolean


class _SoundnessFinder(importlib.abc.MetaPathFinder):
    """Loads upstream modules unchanged, then routes their OCC-only soundness
    helpers through the kernel for look shapes."""

    def __init__(self, look_type):
        self.look_type = look_type

    def find_spec(self, name, path, target=None):
        helpers = _SOUNDNESS_HELPERS.get(name.rsplit(".", 1)[-1])
        if helpers is None:
            return None
        spec = importlib.machinery.PathFinder.find_spec(name, path)
        if spec is None or spec.loader is None:
            return spec
        inner, look_type = spec.loader, self.look_type

        class Loader(importlib.abc.Loader):
            def create_module(self, spec):
                return inner.create_module(spec)

            def exec_module(self, module):
                inner.exec_module(module)
                for attr in helpers:
                    fn = getattr(module, attr, None)
                    if callable(fn):
                        setattr(module, attr, _answer_look_shapes(fn, look_type))
                if spec.name.rsplit(".", 1)[-1] == "geo":
                    for attr, method in _FUZZY_BOOLEANS.items():
                        fn = getattr(module, attr, None)
                        if callable(fn):
                            setattr(module, attr, _exact_for_look_shapes(fn, method, look_type))

        spec.loader = Loader()
        return spec


def _passthrough(*a, **k):
    if len(a) == 1 and callable(a[0]) and not k:
        return a[0]
    return lambda fn: fn


class _Any:
    """Stands in for text-to-cad's viewer, material and export helpers, which
    carry no geometry."""

    def __init__(self, *a, **k):
        pass

    def __getattr__(self, name):
        return _Any()

    def __call__(self, *a, **k):
        if len(a) == 1 and callable(a[0]) and not k:
            return a[0]
        return _Any()

    def __iter__(self):
        return iter(())


_STUB_ROOTS = ("cad", "bd_materials", "threejs_materials")


class _StubFinder(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def find_spec(self, name, path, target=None):
        if name.split(".")[0] in _STUB_ROOTS and name not in sys.modules:
            return importlib.machinery.ModuleSpec(name, self, is_package=True)
        return None

    def create_module(self, spec):
        m = types.ModuleType(spec.name)
        m.__path__ = []
        m.__getattr__ = lambda attr: _passthrough if attr in ("model", "memo") else _Any()
        return m

    def exec_module(self, module):
        pass


def load_entry(part_py, entry):
    src = os.path.dirname(os.path.abspath(part_py))
    sys.path.insert(0, src)
    stem = os.path.splitext(os.path.basename(part_py))[0]
    spec = importlib.util.spec_from_file_location(stem, part_py)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[stem] = mod
    spec.loader.exec_module(mod)
    fn = getattr(mod, entry or stem, None)
    if fn is None:
        fns = [v for k, v in vars(mod).items()
               if callable(v) and getattr(v, "__module__", None) == stem and not k.startswith("_")]
        if not fns:
            raise LookupError(f"no entry function in {part_py}; pass --entry")
        fn = fns[-1]
    return fn


def look_exe():
    if os.environ.get("LOOK_EXE"):
        return os.environ["LOOK_EXE"]
    on_path = shutil.which("look")
    if on_path:
        return on_path
    name = "look.exe" if os.name == "nt" else "look"
    return os.path.join(LOOK_ROOT, "target", "release", name)


def main():
    args = parse_args()
    row = {"part": args.part, "ok": False}
    t0 = time.time()
    try:
        door = install_kernel()
        shape = load_entry(args.part, args.entry)()
        if isinstance(shape, (list, tuple)):
            shape = sys.modules["build123d"].Compound(children=list(shape))
        row["build_s"] = round(time.time() - t0, 3)
        facts = json.loads(door._T123D.bd_realize_facts(json.dumps(door._kernel_node(shape._node()))))
        row.update(volume=facts.get("volume"), faces=facts.get("faces"),
                   valid=facts.get("valid"), members=facts.get("member_count"))
        glb = args.glb or (os.path.splitext(args.png)[0] + ".glb" if args.png else None)
        if glb:
            t1 = time.time()
            door._truck_export_glb(shape, glb, surface_tol=args.surface_tol)
            row.update(glb=glb, export_s=round(time.time() - t1, 3))
        if args.png:
            out = subprocess.run(
                [look_exe(), glb, "--view", "iso", "--material-mode", "source",
                 "--antialias", "--up-axis", "z", "--output", args.png, "--json"],
                capture_output=True, text=True,
            )
            if out.returncode:
                raise RuntimeError(f"look render failed: {out.stdout[-400:]}{out.stderr[-400:]}")
            row["png"] = args.png
        row["ok"] = True
    except BaseException as exc:  # noqa: BLE001 - one JSON verdict per part
        tb = traceback.extract_tb(exc.__traceback__)
        row["error"] = f"{type(exc).__name__}: {str(exc)[:300]}"
        row["site"] = next((f"{os.path.basename(f.filename)}:{f.lineno}" for f in reversed(tb)
                            if not f.filename.endswith(("door.py", "run.py"))), "")
    row["seconds"] = round(time.time() - t0, 3)
    print(json.dumps(row))
    return 0 if row["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
