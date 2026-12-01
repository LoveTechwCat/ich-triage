# QIDO-RS fixtures

`qido_studies_one.json` is the body of a `GET {root}/studies?limit=1` answer with one study. It is synthetic: every value is made up, and the UID is a random `2.25.` UID. No patient data.

Its shape follows:

| Part | Source |
|---|---|
| JSON array of objects, keys are 8-digit tags, each with `vr` and `Value` | DICOM PS3.18 Annex F (DICOM JSON model) |
| Study attributes returned by a study search | DICOM PS3.18, Search Transaction (QIDO-RS) |
| 200 with a JSON array, 204 No Content when nothing matches, 406 without an acceptable media type | dcm4chee-arc-light 5.35.2, `dcm4chee-arc-qido/.../QidoRS.java` (the PACS version in staging) |

Replace it with a capture from the staging PACS once one is available, after checking it holds test data only.
