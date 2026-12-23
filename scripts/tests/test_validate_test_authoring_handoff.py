from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from validate_test_authoring_handoff import fingerprint


class ByteOrderMarkTests(unittest.TestCase):
    def test_contract_and_result_saved_with_a_byte_order_mark_validate(self):
        contract = json.loads((ROOT / "templates/testing/test-authoring-handoff.json").read_text(encoding="utf-8"))
        contract["source"]["head"] = "a" * 40
        result = {
            "schemaVersion": 1,
            "contractSha256": fingerprint(contract),
            "cases": [{"id": case["id"], "status": "implemented", "testTarget": case["testTarget"], "evidence": "saved focused assertion"} for case in contract["cases"]],
            "validation": [],
            "blockers": [],
        }
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            (folder / "contract.json").write_text(json.dumps(contract), encoding="utf-8-sig")
            (folder / "result.json").write_text(json.dumps(result), encoding="utf-8-sig")
            command = [sys.executable, "-B", str(ROOT / "scripts/validate_test_authoring_handoff.py"), str(folder / "contract.json"), "--result", str(folder / "result.json")]
            process = subprocess.run(command, capture_output=True, text=True)
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        self.assertEqual(json.loads(process.stdout)["contractSha256"], fingerprint(contract))


if __name__ == "__main__":
    unittest.main()
