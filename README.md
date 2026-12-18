# kpex-plugin-palace

[Palace](https://awslabs.github.io/palace/) electrostatic decks from [KPEX](https://github.com/iic-jku/kpex) PEX25D scenes: the capacitance matrix of every net, floating conductor and the ground plane, by FEM.

## Usage

This version (`0.5.0`) requires `kpex >= 0.15.0` and
`kpex-plugin-gmsh >= 0.4.0, < 0.5`.

```bash
pip install kpex-plugin-palace
pex25d export cell.pex25d --to palace --out_dir deck
cd deck && palace -np 4 config.json
```

- **Output of the exporter:**
  - `config.json`
  - `mesh.msh` and `mesh.json`, from [kpex-plugin-gmsh](https://github.com/iic-jku/kpex-plugin-gmsh)
- **Run Palace in the deck directory:** paths in the config are relative.
- **Results:** in `postpro/`
  - `terminal-C.csv`: the Maxwell matrix
  - `terminal-Cm.csv`: mutual capacitances
  - terminal *i* is the group with tag *i* in `mesh.json`
- **In IIC-OSIC-TOOLS:** Palace is in `/foss/tools/bin`. As root, `mpirun` refuses to start, so use `palace -serial config.json`.

## Finite PCB geometry

With a compatible `Gmsh` backend, `ELECTRICAL_REFERENCE` and
`EXTERIOR GROUNDED` produce a mesh with an explicit grounded enclosure.
The scene determines the wall positions and sets `outer_boundary` to
`ground`. A conflicting `zero_charge` request, additional exterior padding
or an `OPEN` exterior fails before export.

The finite reference copper, signal nets and floating islands retain their
own matrix axes. Use `mesh.json` for terminal order and `body_names.json` for
the reference net and floating identities. Excite the signal with the return
at zero potential. A floating island needs a separate zero-charge reduction
of the matrix to determine its potential.

Use standalone export for scenes with `ELECTRICAL_REFERENCE`. Calibration
preparation rejects these scenes because the collector reconstructs the
enclosure from uniform padding and the solver controls.

## Ground openings and electrical identity

Ground openings, retained ground islands and their coatings follow the selected
`PEX25D` scene. The reference net identifies the terminal independently of the
ground profile name. Floating bodies remain separate even when their names match
connected nets; an optional `body_names.json` records disambiguated solver labels.

These features require a Gmsh backend that explicitly supports both ground cutouts
and electrical identity. An older or incomplete backend is rejected before files
are written.

Scenes requiring capacitance accounting are rejected before output. Ground
openings and electrical ownership alone do not implement exclusion masks, charge
groups or filtered capacitance results.

## Options

The mesh options of kpex-plugin-gmsh, plus:

| Option | Default | Meaning |
| --- | --- | --- |
| `order` | 1 | Polynomial order of the finite elements; 2 is about 1% more accurate with the default mesh, at about 9 times the run time |
| `outer_boundary` | `zero_charge` | Domain box: `zero_charge` (no field crosses it) or `ground` (0 V) |
| `linear_tol` | 1e-8 | Relative residual of the linear solver |
| `linear_max_iterations` | 200 | |
| `error_estimator_tolerance` | 1e-2 | Relative residual for diagnostic error estimation on a fixed mesh |

Pass them with `pex25d export --option NAME=VALUE` or `options={...}` in Python.

## Field-solver backend

The field-solver backend, registered as `palace` in `kpex.field_solvers.v1`, prepares
electrostatic cases for KPEX to run and collects their native matrices offline.
It also qualifies calibration measurements:

```bash
kpex calibrate solve --manifest patterns/manifest.json \
  --solver palace --solver-options palace-controls.pb.json \
  --jobs 1 --threads-per-job 1 --out-dir palace-run
kpex calibrate collect --manifest palace-run/manifest.json \
  --out-dir palace-collected
```

`palace-controls.pb.json` is a complete `kpex.palace.CalibrationControls` message:

```json
{
  "mesh_size_edge_um": 1,
  "mesh_size_max_um": 4,
  "mesh_scale": 1,
  "exterior_padding_um": 16,
  "polynomial_order": 1,
  "outer_boundary": "ZERO_NORMAL_FLUX",
  "linear_solver_tolerance": 1e-8,
  "linear_solver_max_iterations": 200,
  "error_estimator_tolerance": 1e-2
}
```

- `--solver-exe PATH` selects a particular Palace executable
- `mesh_scale` multiplies both initial mesh lengths, retaining their ratio
- `GROUND` fixes the exterior at zero potential; `ZERO_NORMAL_FLUX` prevents flux through it
- Field-energy matrices are symmetric by construction, so their symmetry does not independently establish reciprocity
- Rectangular conductor prisms also receive directed surface-charge measurements, normalized by each recorded excitation voltage
- Unsupported flux orientations retain energy-only data, which cannot pass qualification without surface-charge evidence
- The collector does not repair signs or average directed entries
- Each matrix has all conductors of the case, the finite ground included; calibration selects the measured submatrix
- Numerical qualification checks linear tolerance, mesh refinement and exterior padding separately
- `EXTERIOR_PADDING` varies only background padding, in micrometers; the physical scene stays identical
- `DOMAIN_MARGIN` is required separately to check physical-stack truncation

### Physical stack and exterior padding

`DOMAIN_MARGIN` / `DOMAIN_BOX` set the finite physical stack window. The numerical
box extends that window by `exterior_padding_um` on all six sides, including below
the substrate. Padding contains the scene's background dielectric, which need not
be vacuum. The default is zero; positive padding rounds upward to the scene grid.

The saved `CalibrationInput.domain` is a protobuf `ElectrostaticDomain`: it records
the fixed stack window, numerical extent, actual grid padding and background
permittivity. Collection rejects inconsistent receipts. Qualification compares
actual applied padding and rejects a padding sweep that changes the scene,
material stack, boundary condition or other numerical controls.

For example, solve one prepared manifest with `exterior_padding_um` set to `8`,
`16` and `32` in three otherwise identical control files. Use `EXTERIOR_PADDING`
for that refinement series. Changing preparation's `DOMAIN_MARGIN` instead grows
the finite substrate and dielectric slabs and answers a different question.

`GROUND` means zero potential on the numerical box. `ZERO_NORMAL_FLUX` means no
electric flux crosses that box. Neither finite box is automatically equivalent
to FasterCap's open domain; assess boundary sensitivity with the physical stack
held fixed before comparing results.

### Fixed-mesh error estimation

The exporter explicitly disables adaptive mesh refinement. Its `error_estimator_tolerance`
controls only the error-estimator solve, not the electrostatic potential solve or the
capacitance calculation. Generated calibration controls record `1e-2`; an absent field in
a complete controls message delegates to Palace's native default. Python callers can select
that behavior with `None`. Explicit tolerances must be finite and strictly between zero and one.
The tolerance remains fixed across mesh, domain and potential-solver refinement series.

This follows the fixed-mesh optimization used by
[gds2palace](https://github.com/VolkerMuehlhaus/gds2palace_ihp_sg13g2/blob/428d021ad3d685305a1eba4d541099346ece325f/workflow/gds2palace/util_simulation_setup.py#L2962-L2967).
An identical-mesh `6 × 12 µm` SKY130 overlap comparison reduced native runtime from
`224.891 s` to `101.258 s`, with byte-identical capacitance, excitation-voltage and
surface-flux CSVs. This is one measurement, not a general speed guarantee.
The reported error-indicator norm increased by `15.5%`, so this setting must not be used
unqualified to steer adaptive refinement. Calibration collection rejects adaptive input.

Run exploratory solves under a verified hard memory limit with swap disabled.
Scheduling flags do not impose a memory limit. A completed solve is not a qualified
reference, and numerical agreement alone does not establish agreement with silicon.

### Enclosing-surface charge integration

For single rectangular conductor prisms, an optional closed box in the surrounding
dielectric can measure charge away from sharp metal edges. In a charge-free
dielectric, Gauss's law gives the same enclosed free charge on either surface.
Palace integrates the electric displacement with normals directed away from the
recorded conductor center ([surface-flux definition](https://awslabs.github.io/palace/dev/guide/postprocessing/)).

Add `enclosing_surfaces` to the controls message, using solver conductor names:

```json
"enclosing_surfaces": [
  {
    "conductor_id": "A",
    "lateral_clearance_um": 0.5,
    "below_clearance_um": 0.5,
    "above_clearance_um": 0.1
  },
  {
    "conductor_id": "B",
    "lateral_clearance_um": 0.5,
    "below_clearance_um": 0.1,
    "above_clearance_um": 0.5
  }
]
```

These example clearances require enough space around each plate. They are physical
lengths and stay fixed when `mesh_scale` changes.

- Unlisted conductors, including the substrate, retain direct surface integration
- Each enclosing box must fit strictly inside the domain, avoid other conductors,
  and neither touch nor overlap another requested box
- Unsupported geometry or insufficient clearance is an error when this option is requested
- The typed input receipt records bounds, outward orientation and flux-column identities
- Collection selects the requested measurements and retains direct conductor-surface
  diagnostics in `surface-F.csv`, with their identities in the receipt
- Field-energy measurements, directed reciprocity checks and numerical budgets are unchanged

Moving the integration surface does not establish convergence. Check mesh refinement,
surface placement and domain size before accepting a study. The option does not
supply calibrated technology coefficients or make the full PDK study qualified.

## Migration

Moving from `klayout-pex-plugin-palace`? Install the renamed plugins in a fresh
environment with `kpex>=0.12.0` to avoid registering the same exporters twice.

## Requirements

- `kpex>=0.15.0,<1` (plugin API `v1` is provisional)
- `kpex-plugin-gmsh>=0.4.0,<0.5`

PCB export requires `kpex` and `kpex-plugin-gmsh` with `FINITE_REFERENCE`,
`DIELECTRIC_SLABS` and `DIELECTRIC_SLAB_FOOTPRINTS`. CI pins the matching
revisions in `.github/workflows/ci.yml`. Publish the core first and the mesh
plugin second. Before tagging this plugin, replace the sibling source overrides
with dependencies on those releases.

## Development

```bash
poetry install
poetry run pytest # runs Palace too, if it is on PATH
```

Regenerate plugin-owned messages after changing `protos/kpex/palace/calibration.proto`:

```bash
python -m pip install 'grpcio-tools>=1.81,<1.82'
python scripts/generate_protobuf.py --core-protos ../kpex/protos
```

The generated Python module is committed so an installed plugin can read saved
results without a compiler. Core's protobuf sources are used only during generation.

## Acknowledgements

This project is funded by the JKU/SAL [IWS Lab](https://research.jku.at/de/projects/jku-lit-sal-intelligent-wireless-systems-lab-iws-lab/), a collaboration of [Johannes Kepler University](https://jku.at) and [Silicon Austria Labs](https://silicon-austria-labs.com).

This project is further funded by the European project [ODE4EC-AMS](https://ode4ec.eu/projects/ams/), which has received funding from the Chips Joint Undertaking (Chips JU) under Grant Agreement No 101252962.

Funded by the European Union. Views and opinions expressed are however those of the author(s) only and do not necessarily reflect those of the European Union or the Chips Joint Undertaking. Neither the European Union nor the granting authority can be held responsible for them.

<p align="center">
  <a href="https://iic.jku.at" target="_blank">
    <img src="https://github.com/iic-jku/kpex-website/raw/main/figures/funding/iic-jku.svg" alt="Johannes Kepler University: Institute for Integrated Circuits and Quantum Computing" width="300"/>
  </a>
  &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;
  <a href="https://silicon-austria-labs.com" target="_blank">
    <img src="https://github.com/iic-jku/kpex-website/raw/main/figures/funding/silicon-austria-labs-logo.svg" alt="Silicon Austria Labs" width="300"/>
  </a>
</p>

<p align="center">
  <a href="https://ode4ec.eu/projects/ams/" target="_blank">
    <img src="https://github.com/iic-jku/kpex-website/raw/main/figures/funding/eu-cofunded.svg" alt="Co-funded by the European Union" width="300"/>
  </a>
  &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;
  <a href="https://www.chips-ju.europa.eu" target="_blank">
    <img src="https://github.com/iic-jku/kpex-website/raw/main/figures/funding/chips-ju.png" alt="Chips Joint Undertaking" width="300"/>
  </a>
</p>
