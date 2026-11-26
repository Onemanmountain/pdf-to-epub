import json
import unittest

from engine.v060.local_protocol import encode, decode


class CompactProtocolTests(unittest.TestCase):
    def request(self):
        return "review\ndecisions contains exactly one object per target:\nREQUEST=" + json.dumps({
            "task": {"source_ids": ["original-a", "original-b"]},
            "targets": [{"source_id": "original-a", "text": "original-b is literal text"},
                        {"source_id": "original-b", "role": "body", "text": "Exact original words.\nNext paragraph."}]})

    def payload(self):
        return dict(checked=[0, 1], decisions=[], systemic=None, source_layouts=[], source_additions=[])

    def test_identifiers_roundtrip_without_rewriting_text(self):
        prompt, schema, inverse = encode(self.request())
        request = json.loads(prompt.split("REQUEST=", 1)[1])
        self.assertEqual(request["targets"][0]["text"], "original-b is literal text")
        self.assertEqual(request["task"]["source_ids"], [0, 1])
        self.assertEqual(schema["properties"]["checked"]["maxItems"], 2)
        result = json.loads(decode(json.dumps(self.payload()), inverse))
        self.assertEqual([d["source_id"] for d in result["decisions"]], ["original-a", "original-b"])
        self.assertTrue(all(d["status"] == "no_change" for d in result["decisions"]))

    def test_missing_duplicate_unknown_and_boolean_confirmations_are_rejected(self):
        _, _, inverse = encode(self.request())
        for bad in ([0], [0, 0], [0, 2], [False, 1]):
            with self.subTest(checked=bad), self.assertRaises(ValueError):
                decode(json.dumps(dict(self.payload(), checked=bad)), inverse)

    def test_edits_and_layout_are_preserved_without_silent_repair(self):
        _, _, inverse = encode(self.request())
        payload = self.payload()
        payload["checked"] = [1]
        payload["decisions"] = [dict(source_id=0, status="edit", edits=[dict(old="same", new="same")],
                                    structure=None, reason="invalid noop is left for shared validator")]
        payload["source_layouts"] = [dict(boundary_id=0, image_index=0, reason="visual")]
        result = json.loads(decode(json.dumps(payload), inverse))
        self.assertEqual(result["decisions"][0]["edits"], payload["decisions"][0]["edits"])
        self.assertEqual(result["source_layouts"][0]["source_id"], "original-b")
        self.assertEqual(result["source_layouts"][0]["breaks"],
                         [dict(before="Exact original words.", after="Next paragraph.")])
        payload["source_layouts"][0]["boundary_id"] = 99
        with self.assertRaises(ValueError):
            decode(json.dumps(payload), inverse)

    def test_empty_page_is_not_invented_as_a_no_change_source(self):
        _, _, inverse = encode("x\nREQUEST=" + json.dumps(dict(task=dict(source_ids=[]), targets=[])))
        result = json.loads(decode(json.dumps(dict(self.payload(), checked=[])), inverse))
        self.assertEqual(result["decisions"], [])


if __name__ == "__main__":
    unittest.main()
