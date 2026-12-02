"""Verification-aspect fixtures test mechanics, never live facts or AI accuracy."""
import csv
import json
from unittest.mock import patch

from test_observatory import Base, FixtureProvider
from observatory.ai import Deferred, check_claim, extract_claims, publish_gate, validated_output
from observatory.core import connect, jdump, rows
from observatory.screening import claim_identity, pending_claims, public_screenings
from observatory.site import build, verification_review_html
from observatory.verification import SPECS, VERIFICATION_TYPES, clean_reviews, normalize_types


class VerificationTypeTests(Base):
    def screen(self, kind, tags=None, target='', body=None, classification='requires_check'):
        self.item['url']='https://example.org/aspect-fixture-'+str(self.db.execute('SELECT count(*) FROM articles').fetchone()[0])
        self.item['body']=body or '這是測試用的'+VERIFICATION_TYPES.get(kind,kind)+'事實敘述。'
        article,version=self.article()
        candidate={'classification':classification,'claim_type':kind,'verification_types':tags if tags is not None else [],'target':target,'reason':'測試分類，尚未判斷真假。','text':self.item['body'],'quote':self.item['body'],'scope':'reporter','speaker':'未確認','context_key':'2026年｜台灣｜測試母體｜指定條件'}
        provider=FixtureProvider({'screenings':[candidate]})
        extract_claims(self.db,provider,article,version,self.cfg)
        return article,version,provider
    def review(self, kind, **overrides):
        return {'sufficient':True,'evidence_ids':['verified-fixture'],'analysis':'測試用證據比對說明，不是真實查核。','limitations':'僅涵蓋測試資料，沒有實際模型判讀。','criteria':{k:'測試用比對項目' for k in SPECS[kind]['criteria']},**overrides}
    def gated(self, kind, review=None, **overrides):
        final={'status':'證據支持','summary':'測試用結論，不是真實查核。','evidence_ids':['verified-fixture'],'verification_reviews':{kind:self.review(kind) if review is None else review},**overrides}
        evidence=[{'id':'verified-fixture','quote_verified':1,'primary_source':1}]
        return publish_gate({'text':'測試主張'},[{'original_confirmed':1,'context':'{}'}],evidence,final,[],[{'claim_type':kind}])
    def test_all_six_types_create_auditable_eligible_claims(self):
        for kind in VERIFICATION_TYPES:
            with self.subTest(kind=kind):
                self.screen(kind)
                record=public_screenings(self.db)[0]
                self.assertEqual(record['verification_types'],[kind])
                self.assertEqual(record['verification_type_labels'],[VERIFICATION_TYPES[kind]])
                self.assertEqual(record['classification'],'requires_check')
        self.assertEqual(len(pending_claims(self.db,20)),6)
    def test_all_six_requirements_reach_both_rounds_and_synthesis(self):
        for kind in VERIFICATION_TYPES:
            with self.subTest(kind=kind):
                article,version,provider=self.screen(kind)
                cid=public_screenings(self.db)[0]['claim_id']
                claim=rows(self.db,'SELECT * FROM claims WHERE id=?',(cid,))[0]
                check_claim(self.db,provider,None,self.cfg,claim)
                first=[c for c in provider.calls if c['round']==1]
                second=[c for c in provider.calls if c['round']==2]
                synthesis=[c for c in provider.calls if c['agent']=='synthesis'][0]
                self.assertEqual(len(first),6);self.assertEqual(len(second),6)
                for c in first+second+[synthesis]:
                    self.assertEqual(c['payload']['verification_requirements'][0]['type'],kind)
                    self.assertEqual(c['payload']['verification_requirements'][0]['criteria'],SPECS[kind]['criteria'])
                self.assertTrue(all(c['payload']==first[0]['payload'] for c in first))
    def test_accusation_keeps_priority_with_multiple_aspects(self):
        self.screen('statistics_comparison')
        self.screen('group_accusation',['statistics_comparison','policy_procedure'],'乙團體','乙團體被指稱收受補助100。')
        record=public_screenings(self.db)[0]
        self.assertEqual(record['claim_type'],'group_accusation')
        self.assertEqual(set(record['verification_types']),{'statistics_comparison','policy_procedure'})
        queue=pending_claims(self.db,10)
        self.assertEqual([c['focus_priority'] for c in queue],[0,1])
        self.assertEqual(queue[0]['id'],record['claim_id'])
    def test_rechecks_remain_ahead_of_new_accusations(self):
        self.screen('statistics_comparison')
        self.db.execute('UPDATE claims SET recheck=1');self.db.commit()
        self.screen('person_accusation',[], '甲','甲被指稱拿走款項。')
        self.assertEqual(pending_claims(self.db,10)[0]['recheck'],1)
    def test_all_three_original_priorities_stay_ahead_of_all_six_new_types(self):
        for kind in VERIFICATION_TYPES:
            self.screen(kind)
        self.screen('person_accusation',target='甲',body='甲被指稱拿走款項。')
        self.screen('group_accusation',target='乙團體',body='乙團體被指稱收受補助。')
        self.screen('past_statement_clarification',target='丙',body='丙否認曾說過那句話。')
        queue=pending_claims(self.db,20)
        self.assertEqual([c['focus_priority'] for c in queue],[0,0,0,1,1,1,1,1,1])
    def test_tags_are_canonical_and_do_not_duplicate_a_claim(self):
        self.screen('other_factual',['policy_procedure','statistics_comparison','statistics_comparison'],body='測試敘述相同。')
        first=public_screenings(self.db)[0]
        self.screen('other_factual',['statistics_comparison','policy_procedure'],body='測試敘述相同。')
        second=public_screenings(self.db)[0]
        self.assertEqual(first['claim_id'],second['claim_id'])
        self.assertEqual(second['verification_types'],['statistics_comparison','policy_procedure'])
    def test_different_verification_scope_is_not_silently_reused(self):
        args=('同一主張','未確認','reporter','同一條件','2026-11-30')
        original=claim_identity(*args)
        extended=claim_identity(*args,verification_types=['causal_absolute'])
        self.assertNotEqual(original,extended)
    def test_invalid_or_injected_aspects_are_rejected(self):
        for tags in (None,'statistics_comparison',['unknown'],[['media_context']],['opinion'],['media_context']*7):
            with self.subTest(tags=tags),self.assertRaises(ValueError):
                normalize_types(tags)
    def test_opinions_do_not_gain_factual_aspects_from_keywords(self):
        with self.assertRaises(Deferred):
            self.screen('opinion',['causal_absolute'],body='全部都很爛。',classification='non_factual')
        self.assertEqual(public_screenings(self.db),[])
    def test_complete_reviews_allow_proposals_but_not_automatic_truth(self):
        for kind in VERIFICATION_TYPES:
            with self.subTest(kind=kind):
                result=self.gated(kind)
                self.assertEqual(result['status'],'證據支持')
                self.assertEqual(result['required_verification_types'],[kind])
    def test_every_type_requires_its_own_review(self):
        for kind in VERIFICATION_TYPES:
            with self.subTest(kind=kind):
                result=self.gated(kind,verification_reviews={})
                self.assertEqual(result['status'],'證據不足，無法判定')
                self.assertIn(VERIFICATION_TYPES[kind],result['summary'])
    def test_missing_criteria_or_limits_downgrades_each_type(self):
        for kind in VERIFICATION_TYPES:
            with self.subTest(kind=kind):
                review=self.review(kind);review['criteria'].pop(SPECS[kind]['criteria'][0])
                self.assertEqual(self.gated(kind,review)['status'],'證據不足，無法判定')
                review=self.review(kind,limitations='')
                self.assertEqual(self.gated(kind,review)['status'],'證據不足，無法判定')
    def test_fabricated_or_unlisted_evidence_ids_cannot_pass(self):
        for ids in (['invented-id'],[],['not-cited-in-final']):
            review=self.review('statistics_comparison',evidence_ids=ids)
            self.assertEqual(self.gated('statistics_comparison',review)['status'],'證據不足，無法判定')
    def test_text_metadata_cannot_substitute_for_missing_media_material(self):
        review=self.review('media_context',sufficient=False,analysis='只有文字報導，未取得對應的完整圖影音。')
        result=self.gated('media_context',review)
        self.assertEqual(result['status'],'證據不足，無法判定')
    def test_correlation_or_incomplete_universal_scope_remains_uncertain(self):
        review=self.review('causal_absolute',sufficient=False,analysis='只有相關性，沒有因果證據或完整母體。')
        self.assertEqual(self.gated('causal_absolute',review)['status'],'證據不足，無法判定')
    def test_multifacet_accusation_requires_all_requested_reviews(self):
        aspects=['statistics_comparison','policy_procedure']
        final={'status':'證據支持','summary':'測試用提案','evidence_ids':['verified-fixture'],'verification_reviews':{'statistics_comparison':self.review('statistics_comparison')}}
        args=({'text':'乙團體補助金額'},[{'original_confirmed':1,'context':'{}'}],[{'id':'verified-fixture','quote_verified':1,'primary_source':1}],final,[],[{'claim_type':'group_accusation'}],aspects)
        self.assertEqual(publish_gate(*args)['status'],'證據不足，無法判定')
        final['verification_reviews']['policy_procedure']=self.review('policy_procedure')
        self.assertEqual(publish_gate(*args)['status'],'證據支持')
    def test_model_string_true_cannot_bypass_boolean_check(self):
        review=self.review('policy_procedure',sufficient='true')
        clean=clean_reviews({'policy_procedure':review,'run_shell':{'command':'bad'}})
        self.assertFalse(clean['policy_procedure']['sufficient'])
        self.assertNotIn('run_shell',clean)
        self.assertEqual(self.gated('policy_procedure',review)['status'],'證據不足，無法判定')
    def test_prior_insufficient_result_does_not_need_a_fake_complete_review(self):
        result=self.gated('media_context',status='證據不足，無法判定',verification_reviews={})
        self.assertEqual(result['status'],'證據不足，無法判定')
    def test_public_json_csv_and_filters_preserve_overlapping_types(self):
        self.screen('group_accusation',['statistics_comparison','policy_procedure'],'乙團體','乙團體被指稱收受補助100。')
        build(self.db,self.cfg,[self.source],self.path/'site')
        site=self.path/'site'
        data=json.loads((site/'data/public.json').read_text(encoding='utf-8'))
        self.assertEqual(data['schema_version'],3)
        self.assertEqual(data['screenings'][0]['verification_types'],['statistics_comparison','policy_procedure'])
        with (site/'data/screenings.csv').open(encoding='utf-8-sig',newline='') as f:
            row=next(csv.DictReader(f))
        self.assertEqual(json.loads(row['verification_types']),['statistics_comparison','policy_procedure'])
        page=(site/'screening/index.html').read_text(encoding='utf-8')
        self.assertIn('data-claim-type="group_accusation" data-verification-types="statistics_comparison policy_procedure"',page)
        for label in VERIFICATION_TYPES.values():
            self.assertIn(label,page)
    def test_review_output_is_escaped_and_readable(self):
        review=self.review('quotation_attribution',analysis='<script>fixture</script>')
        output=verification_review_html({'verification_reviews':{'quotation_attribution':review}})
        self.assertIn('&lt;script&gt;fixture&lt;/script&gt;',output)
        self.assertNotIn('<script>fixture',output)
        self.assertIn('原始措辭',output)
    def test_v2_upgrade_keeps_history_without_inventing_tags(self):
        article,version,provider=self.screen('other_factual')
        self.db.execute('ALTER TABLE screenings DROP COLUMN verification_types')
        self.db.execute("UPDATE screening_batches SET classifier_version='screening-v2'")
        self.db.execute("UPDATE meta SET value='2' WHERE key='screening_schema'");self.db.commit()
        upgraded=connect(self.path/'state.sqlite')
        record=public_screenings(upgraded)[0]
        self.assertEqual(record['verification_types'],[])
        self.assertFalse(record['is_current'])
        self.assertEqual(upgraded.execute('SELECT extraction_state FROM articles').fetchone()[0],'pending')
        upgraded.close()
