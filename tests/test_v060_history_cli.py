import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import pymupdf

from engine.v050.document import digest, load_document
from engine.v050.review import plan_tasks
from engine.v050.runner import run as legacy_run
from engine.v060.__main__ import main
from engine.v060.history import replay
from engine.v060.local import prepare
from engine.v060.runner import run
from tests.test_v060_runner import fixture


class HistoryAndEntryTests(unittest.TestCase):
    def build_legacy(self, root, structure=None, unchanged=False):
        folder, contract=fixture(root,damaged=True)
        original=load_document(folder)
        initial=prepare(original)
        task=next(t for t in plan_tasks(original,initial,0) if t["kind"]=="damaged_text")
        image=root/"manual.png"
        image.write_bytes(b"synthetic manual evidence")
        answer=dict(decisions=[dict(source_id=sid,status="no_change" if unchanged else "edit",
            edits=[] if structure or unchanged else [dict(old="�",new="原")],structure=structure,
            reason="Synthetic test original-image evidence.") for sid in task["source_ids"]],systemic=None)
        manual={task["task_id"]:dict(reviewer="synthetic reviewer",evidence=f"Physical page 1; original PNG={image}; SHA256={digest(image.read_bytes())}; original PDF SHA256={original['input_hashes']['pdf']}",response=answer)}
        path=root/"manual.json"
        path.write_text(json.dumps(manual,ensure_ascii=False),encoding="utf-8")
        legacy_run(folder,root/"legacy",title="synthetic",sample_pages=0,seed=0,make_epub=False,manual_decisions=manual)
        return folder,contract,original,path,task

    def test_valid_old_h_replayed_offline_and_wrong_input_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            folder,contract,original,path,task=self.build_legacy(root)
            with patch("engine.v050.review.render_images",side_effect=AssertionError("no rendering/request")):
                receipt=replay(original,prepare(original),root/"legacy",path,root/"migration",seed=0)
            self.assertEqual(receipt["classification"][0]["status"],"applicable")
            self.assertEqual(receipt["model_calls"],0)
            self.assertTrue(any(op["origin"]=="manual" for op in receipt["reviewed"]["operations"]))
            broken=copy.deepcopy(original)
            broken["input_digest"]="another-input"
            with self.assertRaisesRegex(ValueError,"identity"):
                replay(broken,prepare(original),root/"legacy",path,root/"rejected",seed=0)

    def test_legacy_exact_structure_already_auto_satisfied_is_not_conflict(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            _,_,original,path,task=self.build_legacy(root,structure=dict(role="heading",level=1))
            current=prepare(original)
            target=next(b for b in current["blocks"] if b["source_id"] in task["source_ids"])
            target.update(role="heading",level=1)
            receipt=replay(original,current,root/"legacy",path,root/"migration",seed=0)
            self.assertEqual(receipt["classification"][0]["status"],"already_satisfied_by_automatic")
            self.assertFalse(receipt["pending"])

    def test_legacy_no_change_cannot_close_changed_new_role(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            _,_,original,path,task=self.build_legacy(root,unchanged=True)
            current=prepare(original)
            next(b for b in current["blocks"] if b["source_id"] in task["source_ids"]).update(role="heading")
            receipt=replay(original,current,root/"legacy",path,root/"migration",seed=0)
            self.assertNotIn(task["task_id"],receipt["eligible_task_ids"])

    def test_hash_only_historical_image_receipt_resolves_exact_bytes_in_legacy_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            _,_,original,path,task=self.build_legacy(root,unchanged=True)
            values=json.loads(path.read_text(encoding="utf-8"))
            values[task["task_id"]]["evidence"]="Original image PNG SHA256="+digest((root/"manual.png").read_bytes())
            path.write_text(json.dumps(values),encoding="utf-8")
            receipt=replay(original,prepare(original),root/"legacy",path,root/"migration",seed=0)
            self.assertFalse(receipt["pending"])
            self.assertTrue(receipt["evidence_files"])

    def test_wrong_explicit_image_path_is_not_rescued_by_same_hash_elsewhere(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            _,_,original,path,task=self.build_legacy(root,unchanged=True)
            values=json.loads(path.read_text(encoding="utf-8"))
            values[task["task_id"]]["evidence"]=f"Original PNG={root/'missing.png'} SHA256="+digest((root/"manual.png").read_bytes())
            path.write_text(json.dumps(values),encoding="utf-8")
            receipt=replay(original,prepare(original),root/"legacy",path,root/"migration",seed=0)
            self.assertEqual(receipt["pending"][0]["status"],"unresolved")

    def test_historical_comma_json_and_explicit_hash_list_formats(self):
        for form in ("comma","json","list"):
            with self.subTest(form=form),tempfile.TemporaryDirectory() as tmp:
                root=Path(tmp)
                _,_,original,path,task=self.build_legacy(root,unchanged=True)
                image=root/"manual.png"
                hashed=digest(image.read_bytes())
                text=(f"PNG={image}, SHA256={hashed}" if form=="comma" else
                      "Images: "+json.dumps([dict(path=str(image),sha256=hashed)]) if form=="json" else
                      "Image evidence SHA256="+repr([hashed]))
                values=json.loads(path.read_text(encoding="utf-8"))
                values[task["task_id"]]["evidence"]=text
                path.write_text(json.dumps(values),encoding="utf-8")
                self.assertFalse(replay(original,prepare(original),root/"legacy",path,root/"migration",seed=0)["pending"])

    def test_invalid_cli_configuration_never_starts_ingest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            _,contract=fixture(root)
            base=["--pdf","does-not-need-to-exist.pdf","--outdir",str(root/"out"),"--title","test","--contract",str(contract)]
            for extra in (["--passes","wrong"],["--input-token-estimate-budget","-1"],["--legacy-dir","legacy"],["--augmentation","missing"],
                          ["--review","nous"]):
                with self.subTest(extra=extra),patch("engine.v060.__main__.ingest") as ingest:
                    with self.assertRaises(SystemExit):
                        main(base+extra)
                    ingest.assert_not_called()

    def test_fake_callback_failures_remain_budgeted_and_are_not_retried(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            folder,contract=fixture(root,damaged=True)
            calls=[]
            def failed(*args,**kwargs):
                calls.append(1)
                raise RuntimeError("synthetic request failure")
            images=lambda document,task:[dict(page=p,base64_png="aGVsbG8=",width=10,height=10) for p in task["pages"]]
            options=dict(title="test",contract=contract,make_epub=False,callback=failed,model="fake",max_calls=1,
                         max_output_tokens=100,per_call_output_tokens=100,image_loader=images,transport_identity=dict(adapter="synthetic-test"))
            first=run(folder,root/"out",**options)
            second=run(folder,root/"out",**options)
            self.assertEqual(len(calls),1)
            self.assertEqual(first["costs"]["unknown_usage_calls"],1)
            self.assertEqual(second["costs"]["new_project_api_calls"],0)
            self.assertEqual(second["costs"]["project_api_cost"],"unknown")

    def test_ingest_invocation_cost_changes_do_not_change_stable_resume_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            folder,contract=fixture(root)
            parsed=root/"parse-receipt.json"
            parsed.write_text('{"synthetic":"fixed parser identity"}',encoding="utf-8")
            record=dict(input_folder=str(folder),parse_receipt=str(parsed),elapsed_seconds=12,new_ocr_calls=1,
                        resource_cost="unknown",invocation_receipt="first")
            first=run(folder,root/"out",title="test",contract=contract,make_epub=False,ingest_receipt=record)
            second=run(folder,root/"out",title="test",contract=contract,make_epub=False,
                       ingest_receipt=dict(record,elapsed_seconds=.1,new_ocr_calls=0,invocation_receipt="second"))
            self.assertEqual(first["identity"],second["identity"])
            self.assertEqual(first["costs"]["new_ocr_calls"],1)
            self.assertEqual(second["costs"]["new_ocr_calls"],0)

    def test_legacy_coverage_keeps_explicit_scopes_new_manual_uncertainty_and_scope_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            folder=root/"input"
            extracted=folder/"extracted"
            extracted.mkdir(parents=True)
            with pymupdf.open() as pdf:
                for _ in range(5):
                    pdf.new_page()
                pdf.save(folder/"original.pdf")
            text="这是保留原字的长段落，"*14
            rows=[dict(page_idx=0,blocks=[]),dict(page_idx=1,blocks=[
                dict(type="paragraph_title",content="章节",level=1,bbox=[.1,.1,.8,.15]),
                dict(type="text",content=text,bbox=[.1,.2,.8,.9])]),
                dict(page_idx=2,blocks=[dict(type="text",content=text+"。",bbox=[.1,.2,.8,.7])])]
            for page in (3,4):
                rows.append(dict(page_idx=page,blocks=[dict(type="header",content="独有页眉"+str(page),bbox=[.3,.08,.6,.1]),
                    dict(type="text",content=text+"。",bbox=[.1,.2,.8,.7])]))
            (extracted/"middle_json.json").write_text(json.dumps(dict(pages=rows)),encoding="utf-8")
            (extracted/"markdown.md").write_text(text+"\n\n"+text+"。",encoding="utf-8")
            original=load_document(folder)
            auto=prepare(original)
            tasks=plan_tasks(original,auto,0,include_low=True)
            blank=next(t for t in tasks if t["kind"]=="unparsed_page")
            manual_task=next(t for t in tasks if t["kind"]=="uncertain_furniture" and t["page"]==3)
            ordinary=next(t for t in tasks if t["kind"]=="uncertain_furniture" and t["page"]==4)
            mapping={manual_task["task_id"]:dict(reviewer="synthetic",evidence="Synthetic current evidence remains unclear.",
                response=dict(decisions=[dict(source_id=sid,status="uncertain",edits=[],structure=None,reason="synthetic unclear")
                    for sid in manual_task["source_ids"]],systemic=None))}
            legacy=root/"legacy"
            (legacy/"review").mkdir(parents=True)
            for name in ("job.json","local-plan.json","review/review-result.json"):
                (legacy/name).write_text("{}",encoding="utf-8")
            manual_path=root/"old-manual.json"
            manual_path.write_text("{}",encoding="utf-8")
            contract=root/"contract.md"
            contract.write_text("synthetic",encoding="utf-8")
            fake_history=dict(eligible_task_ids=[blank["task_id"],manual_task["task_id"]],
                original_tasks={t["task_id"]:t for t in tasks}, reviewed=dict(blocks=auto["blocks"],operations=[]),
                classification=[],pending=[],evidence_files={})
            called=[]
            def callback(prompt,images,**kwargs):
                request=json.loads(prompt.split("\nREQUEST=",1)[1])
                called.append(request["task"]["task_id"])
                return dict(decisions=[dict(source_id=t["source_id"],status="no_change",edits=[],structure=None,reason="synthetic checked")
                    for t in request["targets"]],systemic=None)
            options=dict(title="synthetic",contract=contract,make_epub=False,sample_pages=0,manual_decisions=mapping,
                legacy_dir=legacy,legacy_manual=manual_path,legacy_seed=0,callback=callback,model="fake",max_calls=2,
                max_output_tokens=200,per_call_output_tokens=100,transport_identity=dict(adapter="synthetic"),
                image_loader=lambda doc,task:[dict(page=p,base64_png="aGVsbG8=",width=1,height=1) for p in task["pages"]])
            with patch("engine.v060.runner.replay",return_value=fake_history):
                first=run(folder,root/"out",review_pages=[2],review_boundaries=[1],**options)
                second=run(folder,root/"out",**options)
            self.assertEqual(len(called),2,"only the explicitly requested page and matched low boundary may request")
            self.assertNotIn(ordinary["task_id"],called)
            self.assertEqual(first["identity"],second["identity"],"saved scopes survive omitted flags")
            self.assertTrue(any(p.get("task_id")==manual_task["task_id"] and p["status"]=="uncertain" for p in second["pending_review"]))
            self.assertEqual(second["costs"]["new_project_api_calls"],0)


if __name__=="__main__":
    unittest.main()
