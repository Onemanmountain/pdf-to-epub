"""Local review accounting remains distinct from paid external inference."""
import json
from pathlib import Path
import tempfile
import unittest

from engine.v060.runner import run
from tests.test_v060_runner import fixture


class LocalCostTests(unittest.TestCase):
    def test_backend_failure_stops_other_uncached_tasks_without_zeroing_unknown_usage(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);folder,contract=fixture(root,damaged=True);calls=[]
            # Two independent damaged pages exercise stopping the next request.
            import pymupdf
            middle=folder/'extracted/middle_json.json'
            raw=json.loads(middle.read_text(encoding='utf-8'))
            second=json.loads(json.dumps(raw['pages'][0]));second['page_idx']=1
            raw['pages'].append(second)
            middle.write_text(json.dumps(raw),encoding='utf-8')
            with pymupdf.open() as pdf:
                pdf.new_page();pdf.new_page();pdf.save(folder/'original.pdf')
            def callback(*args,**kwargs):
                calls.append(1)
                error=RuntimeError('backend unavailable')
                error.review_backend_unavailable=True
                raise error
            result=run(folder,root/'output',title='Backend failure',contract=contract,make_epub=False,
                       callback=callback,model='local',max_calls=10,max_output_tokens=5120,
                       per_call_output_tokens=512,sample_pages=3,
                       transport_identity=dict(provider='ollama',locality='local'))
            self.assertEqual(len(calls),1)
            self.assertEqual(result['costs']['unknown_usage_calls'],1)
            self.assertTrue(any(p['status']=='backend_unavailable' for p in result['pending_review']))

    def test_local_response_and_resume_keep_cost_origin_and_original_attempt(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            folder, contract = fixture(root, damaged=True)
            calls = []
            def callback(prompt, images, **kwargs):
                calls.append(1)
                request = json.loads(prompt.split("REQUEST=", 1)[1])
                return dict(raw=json.dumps(dict(decisions=[dict(source_id=sid,
                    status="uncertain", edits=[], structure=None, reason="Unreadable fixture")
                    for sid in request["task"]["source_ids"]], systemic=None)),
                    usage=dict(input_tokens=120, output_tokens=40))
            options = dict(title="Local cost fixture", contract=contract, make_epub=False,
                callback=callback, model="qwen2.5vl:7b", max_calls=1,
                max_output_tokens=512, per_call_output_tokens=512,
                transport_identity=dict(provider="ollama", locality="local", model_digest="fixture"))
            first = run(folder, root / "output", **options)
            saved = (root / "output/review/attempts/000001.json").read_bytes()
            second = run(folder, root / "output", **options)
            self.assertEqual(len(calls), 1)
            self.assertEqual(second["costs"]["local_model_calls"], 1)
            self.assertEqual(second["costs"]["external_api_calls"], 0)
            self.assertEqual(second["costs"]["new_local_model_calls"], 0)
            self.assertEqual(second["costs"]["known_tokens"], 160)
            self.assertEqual(second["costs"]["local_compute_cost"], "unknown")
            self.assertEqual(second["costs"]["project_api_cost"], 0)
            self.assertEqual(saved, (root / "output/review/attempts/000001.json").read_bytes())
            self.assertTrue(first["pending_review"])

    def test_failed_local_completion_keeps_normalized_usage_and_is_not_retried(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            folder, contract = fixture(root, damaged=True)
            calls = []
            def callback(*args, **kwargs):
                calls.append(1)
                error = ValueError("Local generation reached its output limit")
                error.review_response = dict(prompt_eval_count=90, eval_count=512, done_reason="length")
                error.review_usage = dict(input_tokens=90, output_tokens=512)
                raise error
            options = dict(title="Failed local fixture", contract=contract, make_epub=False,
                callback=callback, model="qwen2.5vl:7b", max_calls=1,
                max_output_tokens=512, per_call_output_tokens=512,
                transport_identity=dict(provider="ollama", locality="local"))
            run(folder, root / "output", **options)
            result = run(folder, root / "output", **options)
            self.assertEqual(len(calls), 1)
            self.assertEqual(result["costs"]["local_model_calls"], 1)
            self.assertEqual(result["costs"]["external_api_calls"], 0)
            self.assertEqual(result["costs"]["failed_calls"], 1)
            self.assertEqual(result["costs"]["known_tokens"], 602)
            self.assertEqual(result["costs"]["unknown_usage_calls"], 0)
            self.assertTrue(result["pending_review"])


if __name__ == "__main__":
    unittest.main()
