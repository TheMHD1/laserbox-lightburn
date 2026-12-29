import io
import unittest
from zipfile import ZipFile

from laserbox.job_bundle import JobBundleError, build_job_bundle, validate_upload_metadata


class JobBundleTests(unittest.TestCase):
    def test_deterministic_zip_and_contents(self):
        first = build_job_bundle("G0 X0 Y0\nM5\n", job_id="job-1")
        second = build_job_bundle("G0 X0 Y0\nM5\n", job_id="job-1")
        self.assertEqual(first.zip_bytes, second.zip_bytes)
        self.assertEqual(first.sha256, second.sha256)
        with ZipFile(io.BytesIO(first.zip_bytes)) as archive:
            self.assertEqual(archive.namelist(), ["gcodes.txt"])
            self.assertEqual(archive.read("gcodes.txt"), b"G0 X0 Y0\nM5\n")

    def test_upload_path_is_canonical_and_mac_is_normalized(self):
        bundle = build_job_bundle(b"G0 X0", job_id="job 1")
        self.assertEqual(bundle.upload_path(pc_mac="AA:BB:CC:DD:EE:FF"), "/cnc/data?action=upload&id=job+1&mac=aabbccddeeff&zip=true")
        self.assertEqual(validate_upload_metadata("j", pc_mac="aa-bb-cc-dd-ee-ff"), {"action": "upload", "id": "j", "zip": "true", "mac": "aabbccddeeff"})

    def test_rejects_invalid_content_and_identifiers(self):
        with self.assertRaises(JobBundleError):
            build_job_bundle(b"", job_id="j")
        with self.assertRaises(JobBundleError):
            build_job_bundle(b"\xff", job_id="j")
        with self.assertRaises(JobBundleError):
            build_job_bundle(b"G0", job_id="../j")
        with self.assertRaises(JobBundleError):
            validate_upload_metadata("j", pc_mac="not-a-mac")


if __name__ == "__main__":
    unittest.main()
