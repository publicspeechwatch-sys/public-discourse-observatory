"""Synthetic historical news; no live API, political verdicts or production data."""
import copy
from unittest.mock import patch

from test_observatory import Base, FixtureProvider
from observatory.ai import Deferred, extract_claims, run_ai, validated_output
from observatory.backfill import clean_batch, next_batch, prepare_batch, process_backfill, progress, public_triage, recover_received, request_backfill
from observatory.collect import store_article
from observatory.core import rows
from observatory.screening import pending_claims, public_screenings
from observatory.site import build, export_data
from scripts.check_site import check


class BatchProvider:
    key = "TEST_ONLY"

    def __init__(self, classifications=None, fail_after=None):
        self.calls = []
        self.classifications = classifications or {}
        self.fail_after = fail_after

    def generate(self, task_key, agent, round_no, template, payload, **kwargs):
        if self.fail_after is not None and len(self.calls) >= self.fail_after:
            raise Deferred("TEST quota exhausted")
        self.calls.append(copy.deepcopy(payload))
        assert agent == "backfill", "Backfill must not invoke six-agent checks"
        return {"articles": [{"id": a["id"], "version_hash": a["version_hash"], "classification": self.classifications.get(a["id"], "routine_report"),
                              "reason": "單純活動資訊。", "quote": a["body"][:40], "scope": "reporter",
                              "people": [{"name": "陳明", "quote": "陳明", "scope": "reporter"}]} for a in payload["articles"]]}


class BackfillTests(Base):
    def articles(self, count=3):
        result = []
        for i in range(count):
            self.item.update(url=f"https://example.org/history/{i}", title=f"活動消息{i}", body="陳明出席社區活動。")
            result.append(store_article(self.db, self.source, self.item))
        return result

    def test_scope_is_fixed_across_retries_and_excludes_later_articles(self):
        self.articles(3)
        request_backfill(self.db)
        self.articles(4)
        request_backfill(self.db)
        self.assertEqual(progress(self.db)["total"], 3)
        self.assertEqual(progress(self.db)["remaining"], 3)

    def test_existing_valid_v4_is_reused_but_legacy_unprocessed_is_queued(self):
        self.articles(2)
        article = dict(self.db.execute("SELECT * FROM articles LIMIT 1").fetchone())
        version = dict(self.db.execute("SELECT * FROM versions WHERE article_id=?", (article["id"],)).fetchone())
        screen = {"classification": "routine_report", "claim_type": "routine_information", "target": "", "reason": "活動資訊。",
                  "quote": "陳明出席社區活動。", "scope": "reporter", "verification_types": []}
        extract_claims(self.db, FixtureProvider({"screenings": [screen]}), article, version, self.cfg)
        request_backfill(self.db)
        self.assertEqual(progress(self.db)["completed"], 1)
        self.assertEqual(progress(self.db)["remaining"], 1)

    def test_multiple_old_articles_archive_in_one_call_without_fact_claims(self):
        self.articles(3)
        request_backfill(self.db)
        provider = BatchProvider()
        process_backfill(self.db, provider, self.cfg)
        self.assertEqual(len(provider.calls), 1)
        self.assertEqual(progress(self.db)["completed"], 3)
        self.assertEqual(progress(self.db)["remaining"], 0)
        self.assertEqual(len(public_screenings(self.db)), 3)
        self.assertEqual(len(public_triage(self.db)), 3)
        self.assertEqual(pending_claims(self.db, 10), [])
        data = export_data(self.db, self.cfg, [self.source])
        self.assertEqual(data["people"][0]["article_count"], 3)
        self.assertTrue(all(r["routing"] == "archive_only" for r in data["people"][0]["records"]))
        out = self.path / "site"
        build(self.db, self.cfg, [self.source], out)
        self.assertEqual(check(out)["links"], "passed")
        self.assertIn("3 / 3", (out / "screening/index.html").read_text(encoding="utf-8"))

    def test_factual_news_is_attributed_but_retains_pending_extraction(self):
        ids = self.articles(2)
        request_backfill(self.db)
        process_backfill(self.db, BatchProvider({ids[0]: "requires_check", ids[1]: "non_factual"}), self.cfg)
        data = export_data(self.db, self.cfg, [self.source])
        factual = next(a for a in data["articles"] if a["id"] == ids[0])
        self.assertEqual(factual["extraction_state"], "pending")
        self.assertFalse(any(s["article_id"] == ids[0] for s in data["screenings"]))
        person = data["people"][0]
        self.assertEqual(next(r for r in person["records"] if r["article_id"] == ids[0])["routing"], "factual")
        self.assertEqual(data["claims"], [])
        out = self.path / "site"
        build(self.db, self.cfg, [self.source], out)
        event = (out / "events" / factual["event_id"] / "index.html").read_text(encoding="utf-8")
        self.assertIn("新聞級初步分流", event)
        self.assertIn("需查核，保留主張擷取", event)

    def test_excerpt_video_and_truncated_news_cannot_be_directly_archived(self):
        ids = self.articles(3)
        self.db.execute("UPDATE articles SET content_kind='feed_excerpt' WHERE id=?", (ids[0],))
        self.db.execute("UPDATE articles SET kind='youtube' WHERE id=?", (ids[1],))
        self.db.execute("UPDATE versions SET body=? WHERE article_id=?", ("陳明" + "很長的報導內容" * 2000, ids[2]))
        self.db.commit()
        request_backfill(self.db)
        process_backfill(self.db, BatchProvider(), self.cfg)
        self.assertEqual({r["classification"] for r in public_triage(self.db)}, {"needs_context"})
        self.assertEqual(public_screenings(self.db), [])
        self.assertEqual(self.db.execute("SELECT count(*) FROM articles WHERE extraction_state='pending'").fetchone()[0], 3)

    def test_existing_current_factual_screening_cannot_be_overwritten_by_archive(self):
        ids = self.articles(1)
        article = dict(self.db.execute("SELECT * FROM articles").fetchone())
        version = dict(self.db.execute("SELECT * FROM versions").fetchone())
        candidate = {"classification": "requires_check", "claim_type": "person_accusation", "target": "陳明", "speaker": "未確認",
                     "verification_types": [], "reason": "測試用待查事實。", "quote": "陳明出席社區活動。", "scope": "reporter", "context_key": "固定測試條件"}
        extract_claims(self.db, FixtureProvider({"screenings": [candidate]}), article, version, self.cfg)
        self.db.execute("UPDATE screening_batches SET classifier_version='screening-v3'")
        self.db.commit()
        request_backfill(self.db)
        process_backfill(self.db, BatchProvider(), self.cfg)
        self.assertEqual(public_triage(self.db)[0]["classification"], "requires_check")
        self.assertEqual([s["classification"] for s in public_screenings(self.db) if s["is_current"]], ["requires_check"])
        self.assertEqual(len(pending_claims(self.db, 10)), 1)

    def test_quota_interruption_keeps_completed_work_and_resumes_remaining(self):
        self.articles(3)
        self.cfg["backfill"]["max_articles_per_batch"] = 1
        request_backfill(self.db)
        with self.assertRaises(Deferred):
            process_backfill(self.db, BatchProvider(fail_after=1), self.cfg)
        self.assertEqual(progress(self.db)["completed"], 1)
        self.assertEqual(progress(self.db)["remaining"], 2)
        process_backfill(self.db, BatchProvider(), self.cfg)
        self.assertEqual(progress(self.db)["completed"], 3)
        self.assertEqual(len(public_screenings(self.db)), 3)

    def test_missing_duplicate_wrong_version_or_cross_article_quote_rejects_whole_batch(self):
        self.articles(2)
        request_backfill(self.db)
        batch = next_batch(self.db, self.cfg)
        good = BatchProvider().generate("", "backfill", 0, "", {"articles": [b["input"] for b in batch]})
        missing = {"articles": good["articles"][:1]}
        duplicate = {"articles": [good["articles"][0]] * 2}
        wrong = copy.deepcopy(good); wrong["articles"][0]["version_hash"] = "old"
        quote = copy.deepcopy(good); quote["articles"][0]["quote"] = "不存在此篇的文字"
        person = copy.deepcopy(good); person["articles"][0]["people"][0]["name"] = "王建強"
        for bad in (missing, duplicate, wrong):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                prepare_batch(self.db, batch, bad, self.cfg)
        self.assertEqual(public_triage(self.db), [])
        self.assertEqual(public_screenings(self.db), [])
        self.assertEqual(progress(self.db)["remaining"], 2)
        uncertain = prepare_batch(self.db, batch, quote, self.cfg)
        self.assertEqual(uncertain[0][1]["classification"], "needs_context")
        self.assertEqual(uncertain[0][1]["quote"], batch[0]["input"]["title"])
        prepared = prepare_batch(self.db, batch, person, self.cfg)
        self.assertEqual(prepared[0][1]["people"], [])
        self.assertIn("未建立歸屬", prepared[0][1]["reason"])

    def test_changed_version_is_used_and_old_triage_not_published(self):
        self.articles(1)
        request_backfill(self.db)
        old_hash = self.db.execute("SELECT current_hash FROM articles").fetchone()[0]
        self.item["body"] = "陳明出席另一場活動。"
        store_article(self.db, self.source, self.item)
        process_backfill(self.db, BatchProvider(), self.cfg)
        self.assertNotEqual(public_triage(self.db)[0]["version_hash"], old_hash)
        self.item["body"] = "活動延期。"
        store_article(self.db, self.source, self.item)
        self.assertEqual(public_triage(self.db), [])
        self.assertEqual(self.db.execute("SELECT count(*) FROM article_triage").fetchone()[0], 1)

    def test_unavailable_sources_report_separately_and_batch_is_size_bounded(self):
        ids = self.articles(12)
        self.db.execute("UPDATE articles SET availability='gone' WHERE id=?", (ids[0],)); self.db.commit()
        request_backfill(self.db)
        batch = next_batch(self.db, self.cfg)
        self.assertEqual(progress(self.db)["unavailable"], 1)
        self.assertEqual(len(batch), 10)
        self.assertLessEqual(sum(len(b["input"]["body"]) + len(b["input"]["title"]) for b in batch), self.cfg["backfill"]["max_batch_chars"])

    def test_backfill_only_mode_does_not_start_six_agents_after_finishing(self):
        self.articles(2)
        request_backfill(self.db)
        provider = BatchProvider()
        with patch("observatory.ai.Gemini", return_value=provider):
            run_ai(self.db, None, self.cfg, backfill_only=True)
        self.assertEqual(progress(self.db)["completed"], 2)
        self.assertEqual(len(provider.calls), 1)

    def test_malformed_output_cannot_become_a_valid_cached_backfill(self):
        for output in ({}, {"articles": []}, {"articles": [None]}, {"articles": [{"id": "a", "version_hash": "v", "classification": []}]}):
            with self.subTest(output=output), self.assertRaises(ValueError):
                validated_output(output, "backfill")

    def test_truncated_model_output_retries_smaller_batches_without_marking_archived(self):
        self.articles(4)
        request_backfill(self.db)
        class TruncatedOnce(BatchProvider):
            truncated = False
            def generate(self, *args, **kwargs):
                if not self.truncated:
                    self.truncated = True
                    raise Deferred("TEST truncated", reduce_batch=True)
                return super().generate(*args, **kwargs)
        provider = TruncatedOnce()
        process_backfill(self.db, provider, self.cfg)
        self.assertEqual(progress(self.db)["completed"], 4)
        self.assertEqual([len(p["articles"]) for p in provider.calls], [2, 2])

    def test_repeated_invalid_evidence_is_reported_for_review_not_falsely_completed(self):
        self.articles(1)
        request_backfill(self.db)
        class InvalidQuote(BatchProvider):
            def generate(self, *args, **kwargs):
                result = super().generate(*args, **kwargs)
                result["articles"][0]["version_hash"] = "wrong-version"
                return result
        for _ in range(3):
            with self.assertRaises(Deferred):
                process_backfill(self.db, InvalidQuote(), self.cfg)
        p = progress(self.db)
        self.assertEqual(p["completed"], 0)
        self.assertEqual(p["remaining"], 0)
        self.assertEqual(p["needs_review"], 1)
        self.assertEqual(public_triage(self.db), [])

    def test_no_api_key_keeps_history_pending_without_fabricating_attribution(self):
        self.articles(2)
        request_backfill(self.db)
        with patch.dict("os.environ", {"GEMINI_API_KEY": ""}):
            run_ai(self.db, None, self.cfg, backfill_only=True)
        self.assertEqual(progress(self.db)["remaining"], 2)
        self.assertEqual(public_triage(self.db), [])

    def test_repeated_rejected_provider_outputs_stop_before_more_requests(self):
        from observatory.core import ROOT, now
        self.articles(1)
        request_backfill(self.db)
        template = (ROOT / "prompts/backfill.md").read_text(encoding="utf-8")
        for i in range(3):
            self.db.execute("INSERT INTO api_attempts(task_key,agent,round,model,template,input_hash,prompt,state,started_at) VALUES(?,'backfill',0,'TEST',?,'hash','PRIVATE_PROMPT','ValueError',?)", (str(i), template, now()))
        self.db.commit()
        provider = BatchProvider()
        with self.assertRaises(Deferred):
            process_backfill(self.db, provider, self.cfg)
        self.assertEqual(provider.calls, [])
        self.assertEqual(progress(self.db)["remaining"], 1)

    def test_operational_diagnostics_never_publish_model_text_or_prompt(self):
        import json
        from observatory.core import now
        from scripts.backfill_diagnostics import report
        raw = json.dumps({"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": json.dumps({"private": "PRIVATE_MODEL_TEXT"})}]}}]})
        self.db.execute("INSERT INTO api_attempts(task_key,agent,round,model,template,input_hash,prompt,state,started_at,response) VALUES('test','backfill',0,'TEST','template','hash','PRIVATE_PROMPT','ValueError',?,?)", (now(), raw))
        self.db.commit()
        diagnostic = json.dumps(report(self.db))
        self.assertNotIn("PRIVATE_MODEL_TEXT", diagnostic)
        self.assertNotIn("PRIVATE_PROMPT", diagnostic)
        self.assertIn('"shape": "invalid"', diagnostic)

    def test_valid_received_response_is_recovered_without_request_and_settled_once(self):
        import json
        from observatory.core import ROOT, jdump, now, quota_day
        self.articles(2)
        request_backfill(self.db)
        batch = next_batch(self.db, self.cfg)
        payload = {"articles": [b["input"] for b in batch]}
        result = BatchProvider().generate("", "backfill", 0, "", payload)
        raw = json.dumps({"modelVersion": "TEST", "usageMetadata": {"totalTokenCount": 100}, "candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": json.dumps(result)}]}}]})
        self.db.execute("INSERT INTO usage(day,requests,reserved_tokens) VALUES(?,1,5000)", (quota_day(),))
        self.db.execute("INSERT INTO api_attempts(task_key,agent,round,model,template,input_hash,prompt,response,state,started_at,reserved_tokens) VALUES('recover','backfill',0,'TEST',?,'hash',?,?,'ValueError',?,5000)", ((ROOT / "prompts/backfill.md").read_text(encoding="utf-8"), jdump(payload), raw, now()))
        self.db.commit()
        recover_received(self.db, self.cfg)
        self.assertEqual(progress(self.db)["completed"], 2)
        self.assertEqual(self.db.execute("SELECT state FROM api_attempts").fetchone()[0], "recovered")
        usage = dict(self.db.execute("SELECT * FROM usage").fetchone())
        self.assertEqual((usage["requests"], usage["tokens"], usage["reserved_tokens"]), (1, 100, 0))
        recover_received(self.db, self.cfg)
        self.assertEqual(dict(self.db.execute("SELECT * FROM usage").fetchone()), usage)
        self.assertEqual(self.db.execute("SELECT count(*) FROM agent_runs").fetchone()[0], 1)

    def test_wrapper_variants_and_extra_valid_people_preserve_evidence_validation(self):
        self.articles(1)
        request_backfill(self.db)
        batch = next_batch(self.db, self.cfg)
        result = BatchProvider().generate("", "backfill", 0, "", {"articles": [b["input"] for b in batch]})
        result["articles"][0]["people"] *= 5
        for wrapper in (result, result["articles"], {"results": result["articles"]}):
            prepared = prepare_batch(self.db, batch, validated_output(wrapper, "backfill"), self.cfg)
            self.assertEqual(len(prepared), 1)
        result["articles"][0]["people"][0]["quote"] = "來源不存在的姓名"
        prepared = prepare_batch(self.db, batch, result, self.cfg)
        self.assertTrue(all(p["quote"] in batch[0]["input"]["body"] for p in prepared[0][1]["people"]))

    def test_invalid_person_does_not_discard_other_verified_people_or_article_triage(self):
        self.articles(1)
        request_backfill(self.db)
        batch = next_batch(self.db, self.cfg)
        result = BatchProvider().generate("", "backfill", 0, "", {"articles": [b["input"] for b in batch]})
        result["articles"][0]["people"] += [{"name": "行政院", "scope": "reporter", "quote": "行政院"}, {"name": "王建強", "scope": "reporter", "quote": "王建強"}]
        prepared = prepare_batch(self.db, batch, result, self.cfg)
        self.assertEqual([p["name"] for p in prepared[0][1]["people"]], ["陳明"])
        self.assertEqual(prepared[0][1]["classification"], "routine_report")
        self.assertEqual(len(prepared[0][2]), 1)

    def test_batch_uses_remaining_budget_for_smaller_complete_sources_without_raising_cap(self):
        from observatory.core import ROOT, jdump, quota_day
        ids = self.articles(3)
        self.db.execute("UPDATE versions SET body=? WHERE article_id=?", ("陳明" + "活動內容" * 1400, ids[0])); self.db.commit()
        request_backfill(self.db)
        all_batch = next_batch(self.db, self.cfg)
        small = next(b for b in all_batch if b["article"]["id"] != ids[0])
        system = (ROOT / "prompts/common.md").read_text(encoding="utf-8") + "\n" + (ROOT / "CHARTER.md").read_text(encoding="utf-8") + "\n" + (ROOT / "prompts/backfill.md").read_text(encoding="utf-8")
        reserve = len((system + jdump({"articles": [small["input"]]})).encode("utf-8")) + self.cfg["ai"]["max_output_tokens"]
        self.db.execute("INSERT INTO usage(day,tokens) VALUES(?,?)", (quota_day(), self.cfg["ai"]["daily_token_limit"] - reserve - 1000)); self.db.commit()
        batch = next_batch(self.db, self.cfg)
        self.assertTrue(batch)
        self.assertNotIn(ids[0], [b["article"]["id"] for b in batch])
        self.assertTrue(all(b["input"]["complete_text"] for b in batch))

    def test_exhausted_budget_preserves_pending_and_does_not_call_provider(self):
        from observatory.core import quota_day
        self.articles(1)
        request_backfill(self.db)
        self.db.execute("INSERT INTO usage(day,tokens) VALUES(?,?)", (quota_day(), self.cfg["ai"]["daily_token_limit"])); self.db.commit()
        provider = BatchProvider()
        with self.assertRaises(Deferred):
            process_backfill(self.db, provider, self.cfg)
        self.assertEqual(provider.calls, [])
        self.assertEqual(progress(self.db)["remaining"], 1)

    def test_received_bad_quote_keeps_people_as_needs_context_without_double_charging(self):
        import json
        from observatory.ai import Gemini
        from observatory.core import ROOT
        ids = self.articles(2)
        request_backfill(self.db)
        batch = next_batch(self.db, self.cfg)
        payload = {"articles": [b["input"] for b in batch]}
        result = BatchProvider().generate("", "backfill", 0, "", payload)
        affected = result["articles"][0]["id"]
        result["articles"][0]["quote"] = "不存在於原文的節錄"
        class Transport:
            def request(self, *args, **kwargs):
                return json.dumps({"usageMetadata": {"totalTokenCount": 100}, "candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": json.dumps(result)}]}}]}), {}
        Gemini(self.db, Transport(), self.cfg, key="TEST_ONLY").generate("test", "backfill", 0, (ROOT / "prompts/backfill.md").read_text(encoding="utf-8"), payload)
        usage = dict(self.db.execute("SELECT * FROM usage").fetchone())
        recover_received(self.db, self.cfg)
        self.assertEqual(dict(self.db.execute("SELECT * FROM usage").fetchone()), usage)
        self.assertEqual(progress(self.db)["completed"], 2)
        uncertain = next(t for t in public_triage(self.db) if t["article_id"] == affected)
        self.assertEqual(uncertain["classification"], "needs_context")
        self.assertEqual(uncertain["scope"], "headline")
        self.assertEqual(self.db.execute("SELECT count(*) FROM person_mentions").fetchone()[0], 2)
        self.assertFalse(any(s["article_id"] == affected for s in public_screenings(self.db)))

    def test_person_headline_proof_does_not_change_reporter_screening_scope(self):
        self.item.update(title="陳明出席活動", body="陳明出席社區活動。")
        self.article()
        request_backfill(self.db)
        class PersonQuoteFallback(BatchProvider):
            def generate(self, *args, **kwargs):
                result = super().generate(*args, **kwargs)
                result["articles"][0]["people"][0]["quote"] = "陳明的不存在於原文的發言"
                return result
        process_backfill(self.db, PersonQuoteFallback(), self.cfg)
        self.assertEqual(progress(self.db)["completed"], 1)
        screening = public_screenings(self.db)[0]
        self.assertEqual(screening["scope"], "reporter")
        self.assertEqual(screening["excerpt"], self.item["body"])
        self.assertEqual(public_triage(self.db)[0]["scope"], "reporter")

    def test_old_fallback_scope_is_repaired_once_and_original_row_preserved(self):
        from observatory.core import now
        self.articles(1)
        article = dict(self.db.execute("SELECT * FROM articles").fetchone())
        self.db.execute("INSERT INTO article_triage(article_id,version_hash,classification,model_classification,reason,excerpt,scope,model,input_hash,created_at) VALUES(?,?,'needs_context','routine_report','以下節錄改用實際標題',?,'reporter','TEST','hash',?)", (article["id"], article["current_hash"], article["title"], now()))
        self.db.commit()
        fixed = public_triage(self.db)[0]
        self.assertEqual(fixed["scope"], "headline")
        self.assertEqual(fixed["classification"], "needs_context")
        self.assertEqual(self.db.execute("SELECT count(*) FROM article_triage").fetchone()[0], 2)
        public_triage(self.db)
        self.assertEqual(self.db.execute("SELECT count(*) FROM article_triage").fetchone()[0], 2)
