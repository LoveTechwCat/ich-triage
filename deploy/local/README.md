# Local dev stack

## Purpose

One Docker Compose file that runs the whole system on a single machine, for development and demos: PACS, gateway, AI worker, MONAI Label (CPU or a local GPU), triage API and the simulators in [`tools`](../../tools).

## Status

Not started. Today the closest thing is the "Local test on one machine" section of [`deploy/staging/README.md`](../staging/README.md).

## Next steps

- Reuse the staging images with one shared network and published ports on localhost.
- Document the 3D Slicer setup on Windows against this stack, including WSL2 networking for MONAI Label. Slicer installation and the ICH Triage dev launcher are in [`services/slicer-ich-triage`](../../services/slicer-ich-triage).
