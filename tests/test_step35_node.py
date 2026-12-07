import json
import shutil
import subprocess
import unittest
from pathlib import Path


class Step35NodeTests(unittest.TestCase):
    def test_bridge_and_workbench(self):
        if not shutil.which('node'):self.skipTest('node unavailable')
        for name in ('test_assistant_job_bridge.mjs','test_contract_workbench.mjs'):
            with self.subTest(name=name):
                r=subprocess.run(['node',str(Path(__file__).with_name(name))],capture_output=True,text=True,encoding='utf-8',timeout=30)
                self.assertEqual(r.returncode,0,r.stdout+r.stderr)
                self.assertGreaterEqual(json.loads(r.stdout)['checks'],10)
                print('STEP35_NODE '+r.stdout.strip())
