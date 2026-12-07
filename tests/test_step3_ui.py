import json,shutil,subprocess,unittest
from pathlib import Path

class Step3UIFixtureTests(unittest.TestCase):
    def test_pending_reviews_and_branch_ui(self):
        if not shutil.which('node'):self.skipTest('node missing')
        p=subprocess.run(['node',str(Path(__file__).with_suffix('.mjs'))],capture_output=True,text=True,encoding='utf-8',timeout=20)
        self.assertEqual(p.returncode,0,p.stdout+p.stderr)
        self.assertGreaterEqual(json.loads(p.stdout)['checks'],15)
        print('STEP3_UI_FIXTURE '+p.stdout.strip())

if __name__=='__main__':unittest.main()
