# Test data

Three low-resolution ferret pial surfaces from a developmental series, segmented from T2 MRI. The subject
names are the postnatal day (`p0` = day 0, the youngest, to `p8` = day 8, the oldest).

| Subject | Age | Vertices |
|---|---|---|
| `p8` | postnatal day 8 | 5 283 |
| `p4` | day 4 | 3 168 |
| `p0` | day 0 | 2 318 |

Two use cases:

## `meshes/` — raw meshes only
`p8.ply`, `p4.ply`, `p0.ply`. Nothing else: MatchMaker has to make the spheres, the curvature
and sulcal-depth maps and (by hand, in the Align step) the annotations. Starting point for testing the
whole processing chain (spherize, compute maps, ...).

## `project/` — a ready-made MatchMaker project
The same three meshes plus everything derived from them, in the project layout:

```
project/project.json
project/data/raw/meshes/{id}/mesh.ply, origin.json
project/data/derived/annotations/{id}/   sphere.ply  sulc.txt.gz  curv.txt.gz  rotation.txt  sulci.json
project/data/derived/matches/            p4_as_p8   p0_as_p4      (names: {mov}_as_{ref})
```

The two matches chain the series in developmental order (P8 -> P4 -> P0), so a trajectory can be built
straight away:

    matchmaker-trajectory tests/data/project p8 p4 p0 [--mode joint]

The matches were made with the default fold barrier (`w_bar` 0.1), so their chain has no folded triangles.
Trajectories are outputs and are not stored.

Tests must not write into this folder: the Python tests write to `tmp_path`, and `tests/e2e.js` works on a
temporary copy.

## Regenerating
After an intended change to the algorithm, recreate the matches with
`matchmaker-match tests/data/project/data/raw/meshes/p8/mesh.ply tests/data/project/data/raw/meshes/p4/mesh.ply`
(and `p4` / `p0`), delete the generated `ref/` and `mov/` folders (they hold absolute symlinks) and
make the paths in each `params.json` relative. Refresh the golden frame used by
`test_trajectory.py::test_trajectory_golden_frame0` (`tests/fixtures/trajectory_golden_frame0.npy`, frame 0 of
`run_trajectory(project, ["p4", "p0"])`).
