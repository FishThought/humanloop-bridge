import json,subprocess,unittest
from pathlib import Path


class Step4NodeTests(unittest.TestCase):
    def test_readonly_four_views_and_navigation(self):
        p=subprocess.run(['node',str(Path(__file__).with_name('test_step4_dom.mjs'))],capture_output=True,encoding='utf-8',timeout=20)
        self.assertEqual(p.returncode,0,p.stdout+p.stderr)
        result=json.loads(p.stdout);self.assertEqual(result['step4_model_calls'],0);self.assertGreaterEqual(result['checks'],35)
        print('STEP4_NODE '+p.stdout.strip())


if __name__=='__main__':unittest.main()
