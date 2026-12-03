"""Synthetic fixtures for person routing; not published political records."""
import copy
import unittest

from observatory.people import build_people
from test_observatory import Base, FixtureProvider
from observatory.ai import extract_claims
from observatory.site import build, export_data
from scripts.check_site import check
from observatory.collect import store_article
from observatory.ai import Deferred, validated_output
from observatory.screening import pending_claims


class PeopleTests(unittest.TestCase):
    def setUp(self):
        self.data = {
            "articles": [
                {"id": "a", "title": "陳明回應林華", "excerpt": "陳明說林華需要說明。", "current_hash": "v1"},
                {"id": "b", "title": "林華出席活動", "excerpt": "活動相關報導。", "current_hash": "v2"},
            ],
            "screenings": [{"article_id": "a", "is_current": True, "version_hash": "v1",
                "speaker": "陳明", "target": "林華", "claim_type": "person_accusation", "claim_id": "c"}],
        }

    def by_name(self, data=None):
        return {p["name"]: p for p in build_people(data or self.data)}

    def test_speaker_target_and_text_mention_are_separate(self):
        people = self.by_name()
        self.assertEqual(people["陳明"]["records"][0]["roles"], ["speaker"])
        target = people["林華"]
        self.assertEqual(target["records"][0]["roles"], ["target"])
        self.assertEqual(target["records"][0]["speaker_claim_ids"], [])
        self.assertEqual(target["records"][1]["roles"], ["mentioned"])
        self.assertEqual(target["records"][1]["target_claim_ids"], [])

    def test_stale_screenings_do_not_create_current_person_links(self):
        self.data["screenings"][0]["is_current"] = False
        self.assertEqual(build_people(self.data), [])
        self.data["screenings"][0]["is_current"] = True
        self.data["screenings"][0]["version_hash"] = "old"
        self.assertEqual(build_people(self.data), [])

    def test_group_targets_and_unknown_speakers_are_not_people(self):
        screen = self.data["screenings"][0]
        screen.update(speaker="未確認", target="公民團體", claim_type="group_accusation")
        self.assertEqual(build_people(self.data), [])
        screen.update(speaker="行政院", target="全台人口", claim_type="statistics_comparison")
        self.assertEqual(build_people(self.data), [])

    def test_duplicates_do_not_inflate_counts_or_mutate_source_data(self):
        self.data["screenings"] *= 2
        before = copy.deepcopy(self.data)
        people = self.by_name()
        self.assertEqual(people["陳明"]["article_count"], 1)
        self.assertEqual(people["陳明"]["speaker_claim_count"], 1)
        self.assertEqual(self.data, before)

    def test_known_longer_name_is_not_a_mention_of_shorter_name(self):
        self.data["screenings"].append({"article_id": "a", "is_current": True, "version_hash": "v1",
            "speaker": "林華安", "target": "", "claim_type": "other_factual", "claim_id": "d"})
        self.data["articles"][1]["title"] = "林華安出席活動"
        self.assertEqual(self.by_name()["林華"]["article_count"], 1)
        self.assertEqual(self.by_name()["林華安"]["article_count"], 2)

    def test_opinion_speaker_can_be_indexed_without_a_fact_check(self):
        self.data["screenings"][0].update(claim_id=None, target="", claim_type="opinion")
        person = self.by_name()["陳明"]
        self.assertEqual(person["article_count"], 1)
        self.assertEqual(person["speaker_claim_count"], 0)

    def test_only_names_from_structured_records_seed_the_directory(self):
        self.data["articles"][1]["title"] = "王建強出席活動"
        self.assertNotIn("王建強", self.by_name())

    def test_speaker_is_resolved_from_the_linked_public_claim(self):
        del self.data["screenings"][0]["speaker"]
        self.data["claims"] = [{"id": "c", "speaker": "陳明"}]
        self.assertEqual(self.by_name()["陳明"]["speaker_claim_count"], 1)

    def test_person_urls_are_stable_and_do_not_contain_untrusted_names(self):
        first = self.by_name()["陳明"]["id"]
        self.data["screenings"].reverse()
        self.assertEqual(self.by_name()["陳明"]["id"], first)
        self.assertRegex(first, r"^[a-f0-9]{24}$")
        self.data["screenings"][0]["speaker"] = '<img src=x onerror="alert(1)">'
        self.assertNotIn('<img src=x onerror="alert(1)">', self.by_name())


class PeopleSiteTests(Base):
    def prepare(self):
        self.item.update(title="陳明要求林華說明", body="陳明說林華需要說明該筆款項。")
        article, version = self.article()
        candidate = {"classification": "requires_check", "claim_type": "person_accusation",
            "speaker": "陳明", "target": "林華", "reason": "測試分類理由。",
            "text": self.item["body"], "quote": self.item["body"], "scope": "reporter",
            "context_key": "2026年｜台灣｜固定測試條件", "verification_types": []}
        extract_claims(self.db, FixtureProvider({"screenings": [candidate]}), article, version, self.cfg)
        return export_data(self.db, self.cfg, [self.source])

    def test_person_pages_are_static_linked_and_in_sitemap(self):
        import json
        data = self.prepare()
        self.assertEqual({p["name"] for p in data["people"]}, {"陳明", "林華"})
        out = self.path / "site"
        build(self.db, self.cfg, [self.source], out)
        self.assertEqual(check(out)["links"], "passed")
        self.assertEqual(json.loads((out / "data/people.json").read_text(encoding="utf-8")), data["people"])
        for person in data["people"]:
            page = out / "people" / person["id"] / "index.html"
            markup = page.read_text(encoding="utf-8")
            self.assertIn(person["name"], markup)
            self.assertIn('src="../../assets/app.js"', markup)
            self.assertIn('id="person-role-filter"', markup)
            self.assertIn('id="person-status-filter"', markup)
            self.assertIn(f'people/{person["id"]}/', (out / "sitemap.xml").read_text())
        event = next((out / "events").glob("*/index.html")).read_text(encoding="utf-8")
        self.assertIn('aria-label="此事件相關人物"', event)
        self.assertIn('id="person-filter"', (out / "index.html").read_text(encoding="utf-8"))

    def test_person_status_is_for_related_claim_not_article_keyword(self):
        data = self.prepare()
        out = self.path / "site"
        build(self.db, self.cfg, [self.source], out)
        target = next(p for p in data["people"] if p["name"] == "林華")
        markup = (out / "people" / target["id"] / "index.html").read_text(encoding="utf-8")
        self.assertIn('data-roles="target"', markup)
        self.assertNotIn('data-roles="speaker"', markup)
        self.assertIn('data-statuses="尚未查核"', markup)

    def test_empty_build_does_not_seed_public_figures(self):
        out = self.path / "empty"
        build(self.db, self.cfg, [self.source], out)
        self.assertEqual(export_data(self.db, self.cfg, [self.source])["people"], [])
        self.assertIn("尚待從來源文字辨識人物", (out / "people/index.html").read_text(encoding="utf-8"))


class NewsAttributionTests(Base):
    def opinion(self, people=None, classification="non_factual"):
        self.item.update(title="陳明出席活動", body="陳明表示希望城市更好。林華也參與活動。")
        article, version = self.article()
        candidate = {"classification": "non_factual", "claim_type": "opinion", "speaker": "陳明",
            "target": "", "reason": "對城市的願景，沒有具體可核對事實。", "text": "希望城市更好。",
            "quote": "陳明表示希望城市更好。", "scope": "reporter", "context_key": "不適用", "verification_types": []}
        if classification == "routine_report":
            candidate.update(classification=classification, claim_type="routine_information", speaker="未確認",
                quote="林華也參與活動。", text="林華參與活動。", reason="單純活動資訊，未擷取到具體爭議或需查證的主張。")
        provider = FixtureProvider({"screenings": [candidate], "people": people or []})
        extract_claims(self.db, provider, article, version, self.cfg)
        return provider, article

    def test_opinion_speaker_survives_database_without_creating_fact_claim(self):
        provider, _ = self.opinion()
        data = export_data(self.db, self.cfg, [self.source])
        person = next(p for p in data["people"] if p["name"] == "陳明")
        self.assertEqual(data["screenings"][0]["speaker"], "陳明")
        self.assertEqual(person["records"][0]["roles"], ["speaker"])
        self.assertEqual(person["records"][0]["routing"], "archive_only")
        self.assertEqual(data["claims"], [])
        self.assertEqual(pending_claims(self.db, 10), [])
        self.assertEqual([c["agent"] for c in provider.calls], ["extract"])
        out = self.path / "site"
        build(self.db, self.cfg, [self.source], out)
        self.assertEqual(check(out)["links"], "passed")
        markup = (out / "people" / person["id"] / "index.html").read_text(encoding="utf-8")
        self.assertIn('data-routing="archive_only"', markup)
        self.assertIn("人物歸屬依據", markup)
        self.assertIn('id="person-routing-filter"', markup)

    def test_person_only_mentioned_in_ordinary_news_gets_an_independent_record(self):
        self.opinion([{"name": "林華", "quote": "林華也參與活動。", "scope": "reporter"}])
        data = export_data(self.db, self.cfg, [self.source])
        person = next(p for p in data["people"] if p["name"] == "林華")
        self.assertEqual(person["records"][0]["roles"], ["mentioned"])
        self.assertEqual(person["speaker_claim_count"], 0)
        stored = self.db.execute("SELECT * FROM person_mentions WHERE name='林華' AND method='extract'").fetchone()
        self.assertEqual(stored["excerpt"], "林華也參與活動。")
        self.assertEqual(data["claims"], [])

    def test_known_name_in_later_body_routes_unprocessed_news_without_check_calls(self):
        provider, _ = self.opinion()
        item = {**self.item, "url": "https://example.org/activity", "title": "活動報導",
                "body": "報導前文。" * 40 + "陳明出席社區活動。"}
        aid = store_article(self.db, self.source, item)
        data = export_data(self.db, self.cfg, [self.source])
        person = next(p for p in data["people"] if p["name"] == "陳明")
        record = next(r for r in person["records"] if r["article_id"] == aid)
        self.assertEqual(record["roles"], ["mentioned"])
        self.assertEqual(record["routing"], "pending")
        self.assertIn("陳明", record["attributions"][0]["excerpt"])
        self.assertNotIn("陳明", next(a for a in data["articles"] if a["id"] == aid)["excerpt"])
        self.assertEqual([c["agent"] for c in provider.calls], ["extract"])
        before = self.db.execute("SELECT count(*) FROM person_mentions").fetchone()[0]
        export_data(self.db, self.cfg, [self.source])
        self.assertEqual(self.db.execute("SELECT count(*) FROM person_mentions").fetchone()[0], before)
        self.assertEqual(self.db.execute("SELECT count(*) FROM claims").fetchone()[0], 0)

    def test_old_version_attribution_is_retained_but_not_displayed_as_current(self):
        _, article = self.opinion([{"name": "林華", "quote": "林華也參與活動。", "scope": "reporter"}])
        self.item.update(title="活動更新", body="活動延期舉辦。")
        store_article(self.db, self.source, self.item)
        data = export_data(self.db, self.cfg, [self.source])
        self.assertEqual(data["people"], [])
        self.assertEqual(data["person_mentions"], [])
        self.assertEqual(self.db.execute("SELECT count(*) FROM person_mentions WHERE article_id=?", (article["id"],)).fetchone()[0], 1)

    def test_invalid_or_hallucinated_person_evidence_rolls_back_whole_batch(self):
        for person in (
            {"name": "王建強", "quote": "王建強參與活動。", "scope": "reporter"},
            {"name": "林華", "quote": "陳明表示希望城市更好。", "scope": "reporter"},
            {"name": "林華", "quote": "林華也參與活動。", "scope": "headline"},
            {"name": "行政院", "quote": "行政院", "scope": "reporter"},
        ):
            with self.subTest(person=person), self.assertRaises(Deferred):
                self.opinion([person])
        self.assertEqual(self.db.execute("SELECT count(*) FROM screening_batches").fetchone()[0], 0)
        self.assertEqual(self.db.execute("SELECT count(*) FROM person_mentions").fetchone()[0], 0)

    def test_malformed_person_list_is_rejected_without_crashing_on_nested_scope(self):
        self.opinion()
        screen = dict(self.db.execute("SELECT * FROM screenings").fetchone())
        candidate = {**screen, "quote": screen["excerpt"], "verification_types": []}
        for people in ({}, [None], [{"name": "陳明", "quote": "陳明", "scope": []}], [{"name": "陳明", "quote": "陳明", "scope": "reporter"}] * 21):
            with self.subTest(people=people), self.assertRaises(ValueError):
                validated_output({"screenings": [candidate], "people": people}, "extract")

    def test_database_upgrade_keeps_old_screening_and_claim_speaker_fallback(self):
        from observatory.core import connect
        self.opinion()
        self.db.execute("ALTER TABLE screenings DROP COLUMN speaker")
        self.db.commit()
        self.db.close()
        self.db = connect(self.path / "state.sqlite")
        self.assertEqual(self.db.execute("SELECT count(*) FROM screenings").fetchone()[0], 1)
        self.assertEqual(self.db.execute("SELECT speaker FROM screenings").fetchone()[0], "")

    def test_routine_report_is_attributed_and_not_sent_to_six_agents(self):
        from unittest.mock import patch
        from observatory.ai import run_ai
        provider, _ = self.opinion([{"name": "林華", "quote": "林華也參與活動。", "scope": "reporter"}], "routine_report")
        provider.key = "TEST_ONLY"
        with patch("observatory.ai.Gemini", return_value=provider):
            run_ai(self.db, None, self.cfg)
        self.assertFalse(any(c["agent"] in "ABCDEF" for c in provider.calls))
        data = export_data(self.db, self.cfg, [self.source])
        self.assertEqual(data["screenings"][0]["classification"], "routine_report")
        self.assertEqual(data["people"][0]["records"][0]["routing"], "archive_only")
        self.assertEqual(data["claims"], [])
        out = self.path / "routine"
        build(self.db, self.cfg, [self.source], out)
        self.assertEqual(check(out)["links"], "passed")
        self.assertIn("一般報導，僅歸檔", (out / "screening/index.html").read_text(encoding="utf-8"))

    def test_routine_report_cannot_hide_accusations_clarifications_or_six_aspects(self):
        from observatory.screening import PRIORITY_TYPES, record_screening
        from observatory.verification import VERIFICATION_TYPES
        self.item.update(title="陳明活動消息", body="陳明出席活動。")
        article, version = self.article()
        base = {"classification": "routine_report", "claim_type": "routine_information", "target": "",
                "reason": "一般活動資訊。", "quote": self.item["body"], "scope": "reporter", "verification_types": []}
        for kind in sorted(PRIORITY_TYPES | set(VERIFICATION_TYPES)):
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                record_screening(self.db, article, version, {**base, "claim_type": kind}, self.cfg)
        with self.assertRaises(ValueError):
            record_screening(self.db, article, version, {**base, "verification_types": ["statistics_comparison"]}, self.cfg)

    def test_mixed_routine_information_and_accusation_still_queues_accusation(self):
        self.opinion(classification="routine_report")
        article = dict(self.db.execute("SELECT * FROM articles").fetchone())
        version = dict(self.db.execute("SELECT * FROM versions").fetchone())
        ordinary = {"classification": "routine_report", "claim_type": "routine_information", "target": "",
                    "reason": "活動資訊。", "quote": "林華也參與活動。", "scope": "reporter", "verification_types": []}
        fact = {**ordinary, "classification": "requires_check", "claim_type": "person_accusation", "target": "林華",
                "speaker": "陳明", "context_key": "固定測試條件", "reason": "測試用指控。", "text": "測試用待查主張"}
        extract_claims(self.db, FixtureProvider({"screenings": [ordinary, fact]}), article, version, self.cfg)
        self.assertEqual(len(pending_claims(self.db, 10)), 1)
        data = export_data(self.db, self.cfg, [self.source])
        self.assertEqual({r["routing"] for p in data["people"] for r in p["records"]}, {"factual"})

    def test_excerpt_only_routine_information_stays_needs_context(self):
        self.item["content_kind"] = "feed_excerpt"
        self.opinion(classification="routine_report")
        data = export_data(self.db, self.cfg, [self.source])
        self.assertEqual(data["screenings"][0]["classification"], "needs_context")
        self.assertEqual(data["claims"], [])
