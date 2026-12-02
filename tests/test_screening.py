"""Explicit screening test fixtures; never used as live site classifications."""
import json
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from test_observatory import Base, FixtureProvider
from observatory.ai import Deferred, check_claim, extract_claims, run_ai, validated_output
from observatory.collect import store_article
from observatory.core import connect, jdump, meta, now, rows
from observatory.screening import eligible_claims_sql, public_screenings, reusable_check
from observatory.site import build, export_data
from observatory.__main__ import request_recheck, request_rescreen


class ScreeningTests(Base):
    def candidate(self, classification='requires_check', **overrides):
        return {'classification':classification,'reason':'測試用理由：這是可獨立核對的數值敘述。','text':'數值為100','quote':'數值為100','speaker':'未確認','scope':'reporter','context_key':'測試期間｜台灣｜測試母體｜固定條件','claim_type':'opinion' if classification=='non_factual' else 'other_factual','target':'','verification_types':[],**overrides}
    def screen(self, candidates, article=None, version=None):
        if article is None:
            article,version=self.article()
        provider=FixtureProvider({'screenings':candidates})
        extract_claims(self.db,provider,article,version,self.cfg)
        return article,version,provider
    def test_fact_records_reason_excerpt_and_enters_queue(self):
        self.screen([self.candidate()])
        record=public_screenings(self.db)[0]
        self.assertEqual(record['classification'],'requires_check')
        self.assertTrue(record['reason']);self.assertEqual(record['excerpt'],'數值為100')
        self.assertTrue(record['excerpt_verified']);self.assertTrue(record['is_current'])
        self.assertEqual(self.db.execute('SELECT count(*) FROM claims WHERE '+eligible_claims_sql()).fetchone()[0],1)
    def test_opinions_and_promises_do_not_enter_six_agents(self):
        self.item['body']='這政策很差。明年要改善生活。'
        article,version=self.article()
        provider=FixtureProvider({'screenings':[self.candidate('non_factual',quote='這政策很差',text='這政策很差',reason='這是價值判斷，沒有可判定真假的具體事實。'),self.candidate('non_factual',quote='明年要改善生活',text='明年要改善生活',reason='這是未來願景，不裁定其對錯。')]})
        provider.key='TEST_ONLY'
        with patch('observatory.ai.Gemini',return_value=provider):
            run_ai(self.db,None,self.cfg)
        self.assertEqual(len(public_screenings(self.db)),2)
        self.assertFalse(any(c['agent'] in 'ABCDEF' for c in provider.calls))
        self.assertEqual(self.db.execute('SELECT count(*) FROM claims').fetchone()[0],0)
    def test_missing_context_is_preserved_without_queue(self):
        self.screen([self.candidate(context_key='')])
        record=public_screenings(self.db)[0]
        self.assertEqual(record['classification'],'needs_context')
        self.assertIn('缺少',record['reason'])
        self.assertIsNone(record['claim_id'])
    def test_feed_excerpt_cannot_pass_as_complete_reporter_context(self):
        self.item['content_kind']='feed_excerpt'
        self.screen([self.candidate()])
        self.assertEqual(public_screenings(self.db)[0]['classification'],'needs_context')
    def test_mixed_opinion_and_fact_are_stored_separately(self):
        self.item['body']='這政策很差，但數值為100。'
        self.screen([self.candidate('non_factual',text='這政策很差',quote='這政策很差',reason='政策評價。'),self.candidate()])
        self.assertEqual({s['classification'] for s in public_screenings(self.db)},{'non_factual','requires_check'})
        self.assertEqual(self.db.execute('SELECT count(*) FROM claims').fetchone()[0],1)
    def test_invalid_quote_rolls_back_whole_batch(self):
        article,version=self.article()
        with self.assertRaises(Deferred):
            self.screen([self.candidate(),self.candidate(quote='來源沒有這句')],article,version)
        self.assertEqual(self.db.execute('SELECT count(*) FROM screening_batches').fetchone()[0],0)
        self.assertEqual(self.db.execute('SELECT count(*) FROM claims').fetchone()[0],0)
        self.assertEqual(rows(self.db,'SELECT * FROM articles')[0]['extraction_state'],'pending')
    def test_empty_and_malicious_classifications_are_rejected(self):
        for value in ([],[self.candidate(classification='reused')],[self.candidate(classification=['requires_check'])],[self.candidate(reason='')],[self.candidate(quote='字'*121)]):
            with self.assertRaises(ValueError):
                validated_output({'screenings':value},'extract')
    def make_checked(self):
        article,version,provider=self.screen([self.candidate()])
        claim=rows(self.db,'SELECT * FROM claims')[0]
        check_claim(self.db,provider,None,self.cfg,claim)
        return article,version,claim,provider
    def test_exact_duplicate_reuses_check_without_six_new_calls(self):
        article,version,claim,provider=self.make_checked()
        self.item['url']='https://example.org/second-source'
        article2,version2=self.article()
        self.screen([self.candidate()],article2,version2)
        record=public_screenings(self.db)[0]
        self.assertEqual(record['classification'],'reused')
        self.assertIsNotNone(record['reused_check_id'])
        provider.calls.clear()
        check_claim(self.db,provider,None,self.cfg,rows(self.db,'SELECT * FROM claims')[0])
        self.assertEqual(provider.calls,[])
    def test_period_and_conditions_are_not_fuzzy_merged(self):
        self.make_checked();self.item['url']='https://example.org/another-period'
        article,version=self.article()
        self.screen([self.candidate(context_key='另一期間｜台灣｜另一母體｜不同條件')],article,version)
        self.assertEqual(public_screenings(self.db)[0]['classification'],'requires_check')
        self.assertEqual(self.db.execute('SELECT count(*) FROM claims').fetchone()[0],2)
    def test_changed_source_or_expired_result_cannot_be_reused(self):
        article,version,claim,provider=self.make_checked()
        self.db.execute('UPDATE checks SET created_at=?',((datetime.now(timezone.utc)-timedelta(hours=25)).isoformat(),));self.db.commit()
        self.assertIsNone(reusable_check(self.db,claim['id'],self.cfg))
        self.db.execute('UPDATE checks SET created_at=?',(now(),));self.db.commit()
        self.item['body']+=' 更正脈絡。';store_article(self.db,self.source,self.item)
        self.assertIsNone(reusable_check(self.db,claim['id'],self.cfg))
    def test_invalidated_evidence_blocks_reuse(self):
        article,version,claim,provider=self.make_checked()
        check=rows(self.db,'SELECT * FROM checks')[0]
        self.db.execute('INSERT INTO evidence VALUES(?,?,?,?,?,?,?,?,?,?,?)',('fixture-evidence',claim['id'],'https://example.gov.tw/doc','測試證據','數值100','fixture-hash',now(),'',1,1,'測試核對'))
        payload=json.loads(check['payload']);payload['evidence_snapshot']=[{'id':'fixture-evidence','body_hash':'fixture-hash'}]
        self.db.execute('UPDATE checks SET payload=?',(jdump(payload),));self.db.commit()
        self.assertIsNotNone(reusable_check(self.db,claim['id'],self.cfg))
        self.db.execute('UPDATE evidence SET quote_verified=0');self.db.commit()
        self.assertIsNone(reusable_check(self.db,claim['id'],self.cfg))
    def test_limits_do_not_silently_drop_extra_claims(self):
        article,version=self.article()
        with self.assertRaises(Deferred):
            self.screen([self.candidate(text='主張'+str(i)) for i in range(3)],article,version)
        self.assertEqual(self.db.execute('SELECT count(*) FROM screenings').fetchone()[0],0)
    def test_recovered_full_context_requeues_even_with_same_content_hash(self):
        self.item['content_kind']='feed_excerpt'
        article,version,provider=self.screen([self.candidate()])
        self.assertEqual(public_screenings(self.db)[0]['classification'],'needs_context')
        self.item['content_kind']='full_article';store_article(self.db,self.source,self.item)
        article=rows(self.db,'SELECT * FROM articles')[0]
        self.assertEqual(article['extraction_state'],'pending')
        self.screen([self.candidate()],article,version)
        self.assertEqual([s['classification'] for s in public_screenings(self.db) if s['is_current']],['requires_check'])
    def test_rescreen_preserves_history_and_replaces_active_classification(self):
        article,version,provider=self.screen([self.candidate()])
        request_rescreen(self.db,article['id'])
        self.assertFalse(public_screenings(self.db)[0]['is_current'])
        self.screen([self.candidate('non_factual',reason='重新初篩後認為是意見，保留舊紀錄。')],article,version)
        records=public_screenings(self.db)
        self.assertEqual(len(records),2)
        self.assertEqual([r['classification'] for r in records if r['is_current']],['non_factual'])
        self.assertEqual(self.db.execute('SELECT count(*) FROM claims WHERE '+eligible_claims_sql()).fetchone()[0],0)
    def test_recheck_can_override_a_reused_routing_decision(self):
        article,version,claim,provider=self.make_checked()
        request_rescreen(self.db,article['id'])
        self.screen([self.candidate()],article,version)
        self.assertEqual(public_screenings(self.db)[0]['classification'],'reused')
        request_recheck(self.db,claim['id'])
        self.assertEqual(self.db.execute('SELECT count(*) FROM claims WHERE '+eligible_claims_sql()).fetchone()[0],1)
    def test_export_and_event_page_publish_screening_safely(self):
        self.screen([self.candidate(reason='<script>測試標籤</script>分類理由')])
        build(self.db,self.cfg,[self.source],self.path/'site')
        event=next((self.path/'site/events').rglob('index.html')).read_text(encoding='utf-8')
        self.assertIn('查核必要性初篩',event)
        self.assertIn('&lt;script&gt;測試標籤&lt;/script&gt;',event)
        self.assertNotIn('<script>測試標籤',event)
        data=json.loads((self.path/'site/data/screenings.json').read_text(encoding='utf-8'))
        self.assertEqual(data[0]['excerpt'],'數值為100')
        self.assertTrue((self.path/'site/data/screenings.csv').exists())
        self.assertTrue((self.path/'site/screening/index.html').exists())
    def test_no_key_keeps_actual_articles_unclassified(self):
        self.article()
        with patch.dict('os.environ',{'GEMINI_API_KEY':''}):
            run_ai(self.db,None,self.cfg)
        self.assertEqual(public_screenings(self.db),[])
        data=export_data(self.db,self.cfg,[self.source])
        self.assertEqual(data['status']['pending_screening_articles'],1)
        self.assertEqual(sum(data['status']['screening_counts'].values()),0)
    def test_database_upgrade_requeues_legacy_extraction_once(self):
        article,version=self.article()
        self.db.execute("UPDATE articles SET extraction_state='done'")
        self.db.execute("DELETE FROM meta WHERE key='screening_schema'");self.db.commit()
        upgraded=connect(self.path/'state.sqlite')
        self.assertEqual(upgraded.execute('SELECT extraction_state FROM articles').fetchone()[0],'pending')
        self.assertEqual(upgraded.execute('SELECT count(*) FROM screenings').fetchone()[0],0)
        upgraded.close()
