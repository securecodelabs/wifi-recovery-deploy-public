"""Ensure the deployment test cannot accept an unrelated or unverified result."""

import copy
import unittest

from acceptance import PASSWORD, synthetic_capture, validate_result


class ResultValidationTests(unittest.TestCase):
    def setUp(self):
        self.result = {
            "contract": 1, "job_id": "fixture", "state": "recovered",
            "engine_result": {"matches": [{"verified": True, "password_hex": PASSWORD.hex()}]},
        }

    def test_accepts_expected_verified_result(self):
        validate_result(self.result, "fixture")

    def test_rejects_wrong_identity_state_and_contract(self):
        for field, value in (("job_id", "other"), ("state", "failed"), ("contract", 2)):
            with self.subTest(field=field):
                result = copy.deepcopy(self.result)
                result[field] = value
                with self.assertRaises(RuntimeError):
                    validate_result(result, "fixture")

    def test_rejects_wrong_password_unverified_and_extra_matches(self):
        for change in ("password", "verified", "extra", "missing"):
            with self.subTest(change=change):
                result = copy.deepcopy(self.result)
                matches = result["engine_result"]["matches"]
                if change == "password":
                    matches[0]["password_hex"] = b"Wrong0000".hex()
                elif change == "verified":
                    matches[0]["verified"] = False
                elif change == "extra":
                    matches.append(matches[0].copy())
                else:
                    matches.clear()
                with self.assertRaises(RuntimeError):
                    validate_result(result, "fixture")

    def test_capture_uses_locally_administered_synthetic_addresses(self):
        fields = synthetic_capture().decode().strip().split("*")
        self.assertEqual(fields[:2], ["WPA", "01"])
        self.assertEqual(fields[3:5], ["020000000001", "020000000002"])
        self.assertEqual(bytes.fromhex(fields[5]), b"deployment-test")


if __name__ == "__main__":
    unittest.main()
