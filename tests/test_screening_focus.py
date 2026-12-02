"""Synthetic accusations/clarifications test routing, never live evidence."""
import json

from test_observatory import Base, FixtureProvider
from observatory.ai import Deferred, check_claim, extract_claims, publish_gate, validated_output
from observatory.core import connect, rows
from observatory.screening import pending_claims, public_screenings
from observatory.site import build


class FocusTests(Base):
    def screen(self, kind, body, target='', classification='requires_check', context='2026年｜台灣｜測試事件｜條件固定'):
        self.item['url']='https://example.org/fixture-'+str(self.db.execute('SELECT count(*) FROM articles').fetchone()[0])
        self.item['body']=body
        article,version=self.article()
        candidate={'classification':classification,'claim_type':kind,'target':target,'reason':'測試分類理由，尚未判定真假。','text':body,'quote':body,'scope':'reporter','speaker':'未確認','context_key':context,'verification_types':[]}
        provider=FixtureProvider({'screenings':[candidate]})
        extract_claims(self.db,provider,article,version,self.cfg)
        return article,provider
    def test_person_accusation_keeps_target_and_is_eligible(self):
        self.screen('person_accusation','甲被指控拿走一筆款項','甲')
        record=public_screenings(self.db)[0]
        self.assertEqual(record['claim_type_label'],'對個人的事實指控')
        self.assertEqual(record['target'],'甲')
        self.assertEqual(record['classification'],'requires_check')
    def test_group_accusation_keeps_group_as_group(self):
        self.screen('group_accusation','乙團體被指稱收受某筆補助','乙團體')
        record=public_screenings(self.db)[0]
        self.assertEqual(record['claim_type'],'group_accusation')
        self.assertEqual(record['target'],'乙團體')
        self.assertEqual(record['classification'],'requires_check')
    def test_clarification_goes_to_agents_with_comparison_focus(self):
        article,provider=self.screen('past_statement_clarification','甲否認曾在該場會議說過那句話','甲')
        claim=pending_claims(self.db,1)[0]
        check_claim(self.db,provider,None,self.cfg,claim)
        calls=[c for c in provider.calls if c['round']==1]
        self.assertEqual(len(calls),6)
        self.assertTrue(all(c['payload']['screening_focus']==[{'claim_type':'past_statement_clarification','target':'甲'}] for c in calls))
        self.assertEqual(rows(self.db,'SELECT * FROM claims')[0]['status'],'證據不足，無法判定')
    def test_insult_is_not_promoted_to_a_factual_accusation(self):
        self.screen('opinion','甲沒有良心','甲',classification='non_factual')
        self.assertEqual(public_screenings(self.db)[0]['classification'],'non_factual')
        self.assertEqual(pending_claims(self.db,10),[])
    def test_unnamed_or_invented_target_requires_context(self):
        for body,target in [('他們被指控拿走款項','他們'),('某人被指控拿走款項','不存在於來源的姓名')]:
            self.screen('person_accusation',body,target)
            record=public_screenings(self.db)[0]
            self.assertEqual(record['classification'],'needs_context')
            self.assertEqual(record['target'],'')
            self.assertIsNone(record['claim_id'])
    def test_clarification_without_time_or_scope_is_not_certain(self):
        self.screen('past_statement_clarification','甲說自己沒說過那句話','甲',context='')
        self.assertEqual(public_screenings(self.db)[0]['classification'],'needs_context')
    def test_three_focus_types_are_ahead_of_older_general_facts(self):
        self.screen('other_factual','一般統計數值為100')
        self.db.execute("UPDATE claims SET created_at='2020-01-01T00:00:00+00:00'");self.db.commit()
        self.screen('person_accusation','甲被指控拿走款項','甲')
        self.screen('group_accusation','乙團體被指稱收受補助','乙團體')
        self.screen('past_statement_clarification','丙否認曾說過那句話','丙')
        queue=pending_claims(self.db,10)
        self.assertEqual([c['focus_priority'] for c in queue],[0,0,0,1])
        self.assertEqual(queue[-1]['text'],'一般統計數值為100')
    def test_incompatible_opinion_and_accusation_is_rejected(self):
        with self.assertRaises(Deferred):
            self.screen('person_accusation','甲沒有良心','甲',classification='non_factual')
        self.assertEqual(public_screenings(self.db),[])
    def test_v1_upgrade_preserves_old_record_without_inventing_a_type(self):
        article,provider=self.screen('other_factual','一般統計數值為100')
        self.db.execute('ALTER TABLE screenings DROP COLUMN claim_type')
        self.db.execute('ALTER TABLE screenings DROP COLUMN target')
        self.db.execute("UPDATE screening_batches SET classifier_version='screening-v1'")
        self.db.execute("UPDATE meta SET value='1' WHERE key='screening_schema'");self.db.commit()
        upgraded=connect(self.path/'state.sqlite')
        record=public_screenings(upgraded)[0]
        self.assertEqual(record['claim_type'],'undetermined')
        self.assertFalse(record['is_current'])
        self.assertEqual(upgraded.execute('SELECT extraction_state FROM articles').fetchone()[0],'pending')
        upgraded.close()
    def test_public_json_csv_and_page_include_type_and_target(self):
        self.screen('group_accusation','乙團體被指稱收受某筆補助','乙團體')
        build(self.db,self.cfg,[self.source],self.path/'site')
        data=json.loads((self.path/'site/data/screenings.json').read_text(encoding='utf-8'))
        self.assertEqual(data[0]['target'],'乙團體')
        page=(self.path/'site/screening/index.html').read_text(encoding='utf-8')
        self.assertIn('對團體的事實指控',page)
        self.assertIn('指涉對象：乙團體',page)
        self.assertIn('claim-type-filter',page)
    def test_different_accused_targets_never_share_a_claim_identity(self):
        self.screen('person_accusation','甲與乙被指控拿走款項','甲')
        self.screen('person_accusation','甲與乙被指控拿走款項','乙')
        self.assertEqual(self.db.execute('SELECT count(*) FROM claims').fetchone()[0],2)
    def test_unidentified_clarification_speaker_requires_context(self):
        self.screen('past_statement_clarification','他否認說過那句話','他')
        self.assertEqual(public_screenings(self.db)[0]['classification'],'needs_context')
    def test_current_denial_alone_cannot_validate_a_clarification(self):
        evidence=[{'id':'current','quote_verified':1,'primary_source':1}]
        final={'status':'證據支持','summary':'測試模型提案','evidence_ids':['current']}
        gated=publish_gate({'text':'否認曾說過'},[{'original_confirmed':1,'context':'{}'}],evidence,final,[],[{'claim_type':'past_statement_clarification'}])
        self.assertEqual(gated['status'],'證據不足，無法判定')
        self.assertIn('歷史原話',gated['summary'])
    def test_comparison_requires_real_verified_evidence_ids(self):
        evidence=[{'id':'past','quote_verified':1,'primary_source':1}]
        final={'status':'證據支持','summary':'測試比對理由','evidence_ids':['past'],'history_comparison':{'past_statement_evidence_ids':['past'],'comparison_reason':'測試：原始紀錄及上下文吻合','coverage_limits':'只涵蓋指定會議，不代表全部歷史發言'}}
        args=({'text':'否認曾說過'},[{'original_confirmed':1,'context':'{}'}],evidence)
        self.assertEqual(publish_gate(*args,final,[],[{'claim_type':'past_statement_clarification'}])['status'],'證據支持')
        final['history_comparison']['past_statement_evidence_ids']=['invented-id']
        self.assertEqual(publish_gate(*args,final,[],[{'claim_type':'past_statement_clarification'}])['status'],'證據不足，無法判定')
