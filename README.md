# Kotsudo

**Carry an animator's rig from Maya to Unreal Engine 5.6 as a working Control Rig, and measure how close it is.**

Kotsudo reads a Maya rig, describes what it does (its limbs, spines, controls,
spaces and sliders) in a manifest stored inside the FBX, and rebuilds the same
rig as a Control Rig in Unreal. It then checks the result by posing both rigs
the same way and comparing every joint.

It is also a research project. The question is: *when is a rebuilt rig still
the same rig?* The answer Kotsudo works toward is a fair, measured one: the
same control moves, the same joints, within declared tolerances.

## Where it stands (December 2026)

Tested on one character, Murakami, in three versions (a classic constraint rig
and two matrix rigs).

| What | Result on Murakami V11 |
|---|---|
| Modules rebuilt | 31 (FK chains, IK/FK limbs, ribbons, a spline spine) |
| Pose check | 31/31 modules within tier T1 |
| Build time in Unreal | about 4.5 minutes |
| Animation retake check | within T1 (0.026 cm) |

Working today: FK chains, IK/FK limbs with switching, spline IK, ribbons,
constraints and follow spaces, space switching, offset groups driven by
sliders, custom attributes, blendshapes driven by sliders, controller shapes,
animation clips with retakes on an Animator layer inside Unreal. Written but
not yet seen running in Unreal: Rotation and Position constraints, and
materials.

The main limit: every result so far comes from one character tagged by hand.
Testing rigs not built for Kotsudo is the next step (see [ROADMAP.md](ROADMAP.md)).

## How it works

1. **Maya: tag and export.** The Kotsudo window in Maya tags joint chains as
   modules (or reads a matrix rig's setups directly), checks them, and exports
   the FBX with the manifest, the controller shapes and a set of test poses.
2. **Unreal: build.** The Kotsudo window in Unreal builds the Control Rig from
   the FBX: controls, solvers, spaces, sliders and shapes. Shared maths lives in
   one function library, `/Game/RigBuilder/Kotsudo_Functions`.
3. **Unreal: check.** The pose check replays the Maya test poses on the
   Control Rig and reports every joint's error, module by module.
4. **Animation.** Maya clips are exported with their keys; in Unreal they are
   copied onto the Control Rig as keys, with an Animator layer for retakes.

The full explanation, feature by feature with pictures, is the explainer page:
[docs/explainer/kotsudo-explained.html](Semantic_Rigging_System/docs/explainer/kotsudo-explained.html).

## Getting started

Paths below assume the repository lives at `E:\Kotsudo`; adjust them if not.

**Maya (2026).** Add a shelf button (Python):

```python
import sys, importlib
sys.path.insert(0, r"E:\Kotsudo\Semantic_Rigging_System\tools\maya")
importlib.invalidate_caches()
import kotsudo_launcher; importlib.reload(kotsudo_launcher); kotsudo_launcher.launch()
```

**Unreal (5.6).** Copy `Semantic_Rigging_System/tools/unreal/init_unreal.py`
into the project's `Content/Python/` folder. At editor start it adds a
**Kotsudo** toolbar button that opens the Kotsudo window. Each step in the
window runs one of the `run_*.py` scripts, which also work on their own
(File > Execute Python Script).

## Repository map

| Folder | What is in it |
|---|---|
| `Semantic_Rigging_System/tools/maya/` | Maya side: the Kotsudo window, the exporter, setup reader, test poses, clip export |
| `Semantic_Rigging_System/rig_builder/` | Unreal side: the builder, modules, pose check, animation import |
| `Semantic_Rigging_System/tools/unreal/` | The Kotsudo window in Unreal and its startup script |
| `Semantic_Rigging_System/run_*.py` | One script per Unreal step (build, pose check, animation export and keys) |
| `Semantic_Rigging_System/tests/` | Offline tests (plain Python) and Maya tests (run with `mayapy`) |
| `Semantic_Rigging_System/docs/` | Explainer page, course page, and the engineering notes below |
| `Semantic_Rigging_System/schema/` | JSON schema of the manifest |
| `Semantic_Rigging_System/archive/` | Retired retake methods, kept for reference |
| `software_linking_tools/` | Send code from VS Code to Maya, and debug Maya with debugpy |
| `maya-stubs/` | Type stubs for Maya's Python modules (editor help only) |

## Docs

| Doc | About |
|---|---|
| [kotsudo-explained.html](Semantic_Rigging_System/docs/explainer/kotsudo-explained.html) | Every feature: what it is in Maya, the challenges, the solution, the proof, the limits |
| [kotsudo-rig-course.html](Semantic_Rigging_System/docs/course/kotsudo-rig-course.html) | A course on the matrix setups in Maya and Unreal (chapters 1–2 so far) |
| [pose-check.md](Semantic_Rigging_System/docs/pose-check.md) | How the pose check measures a rebuilt rig |
| [animation-export.md](Semantic_Rigging_System/docs/animation-export.md) | Animation export and retakes |
| [setup-rig-v010-support.md](Semantic_Rigging_System/docs/setup-rig-v010-support.md) | Matrix rigs whose setups describe themselves |
| [controller-export.md](Semantic_Rigging_System/docs/controller-export.md) | Controllers, shapes and attributes |
| [performance.md](Semantic_Rigging_System/docs/performance.md) | Build and export speed, memory, shared functions |
| [module-contract.md](Semantic_Rigging_System/docs/module-contract.md), [naming-conventions.md](Semantic_Rigging_System/docs/naming-conventions.md) | Module interface and names |
| [murakami-rig-explained.md](Semantic_Rigging_System/docs/murakami-rig-explained.md) | The Murakami test rig ([simple](Semantic_Rigging_System/docs/murakami-rig-explained-simple.md), [français](Semantic_Rigging_System/docs/murakami-rig-explique.fr.md)) |
| [handoff.md](Semantic_Rigging_System/docs/handoff.md) | Last verified state and the next step |

## Tests

```powershell
py Semantic_Rigging_System/tests/offline_blendshapes_test.py
py Semantic_Rigging_System/tests/offline_driven_groups_test.py
py Semantic_Rigging_System/tests/offline_materials_test.py
```

The `maya_*_test.py` files run with Maya's Python, for example
`"C:/Program Files/Autodesk/Maya2026/bin/mayapy.exe" Semantic_Rigging_System/tests/maya_space_switch_test.py`.
In Unreal, the pose check runs after every build.

## Developer workflow (optional)

To send the open file from VS Code to Maya: run
`software_linking_tools/maya_link_startup.py` once in Maya's Script Editor
(it opens a commandPort on `127.0.0.1:7002` and a debugpy server on `5678`),
then use the VS Code task **Send current file to Maya**, or:

```powershell
.\software_linking_tools\send_to_maya.ps1 .\path\to\script.py
```

To debug, attach VS Code with **Attach to Maya (debugpy 5678)**.

## License

- Code: PolyForm Noncommercial License 1.0.0 (see `LICENSE`). Noncommercial use
  is allowed; commercial use needs permission.
- Documentation and media: CC BY-NC 4.0 (see `LICENSE-DOCS`).

For commercial licensing, open an issue on GitHub.
