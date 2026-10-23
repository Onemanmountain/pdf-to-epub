"""Private, reproducible offline pilot; accepted output is a comparator, not truth."""
from __future__ import annotations
import argparse, difflib, hashlib, html, json, random, re, sys, time, unicodedata
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
BOOKS={
 "long":dict(name="漫长的革命",accepted="book-rebuild-20-long-continuation-resumed",seed=20261019,
 challenge={26:"unclear punctuation and footnotes",50:"damaged glyph and footnotes",71:"Latin apostrophe and footnotes",97:"quoted document title",161:"duplicate character and indentation"}),
 "art":dict(name="读书的方法与艺术",accepted="book-rebuild-11-art-content-resumed",seed=20261020,
 challenge={12:"contents and running header",114:"Latin text at physical seam",150:"missing title identity",159:"original name variants",182:"missing title identity"})}
def digest(p): return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def flatten(v):
 if isinstance(v,str):return v
 if isinstance(v,list):return "".join(flatten(x) for x in v)
 return flatten(v.get("content","")) if isinstance(v,dict) else ""
def choose_pages(count,challenge,seed):
 choices=random.Random(seed).sample([p for p in range(15,count-5) if p not in challenge],5)
 rows=[dict(physical_page=p,selection="challenge",split="development",reason=why) for p,why in challenge.items()]
 rows += [dict(physical_page=p,selection="fixed_random",split="development" if i<2 else "holdout",reason="Chosen before looking at differences/detector output; not claimed unflagged.") for i,p in enumerate(choices)]
 return sorted(rows,key=lambda r:r["physical_page"])
def category(a,b):
 if a==b:return "unchanged"
 if re.fullmatch(r"[①-⑳*]",a.strip()) and re.fullmatch(r"\[\^[0-9]+\]:?",b.strip()):return "footnote_markup"
 if not a.strip() and re.fullmatch(r"[\s*#>-]+",b) and "\n" in b:return "layout_markup"
 if re.sub(r"\s+","",a)==re.sub(r"\s+","",b):return "whitespace_only"
 letters=lambda s:"".join(c for c in s if not c.isspace() and not unicodedata.category(c).startswith("P"))
 return "punctuation_or_whitespace" if letters(a)==letters(b) else "glyph_or_representation_candidate"
def changes(a,b):
 return [dict(operation=tag,old=a[x:y],new=b[u:v],old_span=[x,y],new_span=[u,v],context_before=a[max(0,x-18):x],context_after=a[y:y+18],category=category(a[x:y],b[u:v]),status="unverified_diff_not_error_truth") for tag,x,y,u,v in difflib.SequenceMatcher(None,a,b,autojunk=False).get_opcodes() if tag!="equal"]
def iou(a,b):
 if not a or not b:return 0
 inter=max(0,min(a[2],b[2])-max(a[0],b[0]))*max(0,min(a[3],b[3])-max(a[1],b[1]))
 union=(a[2]-a[0])*(a[3]-a[1])+(b[2]-b[0])*(b[3]-b[1])-inter
 return inter/union if union>0 else 0
def records(raw,accepted,markdown,initial):
 original=[dict(index=i,kind=b.get("type","text"),bbox=b.get("bbox"),text=flatten(b.get("content","")).strip()) for i,b in enumerate(raw)]
 for b,source in zip(original,raw):
  b["initial_markdown_exact_occurrences"]=initial.count(b["text"]) if b["text"] else 0
  b["raw_content"]=source.get("content","")
  b["display_text"]="\n".join(flatten(v) for v in source.get("content",[])) if b["kind"]=="index" and isinstance(source.get("content"),list) else b["text"]
 final=[dict(source_id=b["source_id"],index=b.get("block_index"),kind=b.get("type"),role=b.get("role"),bbox=b.get("bbox"),state=b.get("state"),source_text=b.get("source_text",""),text=markdown[b["span"][0]:b["span"][1]] if b.get("span") else None,span=b.get("span")) for b in accepted]
 candidates=[]
 for a in original:
  matches=sorted([(iou(a["bbox"],b["bbox"]),i) for i,b in enumerate(final)],reverse=True)
  if matches and matches[0][0]>=.9:
   score,idx=matches[0];b=final[idx]
   if b["text"] is not None:candidates.append(dict(original_index=a["index"],accepted_source_id=b["source_id"],alignment="geometric_candidate_only",bbox_iou=score,category=category(a["text"],b["text"]),changes=changes(a["text"],b["text"])))
 return original,final,candidates
def html_report(manifest,out):
 esc=lambda s:html.escape(str(s));cards=[]
 review=json.loads((out/"visual-review.json").read_text(encoding="utf-8")) if (out/"visual-review.json").exists() else {}
 for row in manifest["samples"]:
  data=json.loads((out/row["data"]).read_text(encoding="utf-8"))
  raw="\n\n".join(f"[{b['index']} {b['kind']}] {b.get('display_text',b['text'])}" for b in data["original_blocks"])
  final="\n\n".join(f"[{b['index']} {b['role']} {b['state']}] {b['text'] if b['text'] is not None else '[no output span]'}" for b in data["accepted_blocks"])
  local="\n\n".join(f"[{b.get('order')} {b.get('role')}] {b.get('text','')}" for b in data.get("local_blocks",[]) if not b.get("omitted")) or "Not yet run."
  found=[f for f in review.get("findings",[]) if f["book"]==row["book"] and f["physical_page"]==row["physical_page"]]
  columns="".join(f"<article><h3>{title}</h3><pre>{esc(value)}</pre></article>" for title,value in [("MinerU raw blocks",raw),("v0.5 local draft",local),("v0.4 accepted comparator",final)])
  cards.append(f'<section id="{row["sample_id"]}"><h2>{esc(row["title"])} · physical p{row["physical_page"]} · {row["split"]}</h2><p>{esc(row["reason"])}</p><a href="{row["image"]}" target="_blank"><img src="{row["image"]}" loading="lazy" alt="Original PDF page"></a><div class="columns">{columns}</div><details><summary>Candidate differences (not correctness labels)</summary><pre>{esc(json.dumps(data["difference_candidates"],ensure_ascii=False,indent=2))}</pre></details><h3>Image-based review</h3><pre>{esc(json.dumps(found,ensure_ascii=False,indent=2)) if found else "Pending visual inspection."}</pre></section>')
 style="body{font:16px/1.65 system-ui,sans-serif;color:#17233a;background:#f1f4f8;margin:24px}section{background:white;padding:24px;margin:28px 0;border-radius:10px}img{display:block;max-width:100%;width:850px;margin:auto}.columns{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:20px}pre{white-space:pre-wrap;overflow-wrap:anywhere;font:14px/1.7 system-ui,sans-serif}article{background:#f6f8fb;padding:16px}summary{cursor:pointer}@media(max-width:1000px){.columns{grid-template-columns:1fr}}"
 (out/"comparison.html").write_text('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>v0.5 offline pilot</title><style>'+style+'</style><h1>v0.5.0 原图对照样本</h1><p>原图是判断依据；v0.4 accepted 仅作比较。随机页在查看差异前固定，holdout 不用于调整规则。差异统计不是正确率。本对照生成脚本不调用外部 API；独立定向复核的请求以另存账本为准。assistant 看图及本地运行有独立成本。</p>'+"".join(cards)+"</html>",encoding="utf-8")
def build(out,dpi=180,with_local=False):
 import pymupdf
 started=time.monotonic();out.mkdir(parents=True,exist_ok=True)
 code_paths=[Path(__file__).resolve(),*(ROOT/"engine/v050").glob("*.py")]
 code_hashes={str(p.relative_to(ROOT)):digest(p) for p in code_paths}
 manifest=dict(code_hashes=code_hashes,version="v050_pilot_v1",selection_locked_before_review=True,page_number_convention="physical_page is one-based; source page is zero-based",api_requests=0,cost_scope="This offline comparison generator only; separate targeted-review runs may call external APIs. Excludes assistant review and local compute.",samples=[],inputs={},local_enabled=with_local)
 for key,spec in BOOKS.items():
  folder=ROOT/"runs/v040-20261014/original-inputs"/spec["name"];pdf=next(folder.glob("*.pdf"))
  middle=folder/"extracted/middle_json.json";initial=folder/"extracted/markdown.md"
  accepted=ROOT/"runs/v040-20261015"/spec["accepted"]/"accepted"
  final_text=(accepted/"book.md").read_bytes().decode("utf-8");initial_text=initial.read_bytes().decode("utf-8")
  registry=json.loads((accepted/"book.md.sources.json").read_text(encoding="utf-8"))
  pages=json.loads(middle.read_text(encoding="utf-8"))["pages"];by_page={p["page_idx"]:p.get("blocks",[]) for p in pages};local=None
  if with_local:
   from engine.v050.document import load_document
   from engine.v050.local import prepare
   from engine.v050.paragraphs import inherit
   document=load_document(folder)
   local=inherit(document,prepare(document))
  paths=[pdf,middle,initial,accepted/"book.md",accepted/"book.md.sources.json"]
  manifest["inputs"][key]={str(p.relative_to(ROOT)):digest(p) for p in paths}
  with pymupdf.open(pdf) as doc:
   for selected in choose_pages(len(pages),spec["challenge"],spec["seed"]):
    p=selected["physical_page"]-1;stem=f"{key}-p{p+1:03}";image_path=out/"images"/(stem+".png");image_path.parent.mkdir(exist_ok=True)
    doc[p].get_pixmap(dpi=dpi).save(image_path)
    raw,final,diff=records(by_page[p],[b for b in registry["blocks"] if b["page"]==p],final_text,initial_text)
    row=dict(book=key,title=spec["name"],sample_id=stem,**selected,image=image_path.relative_to(out).as_posix(),data=stem+".json",image_sha256=digest(image_path),render_dpi=dpi)
    data=dict(**row,original_blocks=raw,accepted_blocks=final,difference_candidates=diff)
    if local is not None:data.update(local_blocks=[b for b in local["blocks"] if b["page"]==p],local_issues=[i for i in local["issues"] if i["page"]==p])
    (out/row["data"]).write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding="utf-8");manifest["samples"].append(row)
 manifest["code_stable_during_build"]={str(p.relative_to(ROOT)):digest(p) for p in code_paths}==code_hashes
 manifest.update(elapsed_seconds=time.monotonic()-started,sample_count=len(manifest["samples"]),holdout_count=sum(r["split"]=="holdout" for r in manifest["samples"]))
 from collections import Counter
 edit_counts=Counter();block_counts=Counter();original_count=accepted_count=aligned=0
 for row in manifest["samples"]:
  data=json.loads((out/row["data"]).read_text(encoding="utf-8"));original_count+=len(data["original_blocks"]);accepted_count+=len(data["accepted_blocks"])
  for candidate in data["difference_candidates"]:
   aligned+=1;block_counts[candidate["category"]]+=1
   edit_counts.update(edit["category"] for edit in candidate["changes"])
 summary=dict(samples=manifest["sample_count"],original_blocks=original_count,accepted_blocks=accepted_count,geometrically_aligned_present_blocks=aligned,candidate_block_categories=dict(block_counts),candidate_edit_categories=dict(edit_counts),warning="Difference categories are representation comparisons, not counts of true OCR errors. Unmatched sources and missing output require visual review.")
 (out/"comparison-summary.json").write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding="utf-8")
 (out/"manifest.json").write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding="utf-8");html_report(manifest,out);return manifest
def main():
 p=argparse.ArgumentParser();p.add_argument("--out",type=Path,default=ROOT/"runs/v050-20261019/pilot");p.add_argument("--dpi",type=int,default=180);p.add_argument("--with-local",action="store_true");a=p.parse_args()
 if not a.out.resolve().is_relative_to((ROOT/"runs").resolve()):raise SystemExit("Private book excerpts must stay under runs/.")
 r=build(a.out.resolve(),a.dpi,a.with_local);print(json.dumps({k:r[k] for k in ("sample_count","holdout_count","api_requests","elapsed_seconds")}))
if __name__=="__main__":main()

