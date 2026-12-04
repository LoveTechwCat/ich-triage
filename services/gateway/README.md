# Gateway (Orthanc)

## Purpose

The only AI-side system that talks DICOM to the PACS. It receives the CT series and radiologist fixes the PACS pushes, keeps a working copy for the [AI worker](../ai-worker), de-identifies copies for research on the worker's request, and sends AI results back to the PACS.

## Architecture block

AI inference layer, VLAN 30. Runs as N+1 active-active nodes sharing one PostgreSQL index and SeaweedFS storage. Design: [gateway (D2)](https://jikei25.github.io/ich-architecture/decisions.html#d2), [Flow 2](https://jikei25.github.io/ich-architecture/index.html#flow-triage). Contract with the Clinical side: implementation plan, sections 2.1, 2.2 and 2.4.

## Interfaces

| Direction | Protocol | Content |
|---|---|---|
| In from PACS | DICOM C-STORE, port 4242, called AE `ORTHANC`, calling AE `DCM4CHEE` only | CT series (export rule `CT series to gateway`), radiologist fix SEGs (`Radiologist fix to gateway`) |
| Out to PACS | DICOM C-STORE, calling AE `ORTHANC`, called AE `AI_RESULTS`, port 11113 | AI SEG and SR only |
| AI worker | REST, port 8042, user `ai` | Change log, series, anonymize, store, send |
| Storage | PostgreSQL (index), S3 on SeaweedFS (files) | |

## Intake policy

[`orthanc.json`](orthanc.json), added to the `orthancteam/orthanc` image; the compose file adds the addresses and secrets:

- `DicomAlwaysAllowStore: false`: only a modality declared with `AllowStore` may store. The compose file declares `dcm4chee` (AE `DCM4CHEE`) as the only one; `pacs` (AE `AI_RESULTS`) may not. Both point at PACS port 11113, so no call from the gateway can reach port 11112. The calling AE is not tied to an address (`DicomCheckModalityHost` stays off, because in the one-host setup the PACS arrives through the Docker bridge): the network rules of VLAN 30 do that.
- `AcceptedTransferSyntaxes`: Implicit and Explicit VR Little Endian only (plan 2.2).
- `StableAge: 3`: a series is stable 3 s after its last instance. The AI worker uses it only when the PACS's IAN did not arrive (see the [AI worker](../ai-worker)). The PACS export rule already waits until the series has had no new instance for 10 s and then sends it in one association, so a longer wait here only adds latency; a series that still arrives late is run again (`OverwriteInstances`).
- `OverwriteInstances: true`: a series the PACS sends again replaces the copy, which makes the worker run it again.

Checked on 2026-12-02 with Orthanc 26.9.1: the JSON file and the environment settings merge, an association from AE `INTRUDER` is refused, and `DCM4CHEE` stores.

## Status

Image and intake policy here; run by [`deploy/staging/gateway`](../../deploy/staging/gateway). The Python plugins of the first staging version are replaced by the AI worker, a separate service.

## Next steps

- Second gateway node and the PostgreSQL index shared between nodes (HA is out of scope of the current plan).
