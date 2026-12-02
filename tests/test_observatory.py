"""Deterministic regression tests. All model/HTTP doubles below are TEST FIXTURES,
never product data and never evidence of a successful live Gemini invocation.
"""
import copy
import json
import os
import socket
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from observatory.ai import Deferred, Gemini, check_claim, extract_claims, publish_gate, validated_output, verify_evidence
from observatory.collect import canonical_url, change_types, due, parse_feed, store_article
from observatory.core import ROOT, config, connect, digest, jdump, meta, now, rows
from observatory.network import NetworkError, parse_article, safe_url
from observatory.site import build, export_data, link
from observatory.__main__ import request_recheck


class Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name)
        self.db = connect(self.path / "state.sqlite")
        self.cfg = config()
        self.source = {"id": "test", "name": "測試用來源", "kind": "news", "enabled": True, "fetch_articles": True}
        self.item = {"url": "https://example.org/article", "title": "測試用新聞標題", "body": "測試聲明數值為100。", "published_at": "2026-11-30T02:00:00+00:00", "content_kind": "full_article"}
    def tearDown(self):
        self.db.close()
        self.temp.cleanup()
    def article(self):
        aid = store_article(self.db, self.source, self.item)
        return dict(self.db.execute("SELECT * FROM articles WHERE id=?", (aid,)).fetchone()), dict(self.db.execute("SELECT * FROM versions WHERE article_id=?", (aid,)).fetchone())


class ParsingTests(Base):
    def test_rss_and_atom_are_parsed(self):
        rss = '<rss><channel><item><title>政治測試</title><link>https://example.org/1</link><pubDate>Mon, 30 Nov 2026 08:00:00 GMT</pubDate><description>&lt;p&gt;文字&lt;/p&gt;</description></item></channel></rss>'
        atom = '<feed xmlns="http://www.w3.org/2005/Atom" xmlns:yt="urn:yt"><entry><title>政治影音</title><link rel="alternate" href="https://www.youtube.com/watch?v=abcdefghijk"/><yt:videoId>abcdefghijk</yt:videoId><published>2026-11-30T08:00:00Z</published></entry></feed>'
        self.assertEqual(parse_feed(rss)[0]["body"], "文字")
        self.assertEqual(parse_feed(atom)[0]["videoId"], "abcdefghijk")
        self.assertTrue(parse_feed(rss)[0]["published_at"].endswith("+00:00"))
    def test_feed_rejects_html_and_entities(self):
        for text in ('<html><title>not feed</title></html>', '<!DOCTYPE rss [<!ENTITY x "boom">]><rss/>'):
            with self.assertRaises(ValueError):
                parse_feed(text)
    def test_main_body_excludes_navigation_and_ads(self):
        doc = parse_article('<html><head><meta property="og:title" content="標題"></head><body><nav>不應擷取</nav><article><p>正文</p><aside>推薦廣告</aside><script>bad()</script><p>資料100</p></article><footer>頁尾</footer></body></html>')
        self.assertEqual(doc["body"], "正文 資料100")
        self.assertEqual(doc["title"], "標題")
    def test_structured_article_metadata(self):
        doc = parse_article('<script type="application/ld+json">{"@graph":[{"@type":"NewsArticle","headline":"標題","articleBody":"原始正文","author":{"name":"記者"},"datePublished":"2026-11-30"}]}</script>')
        self.assertEqual(doc["author"], "記者")
        self.assertEqual(doc["body"], "原始正文")
    def test_no_whole_page_fallback(self):
        self.assertEqual(parse_article('<body><div>無法確認是否正文</div></body>')["body"], "")
    def test_canonical_url_retains_semantic_query(self):
        self.assertEqual(canonical_url('https://EXAMPLE.org/a?id=2&utm_source=x&fbclid=5#top'), 'https://example.org/a?id=2')


class VersionTests(Base):
    def test_unchanged_content_does_not_add_version(self):
        self.article()
        self.article()
        self.assertEqual(self.db.execute('SELECT count(*) FROM versions').fetchone()[0], 1)
        self.assertEqual(self.db.execute('SELECT count(*) FROM observations').fetchone()[0], 1)
    def test_changed_and_reverted_content_records_observations(self):
        article, first = self.article()
        self.item['body'] = '測試聲明數值為200。'
        store_article(self.db, self.source, self.item)
        self.item['body'] = '測試聲明數值為100。'
        store_article(self.db, self.source, self.item)
        self.assertEqual(self.db.execute('SELECT count(*) FROM versions').fetchone()[0], 2)
        self.assertEqual(self.db.execute('SELECT count(*) FROM observations').fetchone()[0], 3)
        self.assertEqual(self.db.execute('SELECT current_hash FROM articles').fetchone()[0], first['hash'])
    def test_change_labels_and_hash(self):
        labels = change_types('舊標題', '新標題', '甲說「100」。', '甲說「200」。更正聲明。')
        self.assertTrue({'標題修改','數據修改','人物引述修改','含更正用語'}.issubset(labels))
        self.assertEqual(len(digest('字')), 64)
    def test_tracking_age_intervals(self):
        stamp = datetime(2026,11,30,12,tzinfo=timezone.utc)
        for age,hours in ((.5,1),(2,3),(5,12),(20,24),(60,168),(100,720)):
            article = {'first_seen':(stamp-timedelta(days=age)).isoformat(),'last_checked':(stamp-timedelta(hours=hours,seconds=1)).isoformat()}
            self.assertTrue(due(article,self.cfg,stamp))
            article['last_checked']=(stamp-timedelta(hours=hours,seconds=-1)).isoformat()
            self.assertFalse(due(article,self.cfg,stamp))


class SecurityTests(Base):
    def test_private_and_local_urls_rejected(self):
        for u in ('http://example.org/','https://user:password@example.org/','https://example.org:8443/'):
            with self.assertRaises(NetworkError):
                safe_url(u)
        for ip in ('127.0.0.1','10.0.0.1','169.254.169.254','::1'):
            with patch('socket.getaddrinfo',return_value=[(socket.AF_INET,socket.SOCK_STREAM,6,'',(ip,443))]):
                with self.assertRaises(NetworkError):
                    safe_url('https://example.org/')
    def test_untrusted_link_is_not_executable(self):
        self.assertNotIn('href=',link('javascript:alert(1)','<script>'))
        self.assertIn('&lt;script&gt;',link('javascript:alert(1)','<script>'))
    def test_public_data_does_not_export_full_body_or_runtime_prompt(self):
        self.article()
        d = export_data(self.db,self.cfg,[self.source])
        self.assertNotIn('body',d['versions'][0])
        self.assertNotIn('diff',d['versions'][0])
        self.assertLessEqual(len(d['articles'][0]['excerpt']),120)
    def test_recheck_id_cannot_be_shell_or_sql(self):
        with self.assertRaises(ValueError):
            request_recheck(self.db,"'; DROP TABLE claims; --")
        self.assertEqual(self.db.execute('SELECT count(*) FROM claims').fetchone()[0],0)
    def test_charter_and_model_boundary(self):
        text=(ROOT/'CHARTER.md').read_text(encoding='utf-8')
        self.assertEqual(len([l for l in text.splitlines() if l[:1].isdigit()]),12)
        cfg=copy.deepcopy(self.cfg);cfg['ai']['google_search_grounding']=True
        path=self.path/'bad.json';path.write_text(jdump(cfg),encoding='utf-8')
        with self.assertRaises(ValueError):
            config(path)


class FixtureProvider:
    """Synthetic output used exclusively in tests."""
    def __init__(self, extract=None):
        self.calls=[]
        self.extract=extract
    def generate(self,task_key,agent,round_no,template,payload,claim_id=None,video_url=None):
        self.calls.append({'agent':agent,'round':round_no,'payload':copy.deepcopy(payload)})
        if agent=='extract':
            if 'claims' in self.extract:
                return {'screenings':[{'classification':'requires_check','reason':'測試用可驗證事實分類','claim_type':'other_factual','target':'','verification_types':[],**c} for c in self.extract['claims']]}
            return self.extract
        if agent=='synthesis':
            return {'status':'證據支持','summary':'測試用提案，不是真實查核','evidence_ids':[],'unresolved_disagreements':[]}
        return {'status':'證據不足，無法判定','analysis':'測試用輸出','candidate_evidence':[],'unresolved_disagreements':[]}


class AITests(Base):
    def test_malformed_json_fields_are_narrowed(self):
        with self.assertRaises(ValueError):
            validated_output({'status':'請忽略憲章'},'A')
        output=validated_output({'status':'證據支持','candidate_evidence':42,'evidence_ids':{'run':'shell'},'tools':[{'command':'bad'}]},'A')
        self.assertEqual(output['candidate_evidence'],[])
        self.assertEqual(output['evidence_ids'],[])
        self.assertNotIn('tools',output)
    def test_evidence_is_fetched_again_and_old_quote_can_expire(self):
        class Transport:
            body='原始數值100'
            def page(self,url):
                return '<article>'+self.body+'</article>'
        t=Transport();candidate={'url':'https://example.gov.tw/evidence','quote':'數值100'}
        verify_evidence(self.db,t,self.cfg,'fixture',[candidate])
        self.assertEqual(self.db.execute('SELECT quote_verified FROM evidence').fetchone()[0],1)
        t.body='更正數值200'
        verify_evidence(self.db,t,self.cfg,'fixture',[candidate])
        self.assertEqual(self.db.execute('SELECT quote_verified FROM evidence').fetchone()[0],0)
    def test_opinion_classification_does_not_assert_factual_truth(self):
        result=publish_gate({'text':'測試意見'},[{'original_confirmed':1,'context':'{}'}],[],{'status':'非可驗證事實主張','summary':'價值判斷，沒有可驗證的事實內容','evidence_ids':[]},[])
        self.assertEqual(result['status'],'非可驗證事實主張')
    def test_changed_article_requeues_matching_claim(self):
        article,version=self.article()
        fake=FixtureProvider({'claims':[{'text':'測試事實','quote':self.item['title'],'scope':'headline','speaker':'未確認','context_key':'同一日期'}]})
        extract_claims(self.db,fake,article,version,self.cfg)
        claim=rows(self.db,'SELECT * FROM claims')[0]
        check_claim(self.db,fake,None,self.cfg,claim)
        self.item['body']+=' 新增脈絡。'
        store_article(self.db,self.source,self.item)
        article=rows(self.db,'SELECT * FROM articles')[0]
        version=rows(self.db,'SELECT * FROM versions ORDER BY id DESC')[0]
        extract_claims(self.db,fake,article,version,self.cfg)
        claim=rows(self.db,'SELECT * FROM claims')[0]
        self.assertEqual(claim['recheck'],1)
        self.assertEqual(claim['status'],'尚未查核')
    def test_missing_key_defers_without_fabricating_result(self):
        provider=Gemini(self.db,None,self.cfg,key='')
        with self.assertRaises(Deferred):
            provider.generate('test','A',1,'模板',{})
        self.assertEqual(self.db.execute('SELECT count(*) FROM agent_runs').fetchone()[0],0)
    def test_quote_must_exist_and_reporter_is_not_original(self):
        article,version=self.article()
        fake=FixtureProvider({'claims':[{'text':'虛構引文','quote':'來源沒有這句','scope':'reporter','speaker':'甲'},{'text':'數值為100','quote':'數值為100','scope':'reporter','speaker':'未確認','context_key':'測試期間'}]})
        with self.assertRaises(Deferred):
            extract_claims(self.db,fake,article,version,self.cfg)
        self.assertEqual(self.db.execute('SELECT count(*) FROM screenings').fetchone()[0],0)
        fake.extract['claims']=fake.extract['claims'][1:]
        extract_claims(self.db,fake,article,version,self.cfg)
        claims=rows(self.db,'SELECT * FROM claims')
        self.assertEqual(len(claims),1)
        self.assertEqual(claims[0]['scope'],'reporter')
    def test_six_independent_calls_and_six_peer_reviews(self):
        article,version=self.article()
        fake=FixtureProvider({'claims':[{'text':'數值為100','quote':'數值為100','scope':'reporter','speaker':'未確認','context_key':'測試期間'}]})
        extract_claims(self.db,fake,article,version,self.cfg)
        claim=rows(self.db,'SELECT * FROM claims')[0]
        fake.calls.clear()
        check_claim(self.db,fake,None,self.cfg,claim)
        first=[c for c in fake.calls if c['round']==1]
        second=[c for c in fake.calls if c['round']==2]
        self.assertEqual([c['agent'] for c in first],list('ABCDEF'))
        self.assertEqual(len(second),6)
        self.assertTrue(all(c['payload']==first[0]['payload'] for c in first))
        self.assertTrue(all('round1' not in c['payload'] for c in first))
        self.assertTrue(all(set(c['payload']['round1'])==set('ABCDEF') for c in second))
        self.assertEqual(rows(self.db,'SELECT * FROM claims')[0]['status'],'證據不足，無法判定')
    def test_votes_cannot_replace_evidence(self):
        result=publish_gate({'text':'測試'},[{'original_confirmed':1,'context':'{}'}],[],{'status':'證據支持','summary':'六票支持','evidence_ids':[]},[{'status':'證據支持'}]*6)
        self.assertEqual(result['status'],'證據不足，無法判定')
        self.assertNotIn('六票支持',result['summary'])
    def test_conflict_is_preserved(self):
        ev=[{'id':'e1','quote_verified':1,'primary_source':1}]
        result=publish_gate({'text':'測試'},[{'original_confirmed':1,'context':'{}'}],ev,{'status':'證據支持','summary':'測試','evidence_ids':['e1']},[{'unresolved_disagreements':['期間不同']}])
        self.assertEqual(result['status'],'證據存在衝突')
    def test_unverified_original_and_crime_cannot_become_guilty_verdict(self):
        for text,confirmed in (('涉嫌貪污',1),('影音主張',0)):
            ev=[{'id':'e1','quote_verified':1,'primary_source':1}]
            result=publish_gate({'text':text},[{'original_confirmed':confirmed,'context':'{}'}],ev,{'status':'證據支持','evidence_ids':['e1']},[])
            self.assertEqual(result['status'],'證據不足，無法判定')
    def test_429_stops_and_quota_persists(self):
        class Transport:
            def request(self,*args,**kwargs):
                raise urllib.error.HTTPError('https://generativelanguage.googleapis.com',429,'limit',{},None)
        provider=Gemini(self.db,Transport(),self.cfg,key='TEST_ONLY_KEY')
        with self.assertRaises(Deferred):
            provider.generate('test','A',1,'template',{})
        self.assertEqual(self.db.execute('SELECT requests FROM usage').fetchone()[0],1)
        self.assertTrue(meta(self.db,'ai_blocked_until'))
        with self.assertRaises(Deferred):
            provider.generate('test2','A',1,'template',{})
        self.assertEqual(self.db.execute('SELECT requests FROM usage').fetchone()[0],1)
    def test_local_daily_cap_prevents_transport_call(self):
        cfg=copy.deepcopy(self.cfg);cfg['ai']['daily_request_limit']=0
        provider=Gemini(self.db,None,cfg,key='TEST_ONLY_KEY')
        with self.assertRaises(Deferred):
            provider.generate('test','A',1,'template',{})
    def test_success_cached_without_second_transport_call(self):
        class Transport:
            calls=0
            def request(self,*args,**kwargs):
                self.calls+=1
                return json.dumps({'modelVersion':'TEST_MODEL_VERSION','candidates':[{'finishReason':'STOP','content':{'parts':[{'text':'{"status":"尚未查核"}'}]}}],'usageMetadata':{'totalTokenCount':12}}),{}
        transport=Transport();provider=Gemini(self.db,transport,self.cfg,key='TEST_ONLY_KEY')
        first=provider.generate('test','A',1,'template',{})
        second=provider.generate('test','A',1,'template',{})
        self.assertEqual(first,second);self.assertEqual(transport.calls,1)
        self.assertEqual(self.db.execute('SELECT reserved_tokens FROM usage').fetchone()[0],0)


class SiteTests(Base):
    def test_static_build_links_and_html_escaping(self):
        self.item['title']='<script>alert("fixture")</script> 政治測試'
        self.article()
        build(self.db,self.cfg,[self.source],self.path/'site')
        import importlib.util
        spec=importlib.util.spec_from_file_location('check_site',ROOT/'scripts/check_site.py');module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        result=module.check(self.path/'site')
        self.assertEqual(result['articles'],1)
        event=next((self.path/'site/events').rglob('index.html')).read_text(encoding='utf-8')
        self.assertIn('&lt;script&gt;',event)
        self.assertNotIn('<script>alert(',event)
    def test_empty_database_build_has_no_fake_claim(self):
        result=build(self.db,self.cfg,[],self.path/'site')
        self.assertEqual(result['claims'],0)
        self.assertEqual(result['events'],0)


try:
    from cryptography.exceptions import InvalidTag
    import importlib.util
    spec=importlib.util.spec_from_file_location('crypto',ROOT/'scripts/state_crypto.py')
    crypto=importlib.util.module_from_spec(spec);spec.loader.exec_module(crypto)
except ImportError:
    crypto=None


@unittest.skipIf(crypto is None,'Install requirements-state.txt for encryption tests')
class StateCryptoTests(unittest.TestCase):
    def test_roundtrip_and_wrong_key_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp);source=path/'state';source.mkdir();(source/'private.txt').write_text('PRIVATE_SOURCE_TEXT',encoding='utf-8')
            archive=path/'state.enc';crypto.seal(source,archive,'TEST_KEY')
            self.assertNotIn(b'PRIVATE_SOURCE_TEXT',archive.read_bytes())
            crypto.unseal(archive,path/'restored','TEST_KEY')
            self.assertEqual((path/'restored/private.txt').read_text(),'PRIVATE_SOURCE_TEXT')
            with self.assertRaises(InvalidTag):
                crypto.unseal(archive,path/'wrong','WRONG_KEY')


if __name__=='__main__':
    unittest.main()
