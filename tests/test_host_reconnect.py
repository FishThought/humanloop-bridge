import json,os,shutil,subprocess,unittest
from pathlib import Path
import test_task_runtime as fixture
from server import BridgeServer

class HostReconnectTests(unittest.TestCase):
    def test_live_inventory_and_status_recover_without_creating_another_task(self):
        if not shutil.which('node'):self.skipTest('node missing')
        f=fixture.TaskRuntimeTests();f.setUp();server=BridgeServer(port=0,data_dir=f.store.data_dir,auth_enabled=False);server.start_background()
        try:
            p=subprocess.run(['node',str(Path(__file__).with_suffix('.mjs')),str(server.port),str(f.ws)],capture_output=True,text=True,encoding='utf-8',timeout=20,env=dict(os.environ,PYTHONUTF8='1'))
            self.assertEqual(p.returncode,0,p.stdout+p.stderr);self.assertEqual(json.loads(p.stdout)['checks'],6)
        finally:server.close();f.tearDown()

if __name__=='__main__':unittest.main()
