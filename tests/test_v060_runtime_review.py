"""Synthetic runtime protocol checks; no external transport or OCR."""
import copy
import base64
import json
from pathlib import Path
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from unittest.mock import patch

from engine.v050.document import digest, load_document
from engine.v050.review import plan_tasks, _requested_scopes, _same_scope, run_review
from engine.v060.local import prepare
from engine.v060.runner import run
from engine.v060.runtime_review import RuntimeProtocol
from tests.test_v060_layout import fixture, save, XHTML


def response_for(prompt, document, *, layout=True, addition=True):
    request = json.loads(prompt.split("REQUEST=",1)[1])
    body = document["blocks"][1]
    following = document["blocks"][2]
    text = body["text"]
    response = dict(decisions=[dict(source_id=sid,status="no_change",edits=[],structure=None,
        reason="Synthetic request-bound image fixture") for sid in request["task"]["source_ids"]],systemic=None,
        source_layouts=[],source_additions=[])
    if layout:
        response["source_layouts"] = [dict(source_id=body["source_id"], image_index=0,
            breaks=[dict(before=text[:i].rsplit("\n",1)[-1],after=text[i+1:].split("\n",1)[0])
                    for i,c in enumerate(text) if c=="\n"], reason="Synthetic separate paragraph layout")]
    if addition:
        response["source_additions"] = [dict(physical_page=1,bbox=[.15,.902,.8,.909],literal="补入的续行。",
            image_index=0,reason="Synthetic one-line omission",anchors=dict(
                after=dict(source_id=body["source_id"],literal=text.split("\n")[-1]),
                before=dict(source_id=following["source_id"],literal=following["text"])),
            relation=dict(kind="continue",anchor_source_id=body["source_id"],separator=""))]
    return response


def options(folder, document, contract):
    planned = prepare(document)
    tasks = plan_tasks(document,planned,0,include_low=True,review_pages=[0])
    scope = _requested_scopes(document,planned["blocks"],[0])[0]
    task = next(t for t in tasks if _same_scope(t,scope))
    return dict(title="Synthetic runtime protocol",contract=contract,sample_pages=0,review_pages=[0],
                task_ids=[task["task_id"]],model="synthetic-model",max_calls=1,max_output_tokens=512,
                per_call_output_tokens=512,transport_identity=dict(adapter="synthetic test callback"))


class RuntimeReviewTests(unittest.TestCase):
    def test_model_extensions_reach_actual_epub_with_notes_original_sources_and_cached_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            folder,document,_,_,contract=fixture(root)
            original=copy.deepcopy(document)
            calls=[]
            def callback(prompt,images,**kwargs):
                calls.append(kwargs)
                return dict(raw=json.dumps(response_for(prompt,document),ensure_ascii=False),
                            usage=dict(prompt_tokens=12,completion_tokens=23))
            kwargs=options(folder,document,contract)
            first=run(folder,root/"out",callback=callback,**kwargs)
            first_receipt=(root/"out/attempts/000001.json").read_bytes()
            first_md=Path(first["outputs"]["markdown"]).read_bytes()
            second=run(folder,root/"out",callback=callback,**kwargs)
            self.assertEqual(len(calls),1)
            self.assertEqual(first["identity"],second["identity"])
            self.assertEqual(first_md,Path(second["outputs"]["markdown"]).read_bytes())
            self.assertEqual(first_receipt,(root/"out/attempts/000001.json").read_bytes())
            self.assertEqual(second["costs"]["new_project_api_calls"],0)
            self.assertEqual(second["costs"]["project_api_calls"],1)
            self.assertEqual(second["evaluation_layer"],"A")
            self.assertEqual(second["execution_origin"],"runtime_model")
            self.assertEqual(second["runtime_evidence_summary"]["ordinary_reviewed_units"],1)
            self.assertEqual(second["manual_evidence_summary"]["manual_augmentation_sources"],0)
            self.assertEqual(second["manual_evidence_summary"]["manual_layout_breaks"],0)
            self.assertEqual(second["runtime_evidence_summary"]["layout_breaks"],2)
            self.assertEqual(second["runtime_evidence_summary"]["added_sources"],1)
            self.assertTrue(second["package_verified"])
            ledger=json.loads(Path(second["outputs"]["sources"]).read_text(encoding="utf-8"))
            self.assertEqual(ledger["runtime_model_source_count"],1)
            self.assertEqual(ledger["runtime_model_layout_breaks"],2)
            self.assertEqual(ledger["manual_source_count"],0)
            additions=[b for b in ledger["blocks"] if b.get("origin")=="runtime_model"]
            self.assertEqual(len(additions),1)
            self.assertEqual(additions[0]["runtime_provenance"]["attempt_number"],1)
            self.assertTrue(Path(additions[0]["evidence"]["path"]).read_bytes().startswith(b"\x89PNG"))
            md=Path(second["outputs"]["markdown"]).read_text(encoding="utf-8")
            for row in ledger["blocks"]:
                if "span" in row:
                    self.assertEqual(digest(md[slice(*row["span"])]),row["rendered_sha256"])
            paragraphs=[]
            with zipfile.ZipFile(second["outputs"]["epub"]) as archive:
                for name in archive.namelist():
                    if name.endswith(".xhtml"):
                        paragraphs.extend(ET.fromstring(archive.read(name)).iter(XHTML+"p"))
            question=next(p for p in paragraphs if "开头提问" in "".join(p.itertext()))
            final=next(p for p in paragraphs if "回答的末尾" in "".join(p.itertext()))
            self.assertEqual([a.get("href") for a in question.iter(XHTML+"a") if a.get("role")=="doc-noteref"],["#fn1"])
            self.assertIn("但补入的续行。后半句继续。","".join(final.itertext()))
            self.assertEqual(load_document(folder),original)

    def test_invalid_extension_rejects_ordinary_edit_atomically_and_does_not_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            folder,doc,_,_,contract=fixture(root)
            calls=[]
            def callback(prompt,images,**kwargs):
                calls.append(1)
                response=response_for(prompt,doc,addition=False)
                target=next(d for d in response["decisions"] if d["source_id"]==doc["blocks"][1]["source_id"])
                target.update(status="edit",edits=[dict(old="开头",new="修改")])
                return response
            kwargs=options(folder,doc,contract)
            result=run(folder,root/"out",callback=callback,make_epub=False,**kwargs)
            final=json.loads(Path(result["artifacts"]["final_plan"]).read_text(encoding="utf-8"))
            self.assertEqual(final["blocks"][1]["text"],doc["blocks"][1]["text"])
            self.assertTrue(any(p["status"]=="rejected" for p in result["pending_review"]))
            result=run(folder,root/"out",callback=callback,make_epub=False,**kwargs)
            self.assertEqual(len(calls),1)
            self.assertEqual(result["costs"]["reserved_output_tokens"],512)
            self.assertEqual(result["costs"]["unknown_usage_calls"],1)

    def test_out_of_scope_images_offsets_anchors_slots_and_protected_continue_reject(self):
        mutations=[
            lambda r:r["source_layouts"][0]["breaks"][0].update(offset=3),
            lambda r:r["source_layouts"][0]["breaks"][0].update(before="不存在"),
            lambda r:r["source_layouts"][0].update(image_index=1),
            lambda r:r["source_additions"][0].update(physical_page=2),
            lambda r:r["source_additions"][0].update(bbox=[.1,.2,1.1,.3]),
            lambda r:r["source_additions"].append(copy.deepcopy(r["source_additions"][0])),
            lambda r:r["source_additions"][0]["anchors"]["after"].update(literal="错误锚"),
            lambda r:r["source_additions"][0].update(literal="开头提问"),
            lambda r:r["source_additions"][0].update(page_end="true"),
        ]
        for mutate in mutations:
            with self.subTest(mutate=mutate), tempfile.TemporaryDirectory() as tmp:
                root=Path(tmp)
                folder,doc,_,_,contract=fixture(root)
                def callback(prompt,images,**kwargs):
                    response=response_for(prompt,doc)
                    mutate(response)
                    return response
                result=run(folder,root/"out",callback=callback,make_epub=False,**options(folder,doc,contract))
                self.assertEqual(result["runtime_evidence_summary"]["added_sources"],0)
                self.assertEqual(result["runtime_evidence_summary"]["layout_breaks"],0)
                self.assertTrue(any(p["status"]=="rejected" for p in result["pending_review"]))
                self.assertFalse(list((root/"out/review/units").glob("*.json")))

    def test_failure_and_process_interruption_reserve_budget_without_automatic_retry(self):
        for failure in (RuntimeError,KeyboardInterrupt):
            with self.subTest(failure=failure),tempfile.TemporaryDirectory() as tmp:
                root=Path(tmp)
                folder,doc,_,_,contract=fixture(root)
                calls=[]
                def callback(prompt,images,**kwargs):
                    calls.append(1)
                    raise failure("Synthetic transport failure")
                kwargs=options(folder,doc,contract)
                if failure is KeyboardInterrupt:
                    with self.assertRaises(KeyboardInterrupt):
                        run(folder,root/"out",callback=callback,make_epub=False,**kwargs)
                else:
                    run(folder,root/"out",callback=callback,make_epub=False,**kwargs)
                resumed=run(folder,root/"out",callback=callback,make_epub=False,**kwargs)
                self.assertEqual(len(calls),1)
                self.assertEqual(resumed["costs"]["project_api_calls"],1)
                self.assertEqual(resumed["costs"]["new_project_api_calls"],0)
                self.assertEqual(resumed["costs"]["reserved_output_tokens"],512)
                self.assertEqual(resumed["costs"]["unknown_usage_calls"],1)
                self.assertTrue(any(p["status"]=="previous_failure_or_interruption" for p in resumed["pending_review"]))

    def test_runtime_manual_collision_rejected_and_legacy_protocol_remains_optional(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            folder,doc,manifest,path,contract=fixture(root)
            expected=save(path,manifest)
            result=run(folder,root/"out",callback=lambda p,i,**kw:response_for(p,doc,addition=False),
                layout_decisions=path,layout_decisions_sha256=expected,make_epub=False,**options(folder,doc,contract))
            self.assertEqual(result["manual_evidence_summary"]["manual_layout_breaks"],2)
            self.assertEqual(result["runtime_evidence_summary"]["layout_breaks"],0)
            self.assertTrue(any("manual-covered" in p.get("reason","") for p in result["pending_review"]))
            legacy=run_review(doc,prepare(doc),root/"legacy",sample_pages=0)
            self.assertNotIn("extensions",legacy)

    def test_page_start_independent_addition_uses_actual_double_anchor_and_preserves_navigation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            folder,doc,_,_,contract=fixture(root)
            def callback(prompt,images,**kwargs):
                response=response_for(prompt,doc,layout=False,addition=False)
                first=doc["blocks"][0]
                response["source_additions"]=[dict(physical_page=1,bbox=[.1,.02,.8,.08],literal="页首缺失独立行。",
                    image_index=0,reason="Synthetic page-start independent line",page_start=True,
                    anchors=dict(after=None,before=dict(source_id=first["source_id"],literal=first["text"])),
                    relation=dict(kind="independent"))]
                return response
            result=run(folder,root/"out",callback=callback,**options(folder,doc,contract))
            self.assertTrue(result["package_verified"])
            self.assertEqual(result["runtime_evidence_summary"]["added_sources"],1)
            self.assertIn("页首缺失独立行。",Path(result["outputs"]["markdown"]).read_text(encoding="utf-8"))
            self.assertEqual(result["outputs"]["navigation_count"],1)

    def test_empty_page_can_receive_one_bounded_line_without_invented_anchors(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            folder,_,_,_,contract=fixture(root)
            path=folder/"extracted/middle_json.json"
            raw=json.loads(path.read_text(encoding="utf-8"))
            raw["pages"][1]["blocks"]=[]
            path.write_text(json.dumps(raw,ensure_ascii=False),encoding="utf-8")
            doc=load_document(folder)
            def callback(prompt,images,**kwargs):
                request=json.loads(prompt.split("REQUEST=",1)[1])
                self.assertEqual(request["task"]["source_ids"],[])
                return dict(decisions=[],systemic=None,source_layouts=[],source_additions=[dict(physical_page=2,
                    bbox=[.1,.2,.8,.3],literal="空源页的一条可见遗漏。",image_index=0,reason="Synthetic bounded unmapped-page line",
                    anchors=dict(after=None,before=None),page_start=True,page_end=True,relation=dict(kind="independent"))])
            planned=prepare(doc)
            tasks=plan_tasks(doc,planned,0,include_low=True,review_pages=[1])
            scope=_requested_scopes(doc,planned["blocks"],[1])[0]
            selected=next(t["task_id"] for t in tasks if _same_scope(t,scope))
            kwargs=options(folder,doc,contract)
            kwargs.update(review_pages=[1],task_ids=[selected])
            result=run(folder,root/"out",callback=callback,**kwargs)
            self.assertEqual(result["runtime_evidence_summary"]["added_sources"],1)
            self.assertTrue(result["package_verified"])

    def test_cached_extension_rejects_changed_request_without_new_paid_attempt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            folder,doc,_,_,contract=fixture(root)
            calls=[]
            def callback(prompt,images,**kwargs):
                calls.append(1)
                return response_for(prompt,doc,addition=False)
            kwargs=options(folder,doc,contract)
            run(folder,root/"out",callback=callback,make_epub=False,**kwargs)
            path=root/"out/review/attempts/000001.json"
            attempt=json.loads(path.read_text(encoding="utf-8"))
            import pymupdf
            image=attempt["request"]["images"][0]
            pix=pymupdf.Pixmap(base64.b64decode(image["base64_png"]))
            pix.clear_with(32)
            image["base64_png"]=base64.b64encode(pix.tobytes("png")).decode("ascii")
            path.write_text(json.dumps(attempt,ensure_ascii=False),encoding="utf-8")
            resumed=run(folder,root/"out",callback=callback,make_epub=False,**kwargs)
            self.assertEqual(len(calls),1)
            self.assertEqual(resumed["runtime_evidence_summary"]["layout_breaks"],0)
            self.assertTrue(any("exact original request/response" in p.get("reason","") for p in resumed["pending_review"]))

    def test_budget_exhausted_makes_no_image_or_callback_request_and_plain_model_edit_is_counted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            folder,doc,_,_,contract=fixture(root)
            def never(*args,**kwargs):
                self.fail("Budget exhaustion must happen before image loading or callback")
            kwargs=options(folder,doc,contract)
            kwargs["max_output_tokens"]=511
            result=run(folder,root/"budget",callback=never,image_loader=never,make_epub=False,**kwargs)
            self.assertEqual(result["costs"]["project_api_calls"],0)
            self.assertTrue(any(p["status"]=="budget_exhausted" for p in result["pending_review"]))
            def edit(prompt,images,**kwargs):
                response=response_for(prompt,doc,layout=False,addition=False)
                target=next(d for d in response["decisions"] if d["source_id"]==doc["blocks"][1]["source_id"])
                target.update(status="edit",edits=[dict(old="开头",new="起始")])
                return response
            kwargs=options(folder,doc,contract)
            result=run(folder,root/"plain",callback=edit,make_epub=False,**kwargs)
            self.assertEqual(result["execution_origin"],"runtime_model")
            self.assertEqual(result["runtime_evidence_summary"]["ordinary_reviewed_units"],1)
            self.assertEqual(result["runtime_evidence_summary"]["ordinary_operations"],1)
            self.assertEqual(result["manual_evidence_summary"]["current_manual_review_units"],0)

    def test_received_response_before_unit_commit_recovers_or_rejects_changed_request_without_retry(self):
        from engine.v050 import review as shared
        for corrupt in (False,True):
            with self.subTest(corrupt=corrupt),tempfile.TemporaryDirectory() as tmp:
                root=Path(tmp)
                folder,doc,_,_,contract=fixture(root)
                calls=[]
                def callback(prompt,images,**kwargs):
                    calls.append(1)
                    return response_for(prompt,doc,addition=False)
                original_save=shared._save
                def interrupted_save(path,value):
                    if Path(path).parent.name=="units":
                        raise OSError("Synthetic process/disk interruption before unit commit")
                    return original_save(path,value)
                kwargs=options(folder,doc,contract)
                with patch("engine.v050.review._save",side_effect=interrupted_save):
                    run(folder,root/"out",callback=callback,make_epub=False,**kwargs)
                attempt_path=root/"out/review/attempts/000001.json"
                attempt=json.loads(attempt_path.read_text(encoding="utf-8"))
                self.assertEqual(attempt["status"],"response_received")
                if corrupt:
                    attempt["request"]["images"][0]["width"]+=1
                    attempt_path.write_text(json.dumps(attempt,ensure_ascii=False),encoding="utf-8")
                result=run(folder,root/"out",callback=callback,make_epub=False,**kwargs)
                self.assertEqual(len(calls),1)
                self.assertEqual(result["runtime_evidence_summary"]["layout_breaks"],0 if corrupt else 2)
                if corrupt:
                    self.assertTrue(any("pre-request receipt" in p.get("reason","") for p in result["pending_review"]))

    def test_runtime_addition_stacks_after_four_explicit_manual_sources_without_reclassifying_them(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            folder,doc,layout,_,contract=fixture(root)
            rows=[b for b in doc["blocks"] if b["page"]==0]
            anchor=lambda b:dict(source_id=b["source_id"],text_sha256=digest(b["text"]))
            items=[]
            for i,left in enumerate(rows):
                right=rows[i+1] if i+1<len(rows) else None
                items.append(dict(evidence_id=f"manual-{i}",origin="manual_original_image",reviewer="synthetic",
                    physical_page=1,bbox=[.1,.3+i*.1,.8,.32+i*.1],literal=f"已授权人工来源{i}",
                    evidence=layout["items"][0]["evidence"],anchors=dict(after=anchor(left),before=anchor(right) if right else None),
                    page_end=right is None,relation=dict(kind="independent")))
            manifest=dict(schema="v060_manual_augmentation_v1",parent_input_digest=doc["input_digest"],
                          pdf_sha256=doc["input_hashes"]["pdf"],items=items)
            path=root/"manual-additions.json"
            expected=save(path,manifest)
            def callback(prompt,images,**kwargs):
                result=response_for(prompt,doc,layout=False,addition=False)
                first=doc["blocks"][0]
                result["source_additions"]=[dict(physical_page=1,bbox=[.1,.02,.8,.08],literal="运行模型新增行。",
                    image_index=0,reason="Synthetic runtime line independent of manual work",page_start=True,
                    anchors=dict(after=None,before=dict(source_id=first["source_id"],literal=first["text"])),relation=dict(kind="independent"))]
                return result
            # Select the full augmented page by explicit scope; no task-ID guess.
            kwargs=options(folder,doc,contract)
            kwargs["task_ids"]=None
            result=run(folder,root/"out",callback=callback,augmentation=path,augmentation_sha256=expected,make_epub=False,**kwargs)
            self.assertEqual(result["execution_origin"],"mixed")
            self.assertEqual(result["manual_evidence_summary"]["manual_augmentation_sources"],4)
            self.assertEqual(result["runtime_evidence_summary"]["added_sources"],1)
            ledger=json.loads(Path(result["outputs"]["sources"]).read_text(encoding="utf-8"))
            self.assertEqual(ledger["manual_source_count"],4)
            self.assertEqual(ledger["runtime_model_source_count"],1)

    def test_external_manifests_cannot_claim_internally_generated_runtime_model_provenance(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            folder,doc,manifest,path,contract=fixture(root)
            manifest["items"][0]["origin"]="runtime_model"
            expected=save(path,manifest)
            with self.assertRaisesRegex(ValueError,"external layout manifests"):
                run(folder,root/"layout",title="Synthetic forged runtime origin",contract=contract,
                    layout_decisions=path,layout_decisions_sha256=expected,make_epub=False)
            fake=dict(schema="v060_runtime_augmentation_v1",parent_input_digest=doc["input_digest"],
                      base_input_digest=doc["input_digest"],pdf_sha256=doc["input_hashes"]["pdf"],items=[])
            path=root/"fake-runtime-augmentation.json"
            expected=save(path,fake)
            with self.assertRaisesRegex(ValueError,"external augmentation manifests"):
                run(folder,root/"augment",title="Synthetic forged runtime origin",contract=contract,
                    augmentation=path,augmentation_sha256=expected,make_epub=False)


if __name__ == "__main__":
    unittest.main()
