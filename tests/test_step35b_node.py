import json,shutil,subprocess,unittest
from pathlib import Path


class Step35BNodeTests(unittest.TestCase):
    def test_guidance_bridge_and_dom(self):
        if not shutil.which('node'):self.skipTest('node unavailable')
        for name in ('test_guidance_bridge.mjs','test_guidance_preview_dom.mjs'):
            with self.subTest(name=name):
                r=subprocess.run(['node',str(Path(__file__).with_name(name))],capture_output=True,text=True,encoding='utf-8',timeout=30)
                self.assertEqual(r.returncode,0,r.stdout+r.stderr)
                self.assertGreaterEqual(json.loads(r.stdout)['checks'],10)
                print('STEP35B_NODE '+r.stdout.strip())
