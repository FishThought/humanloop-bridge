import json,subprocess,unittest


class Step4BNodeTests(unittest.TestCase):
    def test_bridge_and_reader_dom(self):
        for script in ('test_explanation_dom.mjs','test_explanation_bridge.mjs'):
            p=subprocess.run(['node','tests/'+script],capture_output=True,encoding='utf-8',timeout=30)
            self.assertEqual(p.returncode,0,p.stdout+p.stderr)
            result=json.loads(p.stdout);self.assertEqual(result['real_model_calls'],0);self.assertGreater(result['checks'],20)


if __name__=='__main__':unittest.main()
