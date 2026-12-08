# Match Maker

RT, June 2026

Match Maker finds correspondences between brain surfaces, and chains matches
into *trajectories* that follow a surface through development. It works on triangle meshes with spherical
topology. A match is computed on the spheres: each native mesh is parametrised to a sphere, landmarks drawn
on the flattened spheres give an initial alignment, and an optimiser refines it.

Match Maker is a local Python server (Flask) that serves its own browser interface. There is also a
command-line interface for matching and for building trajectories.

# Installation

Tested on macOS (Apple Silicon) with Python 3.12 and Node.js.

**Requirements:** `git`, [conda/miniforge](https://github.com/conda-forge/miniforge) (or any Python 3.12 or
newer) and [Node.js](https://nodejs.org) (`node` must be on the PATH, it runs the landmark morph). An internet
connection is needed in the browser: Three.js and Paper.js are loaded from CDNs.

```bash
git clone https://github.com/neuroanatomy/matchmaker.git MatchMaker
cd MatchMaker

conda create -n matchmaker python=3.12 -y
conda activate matchmaker
pip install -e .
```

Keep the install editable (`-e`): the server finds the interface in `frontend/` next to the package.

Everything else ships in the repository as Python, with no precompiled binaries. The Python dependencies
(`flask`, `numpy`, `scipy`, `libigl`, `quadrants`) are declared in `pyproject.toml`.

# Run

```bash
cd ~/some/folder/with/your/data   # the folder the file browser opens in
conda activate matchmaker
matchmaker                         # starts the server and opens the hosted UI (GitHub Pages) in the browser
matchmaker --local                 # same, but opens the UI served by the local server
```

`matchmaker` uses the first free port in 5000–5010 and opens `http://localhost:<port>`. Environment variables:
`MATCHMAKER_PORT=5001` fixes the port, `MATCHMAKER_ROOT=/path/to/data` sets the starting folder. Stop it with
Ctrl-C. The first start takes several seconds (imports). `curl localhost:5000/health` tells whether it is up.

## Try it with the test data

`tests/data/` has three small ferret meshes (`p0`, `p4`, `p8` = postnatal day 0, 4 and 8), see
`tests/data/README.md`:

- `tests/data/meshes/`: raw meshes only. Load them in the app and run the whole chain yourself.
- `tests/data/project/`: a ready-made project (spheres, maps, landmarks and two matches). Build a trajectory
  right away:

```bash
matchmaker-trajectory tests/data/project p8 p4 p0 --out-dir /tmp/traj
```

The Load step also has quick-load buttons for the three test meshes; they resolve when `matchmaker` is
launched from the repository root.

# Using the app

The interface is a five-step wizard:

1. **Load**: add meshes (file browser, or a whole project). Companion files (sphere, curvature, sulcal depth,
   landmarks, rotation) next to a mesh, or in its project, are picked up automatically.
2. **Preprocess**: *Spherize* computes the sphere of a mesh (spherical parametrisation, smoothing, uniform
   vertex density). *Compute maps* computes the mean curvature and sulcal depth.
3. **Align**: draw named landmarks on the flattened sphere (azimuthal-equidistant map), freehand (*Draw*,
   Bézier curves) or as polylines (*Line*: click each point, then double-click, Enter or Esc), and
   rotate the sphere. Curves with the same name in two subjects are matched. Saves `sulci.json` and
   `rotation.txt`.
4. **Match**: pick a reference and a moving subject. First a landmark-guided morph gives an initial guess, then
   an optimiser (Laplacian eigenvectors + L-BFGS-B, analytic gradient) refines it, in seconds. Existing matches
   are listed and can be reloaded or deleted.
5. **Trajectory**: order a sequence of subjects (oldest first), build the trajectory from the matches between
   neighbours and play it with a frame scrubber.

Landmarks are only a guide for the initial guess: the optimiser is free to move away from them.

## Projects

A project is a folder with a fixed layout. The app offers to create one the first time it has something to
write. Raw inputs stay untouched and everything derived is kept apart:

```
<project>/
  project.json
  data/raw/meshes/{id}/mesh.ply, origin.json
  data/derived/annotations/{id}/   sphere.ply  sulc.txt.gz  curv.txt.gz  rotation.txt  sulci.json
  data/derived/matches/            {mov}_as_{ref}/   morph.sphere.ply  surf.0.ply  surf.0.sphere.ply  params.json …
  data/derived/trajectories/       {ids}/trajectory/{0,2,4,…}.ply  params.json
```

# Command line

| Command | Does |
|---|---|
| `matchmaker` | start the server and open the interface |
| `matchmaker-match REF_PLY MOV_PLY --out-dir DIR` | morph + match two meshes (companion files are discovered next to the meshes or in their project); `--w-bar`, `--k`, `--nsteps`, … |
| `matchmaker-trajectory PROJECT OLDEST … YOUNGEST` | build a trajectory from existing matches; `--mode raw\|smooth\|joint`, `--no-untangle`, `--out-dir` |
| `matchmaker-sulci-to-lines`, `matchmaker-lines-to-sulci` | convert landmarks to and from model-browser polylines (`matchmaker/helpers/sulci_lines.py`) |
| `matchmaker-remesh SRC OUT N` | resample a native/sphere pair to N vertices; needs GraphiteThree's `vorpalite` (`VORPALITE_DIR` or `--vorpalite`) |

Every command has `--help`.

# Fold-free maps

A spherical map can contain folded triangles, which makes it not one-to-one. Match Maker removes them using the method of [Garanzha et al. 2021](https://doi.org/10.1145/3450626.3459847):

- the morph is untangled (`run_morph(untangle=True)`);
- matching adds a fold barrier to the energy (`--w-bar`, default 0.1; `--w-bar 0` gives the original energy);
- trajectory chains are untangled at every stage (`--no-untangle` to turn off);
- the *joint* trajectory mode optimises all frames together from the untangled chain.

The method is the regularised-determinant barrier adapted to the sphere;
see the docstrings of `matchmaker/untangle.py` and `matchmaker/trajectory_joint.py`.

# Tests

```bash
pip install pytest
python -m pytest tests/              # Python tests, self-contained (data in tests/data)
cd tests && npm install && npm test  # browser tests (Puppeteer, needs Chromium, see tests/e2e.js)
```

The browser tests work on a temporary copy of `tests/data`. Set `MATCHMAKER_CONDA_ENV` if your environment
is not called `mm312`.

# Credits

The spherical parametrisation follows Toro & Burnod (2003), *NeuroImage*. The code consolidates earlier
tools by the same author: `meshparam`, `meshgeometry`, `matchmesh`, `homogeneous`, `stereographic`
(landmark drawing and morph), `universal polar stereographic` and `trajectoryviewer`.
