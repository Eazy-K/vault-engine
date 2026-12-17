"""Speed fixes must not change results: keyword scoring vs the old per-pair _matches,
embedding batches, and a single parse of embeddings.json."""
from __future__ import annotations

import math
import sys
import unittest
from io import StringIO
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_ollama_isolation import FakeOllama, _Vault, graph  # noqa: E402

TOKENS = ["login", "logins", "status", "class", "classes", "boxes", "box", "case", "cases",
          "dosya", "dosyalar", "dosyanin", "kitab", "kitap", "kitabi", "metin", "metni",
          "sehir", "sehri", "git", "gits", "api", "apis", "watches", "watch", "ab", "abc",
          "reposu", "repo", "notlari", "not", "quizzes", "us", "bonus", "bonuses"]


def old_score(note, query_tokens, body_weight=1.0):
    fields = [(graph.KEYWORD_WEIGHT, note.keywords), (2.0, note.id_tokens)]
    if body_weight:
        fields.append((body_weight, note.body_tokens))
    total = 0.0
    for q in query_tokens:
        total += max((w for w, toks in fields if any(graph._matches(q, t) for t in toks)),
                     default=0.0)
    return total


class TestScoreEquivalence(unittest.TestCase):
    def make(self, kw, ids, body):
        return graph.Note(id="n", path=Path("n.md"), title="n", meta={}, body="",
                          keywords=set(kw), id_tokens=set(ids), body_tokens=set(body))

    def test_every_token_pair(self):
        for t in TOKENS:
            note = self.make([t], [], [])
            for q in TOKENS:
                with self.subTest(q=q, t=t):
                    self.assertEqual(graph.score(note, [q]), old_score(note, [q]))

    def test_mixed_notes_and_weights(self):
        note = self.make(TOKENS[:10], TOKENS[10:20], TOKENS[20:])
        for bw in (0.0, 0.3, 1.0):
            for i in range(len(TOKENS)):
                q = TOKENS[i:i + 4] + ["zzz"]
                self.assertEqual(graph.score(note, q, bw), old_score(note, q, bw))

    def test_replaced_or_grown_set_is_seen(self):
        note = self.make(["login"], [], [])
        self.assertEqual(graph.score(note, ["logins"]), old_score(note, ["logins"]))
        note.keywords.add("status")
        self.assertEqual(graph.score(note, ["status"]), graph.KEYWORD_WEIGHT)
        note.keywords = {"class"}
        self.assertEqual(graph.score(note, ["classes"]), graph.KEYWORD_WEIGHT)
        self.assertEqual(graph.score(note, ["status"]), 0.0)


class TestBatching(_Vault):
    def test_requests_are_ceil_n_over_batch(self):
        n = 300
        for i in range(n):
            self.note(f"n{i:03d}", f"- chunk {i}")
        fake = FakeOllama()
        cache, qvec, err = self.refresh(fake, query=None)
        total = sum(len(v["vectors"]) for v in cache["notes"].values())
        self.assertEqual(len(fake.requests), math.ceil(total / graph.EMBED_BATCH))
        self.assertTrue(all(len(r) <= graph.EMBED_BATCH for r in fake.requests))
        self.assertEqual(len(cache["notes"]), n)
        self.assertIn(f"{total}/{total} chunks", err)

    def test_small_refresh_prints_nothing(self):
        for i in range(100):
            self.note(f"n{i:03d}", f"- chunk {i}")
        self.assertEqual(self.refresh(FakeOllama())[2], "")

    def test_query_rides_in_the_last_batch(self):
        for i in range(100):
            self.note(f"n{i:03d}", f"- chunk {i}")
        fake = FakeOllama()
        _, qvec, _ = self.refresh(fake, query="the query")
        self.assertIsNotNone(qvec)
        self.assertEqual(sum(r.count("the query") for r in fake.requests), 1)
        self.assertEqual(fake.requests[-1][-1], "the query")

    def test_bad_chunk_in_a_later_batch_is_isolated(self):
        for i in range(100):
            self.note(f"n{i:03d}", f"- chunk {i}" + (" BAD" if i == 90 else ""))
        fake = FakeOllama(refuse=lambda t: "BAD" in t)
        cache, qvec, _ = self.refresh(fake)
        self.assertIsNotNone(qvec)
        self.assertEqual(len(cache["notes"]), 100)
        self.assertEqual(cache["notes"]["n090"].get("skipped"), [0])  # lost, others fine
        self.assertTrue(cache["notes"]["n089"]["vectors"])

    def test_interrupt_keeps_finished_batches(self):
        for i in range(150):
            self.note(f"n{i:03d}", f"- chunk {i}")
        real, calls = FakeOllama(), []

        def fake(req, timeout=None):
            if not str(getattr(req, "full_url", req)).endswith("/api/tags"):
                calls.append(1)
                if len(calls) == 3:
                    raise KeyboardInterrupt
            return real(req, timeout)

        with mock.patch.object(graph.urllib.request, "urlopen", side_effect=fake), \
             redirect_stderr(StringIO()), self.assertRaises(KeyboardInterrupt):
            graph.refresh_embeddings(graph.Graph(self.paths), None)
        saved = graph.load_state_json(self.paths.embed_cache)
        self.assertGreaterEqual(len(saved["notes"]), 2 * graph.EMBED_BATCH - 2)
        self.assertLess(len(saved["notes"]), 150)
        fake2 = FakeOllama()
        cache, _, _ = self.refresh(fake2, query=None)
        self.assertEqual(len(cache["notes"]), 150)
        self.assertLess(len(fake2.sent), 150)  # only the rest was embedded again


class TestSingleParse(_Vault):
    def test_one_json_parse_per_call_and_memo_across_calls(self):
        self.note("a", "- one")
        self.refresh(FakeOllama())
        real = graph.json.loads
        parses = []

        def counting(text, *a, **k):
            if isinstance(text, str) and '"notes"' in text:  # the cache file, not Ollama JSON
                parses.append(1)
            return real(text, *a, **k)

        with mock.patch.object(graph.json, "loads", side_effect=counting):
            self.refresh(FakeOllama())
        self.assertEqual(len(parses), 1)
        graph.EMBED_MEMO = {}
        self.addCleanup(setattr, graph, "EMBED_MEMO", None)
        self.refresh(FakeOllama())
        parses.clear()
        with mock.patch.object(graph.json, "loads", side_effect=counting):
            _, qvec, _ = self.refresh(FakeOllama())
        self.assertEqual(len(parses), 0)  # the second eval-style call reuses the dict
        self.assertIsNotNone(qvec)

    def test_memo_sees_an_edited_file(self):
        self.note("a", "- one")
        graph.EMBED_MEMO = {}
        self.addCleanup(setattr, graph, "EMBED_MEMO", None)
        self.refresh(FakeOllama())
        self.note("a", "- one changed and longer")
        fake = FakeOllama()
        cache, _, _ = self.refresh(fake)
        self.assertTrue(any("changed" in t for t in fake.sent))


if __name__ == "__main__":
    unittest.main()
