import json,subprocess,unittest

class Step4CNodeTests(unittest.TestCase):
    def test_study_bridge_and_dom(self):
        for script in ('test_study_bridge.mjs','test_study_dom.mjs'):
            p=subprocess.run(['node','tests/'+script],capture_output=True,encoding='utf-8',timeout=30)
            self.assertEqual(p.returncode,0,p.stdout+p.stderr);value=json.loads(p.stdout)
            self.assertGreater(value['checks'],20);self.assertEqual(value['real_model_calls'],0)

if __name__=='__main__':unittest.main()
