import json,os,shutil,subprocess,unittest
from pathlib import Path
import test_step31_control as fixture
from server import BridgeServer


class HostServerIntegration(unittest.TestCase):
    def test_mock_runtime_real_server_fences_drift_delivery(self):
        if not shutil.which('node'):self.skipTest('node missing')
        f=fixture.ControlTests();f.setUp()
        server=BridgeServer(host='127.0.0.1',port=0,data_dir=f.s.data_dir,auth_enabled=False);server.start_background()
        try:
            with f.rt.tx():
                h=f.rt.data('hosts',f.h);h['connected_at']=0;f.rt.put('hosts',f.h,h)
            p=subprocess.run(['node',str(Path(__file__).with_suffix('.mjs')),str(server.port),str(f.ws),f.tid],
                capture_output=True,text=True,encoding='utf-8',timeout=30,
                env=dict(os.environ,PYTHONUTF8='1',PYTHONDONTWRITEBYTECODE='1'))
            self.assertEqual(p.returncode,0,p.stdout+p.stderr)
            result=json.loads(p.stdout.strip());self.assertGreaterEqual(result['checks'],15)
            self.assertEqual(result['model_calls'],0);self.assertEqual(result['native_acceptance'],'not_performed')
        finally:server.close();f.tearDown()

if __name__=='__main__':unittest.main()
