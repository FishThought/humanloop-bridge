import json,shutil,subprocess,unittest
from pathlib import Path


class Step35CNodeTests(unittest.TestCase):
    def test_review_bridge_and_dom(self):
        if not shutil.which('node'):self.skipTest('node unavailable')
        for name in ('test_code_review_bridge.mjs','test_code_review_dom.mjs'):
            with self.subTest(name=name):
                p=subprocess.run(['node',str(Path(__file__).with_name(name))],capture_output=True,text=True,encoding='utf-8',timeout=30)
                self.assertEqual(p.returncode,0,p.stdout+p.stderr);self.assertGreaterEqual(json.loads(p.stdout)['checks'],10)
                print('STEP35C_NODE '+p.stdout.strip())
