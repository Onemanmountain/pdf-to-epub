"""Furniture consumption policy and explicit implementation-only offline replay."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from engine.v050.document import digest, load_document
from engine.v060 import runner
from engine.v060.runtime_review import FURNITURE_POLICY
from tests.test_v060_layout import fixture
from tests.test_v060_runtime_review import options


def furniture_fixture(root):
    folder,_,_,_,contract=fixture(root)
    path=folder/"extracted/middle_json.json"
    data=json.loads(path.read_text(encoding="utf-8"))
    blocks=data["pages"][0]["blocks"]
    blocks.insert(0,dict(type="header",content="目录",bbox=[.4,.02,.6,.04]))
    blocks.append(dict(type="footer",content="3",bbox=[.8,.985,.82,.995]))
    path.write_text(json.dumps(data,ensure_ascii=False),encoding="utf-8")
    return folder,load_document(folder),contract


def response(prompt, *, explicit_false=False, status="edit", attack_body=False):
    request=json.loads(prompt.split("REQUEST=",1)[1])
    decisions=[]
    for target in request["targets"]:
        change=None
        selected=target["role"]=="furniture_candidate"
        if attack_body and target["role"]=="body":
            selected=True
        if selected and status=="edit":
            change=dict(role="running_header" if target["text"]=="目录" or attack_body else "running_footer")
            if explicit_false:
                change["omitted"]=False
        decisions.append(dict(source_id=target["source_id"],status=status if selected else "no_change",edits=[],
                              structure=change,reason="Synthetic visible furniture classification"))
    return dict(decisions=decisions,systemic=None,source_layouts=[],source_additions=[])


class FurniturePolicyAndResumeTests(unittest.TestCase):
    def test_nominated_role_only_classifications_omit_in_actual_epub_without_rewriting_raw(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            folder,doc,contract=furniture_fixture(root)
            result=runner.run(folder,root/"out",callback=lambda p,i,**k:response(p),**options(folder,doc,contract))
            self.assertTrue(result["package_verified"])
            self.assertEqual(result["runtime_evidence_summary"]["derived_policy_operations"],2)
            final=json.loads(Path(result["artifacts"]["final_plan"]).read_text(encoding="utf-8"))
            furniture=[b for b in final["blocks"] if b["page"]==0 and b["kind"] in {"header","footer"}]
            self.assertEqual(len(furniture),2)
            self.assertTrue(all(b["omitted"] for b in furniture))
            self.assertTrue(all(op["derived_policy"]["version"]==FURNITURE_POLICY for op in final["operations"] if op.get("derived_policy")))
            ledger=json.loads(Path(result["outputs"]["sources"]).read_text(encoding="utf-8"))
            self.assertTrue(all(next(row for row in ledger["blocks"] if row["source_id"]==b["source_id"])["disposition"]=="furniture_omitted" for b in furniture))
            self.assertTrue(all(not b["omitted"] for b in final["blocks"] if b["role"] in {"heading","body","footnote"}))
            paid=json.loads((root/"out/review/attempts/000001.json").read_text(encoding="utf-8"))
            self.assertTrue(all("omitted" not in (v["structure"] or {}) for v in json.loads(paid["raw"])["decisions"]))
            self.assertEqual(load_document(folder),doc)

    def test_explicit_keep_uncertain_no_change_and_ordinary_body_do_not_gain_implicit_deletion(self):
        for variant in (dict(explicit_false=True),dict(status="uncertain"),dict(status="no_change"),dict(attack_body=True)):
            with self.subTest(variant=variant),tempfile.TemporaryDirectory() as tmp:
                root=Path(tmp)
                folder,doc,contract=furniture_fixture(root)
                result=runner.run(folder,root/"out",callback=lambda p,i,**k:response(p,**variant),make_epub=False,**options(folder,doc,contract))
                self.assertEqual(result["runtime_evidence_summary"]["derived_policy_operations"],0)
                final=json.loads(Path(result["artifacts"]["final_plan"]).read_text(encoding="utf-8"))
                self.assertTrue(all(not b["omitted"] for b in final["blocks"] if b["page"]==0))

    def test_manual_role_only_decisions_keep_the_original_two_field_semantics(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            folder,doc,contract=furniture_fixture(root)
            kwargs=options(folder,doc,contract)
            from engine.v050.review import _prompt, plan_tasks
            from engine.v060.local import prepare
            plan=prepare(doc)
            task=next(t for t in plan_tasks(doc,plan,0,include_low=True,review_pages=[0]) if t["task_id"]==kwargs["task_ids"][0])
            manual={task["task_id"]:dict(reviewer="synthetic manual",evidence="synthetic original image",
                                        response={k:v for k,v in response(_prompt(task,plan["blocks"])).items() if k in {"decisions","systemic"}})}
            result=runner.run(folder,root/"out",manual_decisions=manual,make_epub=False,**kwargs)
            self.assertEqual(result["runtime_evidence_summary"]["derived_policy_operations"],0)
            final=json.loads(Path(result["artifacts"]["final_plan"]).read_text(encoding="utf-8"))
            self.assertTrue(all(not b["omitted"] for b in final["blocks"] if b["page"]==0))

    def test_explicit_implementation_update_replays_without_callbacks_and_preserves_old_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            folder,doc,contract=furniture_fixture(root)
            code=root/"synthetic-version.py"
            code.write_text("old implementation",encoding="utf-8")
            original_inventory=runner.dependency_inventory
            def inventory():
                result=original_inventory()
                result["files"]["engine/v060/runtime_review.py"]=dict(path=str(code),sha256=digest(code.read_bytes()))
                return result
            kwargs=options(folder,doc,contract)
            calls=[]
            def callback(prompt,images,**extra):
                calls.append(1)
                return response(prompt)
            with patch.object(runner,"dependency_inventory",side_effect=inventory):
                first=runner.run(folder,root/"out",callback=callback,make_epub=False,**kwargs)
                old_job=(root/"out/job.json").read_bytes()
                old_unit={p.name:p.read_bytes() for p in (root/"out/review/units").glob("*.json")}
                protected={p:p.read_bytes() for base in (root/"out/review/attempts",Path(first["artifacts"]["directory"])) for p in base.rglob("*") if p.is_file()}
                code.write_text("updated implementation",encoding="utf-8")
                with self.assertRaisesRegex(ValueError,"identity differs"):
                    runner.run(folder,root/"out",callback=callback,make_epub=False,**kwargs)
                result=runner.run(folder,root/"out",callback=callback,make_epub=False,resume_implementation_update=True,**kwargs)
                self.assertEqual(len(calls),1,"Explicit replay must not call even the supplied callback")
                self.assertEqual(result["costs"]["new_project_api_calls"],0)
                self.assertEqual(result["costs"]["project_api_calls"],1)
                self.assertEqual(result["costs"]["reserved_output_tokens"],512)
                audit=result["implementation_update_replay"]["migration"]
                migration=json.loads(Path(audit["path"]).read_text(encoding="utf-8"))
                self.assertEqual(Path(migration["previous_job"]["path"]).read_bytes(),old_job)
                for name,data in old_unit.items():
                    self.assertEqual((Path(migration["snapshot_directory"])/"review/units"/name).read_bytes(),data)
                self.assertTrue(all(p.read_bytes()==data for p,data in protected.items()))
                self.assertEqual(migration["changes"][0]["path"],"engine/v060/runtime_review.py")
                # A cache miss is pending, and cannot spend the original budget.
                for p in (root/"out/review/units").glob("*.json"):
                    p.unlink()
                paid=root/"out/review/attempts/000001.json"
                attempt=json.loads(paid.read_text(encoding="utf-8"))
                attempt.update(status="started",raw=None)
                paid.write_text(json.dumps(attempt,ensure_ascii=False),encoding="utf-8")
                before=paid.read_bytes()
                replay=runner.run(folder,root/"out",callback=callback,make_epub=False,resume_implementation_update=True,**kwargs)
                self.assertEqual(len(calls),1)
                self.assertEqual(paid.read_bytes(),before)
                self.assertTrue(any(p["status"]=="previous_failure_or_interruption" for p in replay["pending_review"]))

    def test_migration_rejects_every_non_source_identity_difference(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            folder,doc,contract=furniture_fixture(root)
            result=runner.run(folder,root/"out",title="Synthetic identity",contract=contract,make_epub=False)
            original=result["identity"]
            allowed=copy.deepcopy(original)
            allowed["dependencies"]["files"]["engine/v060/runner.py"]["sha256"]="f"*64
            self.assertEqual(len(runner._implementation_update(original,allowed)),1)
            variants=[lambda x:x["configuration"].update(max_calls=2),lambda x:x.update(input_digest="changed"),
                lambda x:x["dependencies"]["python"].update(executable_sha256="changed"),
                lambda x:x["dependencies"]["packages"].update(PyMuPDF="changed"),
                lambda x:x["dependencies"]["files"]["engine/v060/runner.py"].update(path="other path"),
                lambda x:x["dependencies"]["files"].pop("engine/v060/runner.py"),
                lambda x:x["dependencies"]["files"]["scripts/v060_compare.py"].update(sha256="changed"),
                lambda x:x["acceptance_contract"].update(sha256="changed"),
                lambda x:x["configuration"].update(transport_identity=dict(adapter="different"))]
            for mutate in variants:
                changed=copy.deepcopy(allowed)
                mutate(changed)
                with self.assertRaises(ValueError):
                    runner._implementation_update(original,changed)

    def test_explicit_replay_preserves_received_attempt_bytes_on_success_and_validation_failure(self):
        for corrupt in (False,True):
            with self.subTest(corrupt=corrupt),tempfile.TemporaryDirectory() as tmp:
                root=Path(tmp)
                folder,doc,contract=furniture_fixture(root)
                calls=[]
                def callback(prompt,images,**kwargs):
                    calls.append(1)
                    return response(prompt)
                kwargs=options(folder,doc,contract)
                runner.run(folder,root/"out",callback=callback,make_epub=False,**kwargs)
                for unit in (root/"out/review/units").glob("*.json"):
                    unit.unlink()
                path=root/"out/review/attempts/000001.json"
                attempt=json.loads(path.read_text(encoding="utf-8"))
                attempt["status"]="response_received"
                if corrupt:
                    attempt["request"]["images"][0]["width"]+=1
                path.write_text(json.dumps(attempt,ensure_ascii=False),encoding="utf-8")
                original=path.read_bytes()
                result=runner.run(folder,root/"out",callback=callback,make_epub=False,
                                  resume_implementation_update=True,**kwargs)
                self.assertEqual(path.read_bytes(),original)
                self.assertEqual(len(calls),1)
                self.assertEqual(result["costs"]["new_project_api_calls"],0)
                self.assertEqual(result["runtime_evidence_summary"]["derived_policy_operations"],0 if corrupt else 2)


if __name__=="__main__":
    unittest.main()
