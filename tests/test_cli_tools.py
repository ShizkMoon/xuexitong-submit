import argparse, json, tempfile, types, unittest, sys
from pathlib import Path
from unittest.mock import patch
from xuexitong_submit import completion, doctor

def parser():
 p=argparse.ArgumentParser(); p.add_argument('--json',action='store_true'); sp=p.add_subparsers(dest='cmd'); hw=sp.add_parser('hw',aliases=['homework']); sub=hw.add_subparsers(dest='action')
 for n in ('list','show','export','submit'):
  x=sub.add_parser(n); x.add_argument('--course'); x.add_argument('--title','--work-title',dest='work_title'); x.add_argument('--format',choices=['json','text']); x.add_argument('--password'); x.add_argument('--output'); x.add_argument('--course-id')
 sp.add_parser('course-show').add_argument('course'); sp.add_parser('__complete'); return p
class CompletionTests(unittest.TestCase):
 def setUp(self):
  self.t=tempfile.TemporaryDirectory(); self.cache=Path(self.t.name)/'c.json'; completion.update_cache([{'name':'College English','cookie':'X'},'Mathematics'],[{'title':'Chapter One','url':'X'},{'title':'Chapter Two'}],self.cache); self.p=parser()
 def tearDown(self): self.t.cleanup()
 def complete_words(self,*w): return completion.complete(self.p,['xxsubmit',*w],self.cache)
 def test_flags_and_groups(self): self.assertEqual(self.complete_words('h'),['homework','hw']); self.assertEqual(self.complete_words('hw','s'),['show','submit']); self.assertIn('--json',self.complete_words('hw','show','--j')); self.assertEqual(self.complete_words('homework','show','--cou'),['--course','--course-id'])
 def test_values(self): self.assertEqual(self.complete_words('hw','show','--course',"'College"),['College English']); self.assertEqual(self.complete_words('hw','show','--course=College'),['--course=College English']); self.assertEqual(self.complete_words('hw','show','--title','C'),['Chapter One','Chapter Two']); self.assertEqual(self.complete_words('hw','show','--format','j'),['json']); self.assertEqual(self.complete_words('hw','show','--password',''),[]); self.assertNotIn('X',self.complete_words('hw','show','--course',''))
 def test_cache_and_script(self): completion.update_cache(homework=['Third'],cache_path=self.cache); self.assertEqual(self.complete_words('hw','show','--title','T'),['Third']); s=completion.powershell_script(); self.assertIn('ConvertTo-Json',s); self.assertIn("'__complete' '--stdin'",s); self.assertNotIn('Invoke-Expression',s)
class DoctorTests(unittest.TestCase):
 def test_offline_optional(self):
  with tempfile.TemporaryDirectory() as c, patch.object(doctor,'_dependency',side_effect=lambda m,d:(m!='faster_whisper','x')),patch.object(doctor.shutil,'which',return_value=None):
   r=doctor.diagnose(cache_dir=c); self.assertTrue(r['ok']); self.assertFalse(r['online']); self.assertFalse(any(x['name']=='session' for x in r['checks']))
 def test_required_and_online_redaction(self):
  with tempfile.TemporaryDirectory() as c, patch.object(doctor,'_dependency',return_value=(False,'x')): self.assertFalse(doctor.diagnose(cache_dir=c)['ok'])
  fake=types.ModuleType('xuexitong_submit.session'); s=unittest.mock.Mock(); s.ensure_login.return_value='ACCOUNT=secret'; fake.XxtSession=unittest.mock.Mock(return_value=s)
  with tempfile.TemporaryDirectory() as c, patch.dict(sys.modules,{'xuexitong_submit.session':fake}),patch.object(doctor,'_dependency',return_value=(True,'x')):
   r=doctor.diagnose(online=True,cache_dir=c); self.assertNotIn('secret',json.dumps(r))
if __name__=='__main__': unittest.main()
