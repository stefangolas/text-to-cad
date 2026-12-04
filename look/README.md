# Running text-to-cad models on look

This fork runs text-to-cad's build123d part scripts on [look](https://github.com/stefangolas/look)'s constructive kernel, `truck123d`, instead of OpenCASCADE, and renders them with the native `look` renderer. Upstream scripts run unmodified: `import build123d` is answered by look's build123d drop-in (`corpus/ttc/door.py`). Only the viewer, material and export helpers (`cad`, `bd_materials`, `threejs_materials`) are stubbed, since they carry no geometry.

## Setup

1. Clone look next to this repository and build its renderer and Python extension:

   ```console
   git clone https://github.com/stefangolas/look.git ../look
   cd ../look
   cargo build --release --locked                 # the look renderer
   cargo build --release --locked -p truck123d    # the kernel extension
   mkdir -p pyext && cp target/release/truck123d.dll pyext/truck123d.pyd   # libtruck123d.so -> truck123d.so on Linux
   ```

2. Point the runner at it. These are the defaults when look sits next to this repository:

   ```console
   export LOOK_ROOT=../look
   export LOOK_PYEXT=../look/pyext
   export LOOK_EXE=../look/target/release/look      # optional; `look` on PATH also works
   ```

## Build and render a part

```console
python look/run.py models/examples/src/circular_flange.py --png flange.png
python look/run.py models/examples/src/centrifugal_impeller.py --glb impeller.glb --surface-tol 0.01
```

Each run prints one JSON line with `ok`, build and export seconds, the kernel's volume, face count and validity, or the error and the first script frame that raised it. The exit status is 0 on success. `--entry NAME` picks the function when it isn't named after the file.

## Soundness checks

Some upstream helpers check soundness by walking OCC topology: `castings.is_sound` and `_is_closed`, `geo.sound` (w16, radial) and `mvt_chrono._bop_clean` (moonwatch). A look shape has no OCC topology, so for a look shape `run.py` answers these from the kernel instead: the realization's constructive certificate (`is_valid`; a body whose shells do not close is refused at assembly, not certified) and positive volume for every solid. Other shapes still run upstream's check. Without this, the helpers fail on OCP 7's missing `OCP.collections`, call every shape unsound, and `fuse_all` silently drops operands.

| Part | Build | Volume (mm³) | Faces |
|---|---:|---:|---:|
| `examples/circular_flange` | 3.0 s | 41,500.44 | 34 |
| `examples/centrifugal_impeller` | 19.2 s | 67,120.07 | 259 |
| `examples/gusset_plate` | 0.43 s | 20,108.71 | 18 |

These are single runs on a quick (development) extension build. Use a release build for timings you intend to compare.

## Things to know

- **Silent fallbacks in upstream helpers.** `lib.part_common.safe_fillet` and `safe_chamfer` catch any exception and return the part unchanged. When the kernel refuses a fillet, the part builds without it. `circular_flange` currently builds without its 1.5 mm edge fillets: its volume is exactly the unfilleted 41,500.44 mm³. Check the volume, or call `bd.fillet` directly to see the refusal.
- **Refusals are typed.** The kernel never falls back to OCCT. A shape it can't build raises `truck123d.Refused` with a code and payload. See look's [docs/REFUSALS.md](https://github.com/stefangolas/look/blob/main/docs/REFUSALS.md).
- **Viewer integration.** `cad`'s viewer, STEP/3MF export and manufacturing checks still need OCCT. This runner covers construction, GLB export and `look` rendering only.

Writing new scripts for the kernel, including look-only operations such as variable-radius fillets, is covered in look's README under "Writing your own `build123d` scripts for `truck123d`".
