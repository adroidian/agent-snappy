# First Rain

An independent, original second Agent Snappy recipe: a single-color circular
pendant with three overlapping, pointed raindrop outlines and a quiet ripple
frame. The rings merge where they cross. The seed makes small, repeatable
changes to their lean; it is not lettering, a URL, or an embedded personal name.

## Geometry and finish

- Default diameter **34 mm**; supported range **24–60 mm**.
- Continuous planar back at **Z=0**, with no back engraving or recesses. The only
  opening is the functional jewelry bore. Place this back directly on a suitable
  holographic transfer build plate; the raised artwork faces up. A physical print
  is still needed to verify transfer, adhesion and material compatibility.
- **1.8 mm** solid substrate; intersecting **1.6 mm** wide raised drop strokes,
  rising **0.8 mm** with sloped shoulders and broad crowns. A **0.4 mm** raised
  perimeter ripple frames the composition. Overall thickness **2.6 mm**.
- **3.2 mm** vertical through-hole, with center 4.5 mm below the top edge and a
  nominal **2.9 mm** outside web. Hole size stays constant as diameter changes.
  Intended for a small jewelry jump ring, not safety-critical loads; actual
  clearance, ring fit and strength need physical checks.
- One fused solid, one material, no floating accents, enclosed voids or separate
  backing. Relief grows vertically from the substrate; no designed overhangs or
  support structures. Faceted circular boundaries approximate the stated radii.

This is a design generator only. It does not render, slice, contact hardware,
install dependencies, or claim a physically qualified print profile.

## Python API

Use **Python 3.11** and the already pinned First Snow environment. Runtime imports
are standard-library modules, `numpy==2.4.2` and `trimesh==4.11.2`; topology checks
also use the already pinned `scipy==1.17.1`. No extra geometry/boolean backend,
Node, font, network service or additional dependency is required.

From the toolkit root:

```python
from pathlib import Path
from recipes.first_rain.generate import build

job = build(Path('../rain-design'), seed='Rain', diameter=34)
# Creates a NEW output directory containing only pendant.stl.
# job is a JSON-serializable dict, not a JSON string.
```

The output path must not already exist; nothing is overwritten. Input validation
happens before directory creation. Parents may be created. On an export or reload
failure the output may remain for diagnosis; choose a new path before retrying.
The returned manifest contains STL checksum, dimensions, bounds, volume and
validation results. The caller owns saving any manifest, previews or CLI wrappers.
Only a seed digest is returned; seed text is never used as a filename.

The implementation constructs one closed annular mesh around the jewelry bore,
with the drop/ripple relief as a continuous height field. Shared vertices fuse
all intersections without boolean unions or overlapping shells. It reloads the
actual exported STL and refuses non-watertight, inconsistently wound, disconnected
or non-positive geometry. A genus-one topology verifies one through-opening.

## Regression tests

From the toolkit root, in the prepared First Snow environment:

```sh
PYTHONDONTWRITEBYTECODE=1 python recipes/first_rain/test_rain.py -v
```

Five tests generate five real STLs in temporary output directories and verify
24/34/60 mm sizes, alternate/repeated seeds, byte determinism, single closed
positive-volume solid, winding, topology, nondegenerate triangles, flat-back
area/normals, bore and outer-wall sections, relief intersections, JSON metadata,
checksums, overwrite refusal and invalid-input rejection. Network connections are
disabled during generation. Temporary artifacts are removed after the run.
No slicing, printer controls or hardware are exercised.
