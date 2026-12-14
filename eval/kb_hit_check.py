"""快速检查知识库检索命中率 Hit@3（只用标准库）。"""
import csv, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8")
from assistant import kb_search

rows = list(csv.DictReader(open(Path(__file__).parent / "kb_questions_draft.csv", encoding="utf-8-sig")))
ans = [r for r in rows if r["expected_behavior"].startswith("答复")]
esc = [r for r in rows if not r["expected_behavior"].startswith("答复")]
hit = 0; miss = []
for r in ans:
    exp = set(x.strip() for x in r["expected_doc_ids"].split(";") if x.strip())
    got = [h["doc_id"] for h in kb_search.search(r["question"], 3)["hits"]]
    if exp & set(got): hit += 1
    else: miss.append((r["qid"], r["question"][:30], exp, got))
nohit_esc = sum(1 for r in esc if not kb_search.search(r["question"], 3)["hits"])
print(f"Hit@3 = {hit}/{len(ans)} = {hit/len(ans):.1%}；转人工题无命中 {nohit_esc}/{len(esc)}")
for m in miss: print("MISS", m)
if "-v" in sys.argv:
    for r in esc:
        print("ESC", r["qid"], [ (h['doc_id'], h['score']) for h in kb_search.search(r['question'],3)['hits']])
