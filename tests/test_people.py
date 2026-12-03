"""Synthetic fixtures for person routing; not published political records."""
import copy
import unittest

from observatory.people import build_people
from test_observatory import Base, FixtureProvider
from observatory.ai import extract_claims
from observatory.site import build, export_data
from scripts.check_site import check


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
        self.assertIn("尚待從初篩紀錄辨識人物", (out / "people/index.html").read_text(encoding="utf-8"))
