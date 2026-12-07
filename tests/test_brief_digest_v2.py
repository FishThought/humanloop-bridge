import copy,unittest
import test_translator_continuation_brief as fixture
from translator.brief_preview import compile_brief
from translator.brief_budget import validate_brief,validate_bound_brief,content_digest,binding_digest
from distiller.signals import digest


class DigestV2Tests(unittest.TestCase):
    def setUp(self):self.f=fixture.BriefContractTests();self.f.setUp()
    def tearDown(self):self.f.tearDown()
    def two(self):
        f=self.f;a=f.brief();banchor=f.services.anchors.create(f.snap,'C01')
        b=compile_brief(banchor,f.snap,f.facts);return a,b
    def test_two_bookmarks_same_semantic_cut_same_content(self):
        a,b=self.two();self.assertNotEqual(a['anchor']['anchor_id'],b['anchor']['anchor_id'])
        self.assertEqual(a['brief_digest'],b['brief_digest']);self.assertNotEqual(a['binding_digest'],b['binding_digest'])
    def test_exact_binding_rejects_other_bookmark(self):
        a,b=self.two()
        with self.assertRaisesRegex(ValueError,'binding_digest'):validate_bound_brief(b,a['brief_digest'],a['binding_digest'])
        self.assertEqual(validate_bound_brief(a,a['brief_digest'],a['binding_digest']),a['prompt_body'])
    def test_altered_anchor_id_invalidates_binding(self):
        a=self.f.brief();a['anchor']['anchor_id']='other';a['restoration']['source_anchor_id']='other'
        self.assertEqual(content_digest(a),a['brief_digest'])
        with self.assertRaisesRegex(ValueError,'binding_digest'):validate_brief(a,a['brief_digest'])
    def test_cross_run_node_and_contract_remain_significant(self):
        a=self.f.brief()
        for path,value in [(('anchor','node_id'),'C02'),(('anchor','contract_version'),2),(('anchor','snapshot_id'),'other'),(('anchor','snapshot_seq'),99),
                           (('anchor','identity','tree_run_id'),'other-run'),(('anchor','identity','replay_generation'),1)]:
            b=copy.deepcopy(a);target=b
            for key in path[:-1]:target=target[key]
            target[path[-1]]=value
            self.assertNotEqual(content_digest(b),a['brief_digest'])
    def test_guidance_and_postscript_different_content(self):
        a=self.f.brief();b=self.f.brief(new_guidance='different')
        self.assertNotEqual(a['brief_digest'],b['brief_digest'])
        b=copy.deepcopy(a);b['postscript']=dict(items=['later'])
        self.assertNotEqual(content_digest(b),a['brief_digest'])
    def test_extra_overflow_records_not_covered_by_index_rejected(self):
        a=self.f.brief();a['overflow_records']['unindexed']=[dict(unexpected=True)]
        with self.assertRaisesRegex(ValueError,'overflow_index'):validate_brief(a,a['brief_digest'])
    def test_legacy_v1_integrity_supported_not_bound_launch(self):
        a=self.f.brief();a['schema_version']='humanloop.continuation-brief/v1';a.pop('binding_digest');a.pop('digest_contract')
        a['brief_digest']=digest({k:v for k,v in a.items() if k not in ('brief_digest','overflow_records')})
        self.assertEqual(validate_brief(a,a['brief_digest']),a['prompt_body'])
        with self.assertRaisesRegex(ValueError,'regeneration'):validate_bound_brief(a,a['brief_digest'],'0'*64)
    def test_bound_validator_requires_expected_binding(self):
        a=self.f.brief()
        with self.assertRaisesRegex(ValueError,'required'):validate_bound_brief(a,a['brief_digest'],None)
    def test_unmatched_restoration_anchor_rejected(self):
        a=self.f.brief();a['restoration']['source_anchor_id']='other';a['binding_digest']=binding_digest(a)
        with self.assertRaisesRegex(ValueError,'anchor_binding'):validate_brief(a,a['brief_digest'])

if __name__=='__main__':unittest.main()
