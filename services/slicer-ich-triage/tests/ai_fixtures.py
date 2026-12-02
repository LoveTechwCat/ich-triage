"""Synthetic CT, AI SEG and AI SR built to the contract, for tests. Needs highdicom (tests/requirements.txt).

Everything is made up: 4 slices of 16 x 16 pixels, random 2.25 UIDs, patient "Test^Synthetic".
"""

import numpy as np
from pydicom.dataset import Dataset, FileMetaDataset
from pydicom.sr.codedict import codes
from pydicom.sr.coding import Code
from pydicom.uid import CTImageStorage, ExplicitVRLittleEndian, generate_uid

import highdicom as hd

ML = Code("ml", "UCUM", "milliliter")
ICH_SUSPECTED = Code("ICHSUSP", "99ICH", "ICH suspected")
SLICES, SIZE = 4, 16


def ct_series():
    study, series, frame = generate_uid(), generate_uid(), generate_uid()
    slices = []
    for k in range(SLICES):
        ds = Dataset()
        ds.file_meta = FileMetaDataset()
        ds.file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
        ds.file_meta.MediaStorageSOPClassUID = CTImageStorage
        ds.SOPClassUID = CTImageStorage
        ds.SOPInstanceUID = generate_uid()
        ds.file_meta.MediaStorageSOPInstanceUID = ds.SOPInstanceUID
        ds.StudyInstanceUID, ds.SeriesInstanceUID, ds.FrameOfReferenceUID = study, series, frame
        ds.PatientID, ds.PatientName, ds.PatientBirthDate, ds.PatientSex = "TEST", "Test^Synthetic", "", ""
        ds.StudyDate, ds.StudyTime, ds.AccessionNumber, ds.StudyID = "20261201", "120000", "TEST1", "1"
        ds.ReferringPhysicianName = ""
        ds.Modality, ds.SeriesNumber, ds.InstanceNumber = "CT", 1, k + 1
        ds.Manufacturer = "test"
        ds.ImageType = ["ORIGINAL", "PRIMARY", "AXIAL"]
        ds.ImageOrientationPatient = [1, 0, 0, 0, 1, 0]
        ds.ImagePositionPatient = [0, 0, 5.0 * k]
        ds.PixelSpacing, ds.SliceThickness = [1.0, 1.0], 5.0
        ds.SamplesPerPixel, ds.PhotometricInterpretation = 1, "MONOCHROME2"
        ds.Rows = ds.Columns = SIZE
        ds.BitsAllocated = ds.BitsStored = 16
        ds.HighBit, ds.PixelRepresentation = 15, 1
        ds.RescaleIntercept, ds.RescaleSlope = 0, 1
        ds.PixelData = np.zeros((SIZE, SIZE), dtype=np.int16).tobytes()
        slices.append(ds)
    return slices


def ai_seg(ct, labels, version="v1"):
    """One segment per label, each a small block on a different slice."""
    mask = np.zeros((SLICES, SIZE, SIZE, len(labels)), dtype=np.uint8)
    for n in range(len(labels)):
        mask[n % SLICES, 4:8, 4:8, n] = 1
    algorithm = hd.AlgorithmIdentificationSequence(
        name="ich-segmentation", version=version, family=codes.cid7162.ArtificialIntelligence)
    segments = [
        hd.seg.SegmentDescription(
            segment_number=n + 1,
            segment_label=label,
            segmented_property_category=codes.SCT.MorphologicallyAbnormalStructure,
            segmented_property_type=codes.SCT.Hemorrhage,
            algorithm_type=hd.seg.SegmentAlgorithmTypeValues.AUTOMATIC,
            algorithm_identification=algorithm,
        )
        for n, label in enumerate(labels)
    ]
    return hd.seg.Segmentation(
        source_images=ct,
        pixel_array=mask,
        segmentation_type=hd.seg.SegmentationTypeValues.BINARY,
        segment_descriptions=segments,
        series_instance_uid=generate_uid(),
        series_number=900,
        sop_instance_uid=generate_uid(),
        instance_number=1,
        manufacturer="medical-ai",
        manufacturer_model_name="ich-segmentation",
        software_versions=version,
        device_serial_number="gateway",
        series_description=f"AI hemorrhage {version}",
    )


def ai_sr(ct, seg, volumes, suspected, version="v1"):
    """TID 1500 report: one group per segment (Tracking Identifier = Segment Label) and the "All hemorrhage" group."""
    groups = []
    if seg is not None:
        numbers = {item.SegmentLabel: item.SegmentNumber for item in seg.SegmentSequence}
        for label, ml in volumes.items():
            groups.append(hd.sr.VolumetricROIMeasurementsAndQualitativeEvaluations(
                tracking_identifier=hd.sr.TrackingIdentifier(identifier=label),
                referenced_segment=hd.sr.ReferencedSegment(
                    sop_class_uid=seg.SOPClassUID,
                    sop_instance_uid=seg.SOPInstanceUID,
                    segment_number=numbers[label],
                    source_series=hd.sr.SourceSeriesForSegmentation(ct[0].SeriesInstanceUID),
                ),
                measurements=[hd.sr.Measurement(name=codes.SCT.Volume, value=ml, unit=ML)],
            ))
    groups.append(hd.sr.MeasurementsAndQualitativeEvaluations(
        tracking_identifier=hd.sr.TrackingIdentifier(identifier="All hemorrhage"),
        measurements=[hd.sr.Measurement(name=codes.SCT.Volume, value=sum(volumes.values()), unit=ML)],
        qualitative_evaluations=[hd.sr.QualitativeEvaluation(
            name=ICH_SUSPECTED, value=codes.SCT.Yes if suspected else codes.SCT.No)],
    ))
    report = hd.sr.MeasurementReport(
        observation_context=hd.sr.ObservationContext(
            observer_device_context=hd.sr.ObserverContext(
                observer_type=codes.DCM.Device,
                observer_identifying_attributes=hd.sr.DeviceObserverIdentifyingAttributes(
                    uid=generate_uid(), name="ich-segmentation", model_name=version),
            )),
        procedure_reported=codes.LN.CTHead if hasattr(codes.LN, "CTHead") else Code("24725-4", "LN", "CT Head"),
        imaging_measurements=groups,
    )
    sr = hd.sr.ComprehensiveSR(
        evidence=ct + ([seg] if seg is not None else []),
        content=report,
        series_instance_uid=generate_uid(),
        series_number=901,
        sop_instance_uid=generate_uid(),
        instance_number=1,
        manufacturer="medical-ai",
    )
    sr.SeriesDescription = f"AI hemorrhage report {version}"
    sr.SoftwareVersions = version
    return sr
