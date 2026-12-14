"""知识库检索：BM25，按中文字二元组切词，纯 Python，无额外依赖。

切块：每篇文档按二级标题切；“常见问题”里的每组问答单独成块。
打分：BM25 + 标题和关键词命中加权。分数低于阈值视为无命中。
"""
from __future__ import annotations

import math
import re
from collections import Counter
from functools import lru_cache

from .paths import KB_DOCS
from .settings import DEMO

MIN_SCORE = 6.0  # 低于此分视为无命中；用 eval/kb_questions 调过
K1, B = 1.5, 0.75
_CJK = re.compile(r"[一-鿿]+")
_ASCII = re.compile(r"[A-Za-z0-9]+")
STOP = set("的了吗呢啊吧么是在我你他她它们这那个有和与及或就都也还要会能可以怎么如何什么哪里为什么请问一下")


def tokenize(text: str) -> list[str]:
    toks = []
    for run in _CJK.findall(text):
        run = "".join(ch for ch in run if ch not in STOP) or run
        if len(run) == 1:
            toks.append(run)
        toks.extend(run[i:i + 2] for i in range(len(run) - 1))
    toks.extend(w.lower() for w in _ASCII.findall(text) if len(w) > 1)
    return toks


def _parse_front(raw: str) -> tuple[dict, str]:
    meta, body = {}, raw
    if raw.startswith("---"):
        end = raw.find("\n---", 3)
        head, body = raw[3:end], raw[end + 4:]
        for line in head.splitlines():
            if ":" not in line:
                continue
            k, v = line.split(":", 1)
            k, v = k.strip(), v.split("#")[0].strip() if not v.strip().startswith("{") else v.strip()
            if k in ("keywords", "related"):
                meta[k] = [x.strip().strip("'\"") for x in v.strip("[]").split(",") if x.strip()]
            elif k == "video":
                t = re.search(r'title:\s*"([^"]*)"', v)
                lk = re.search(r'link:\s*"([^"]*)"', v)
                meta[k] = {"title": t.group(1) if t else "", "link": lk.group(1) if lk else ""}
            else:
                meta[k] = v.strip("'\"")
    return meta, body


@lru_cache(maxsize=1)
def _index():
    chunks = []
    for p in sorted(KB_DOCS.glob("*.md")):
        meta, body = _parse_front(p.read_text(encoding="utf-8"))
        doc = {"doc_id": meta.get("id", p.stem), "title": meta.get("title", p.stem),
               "category": meta.get("category", ""), "keywords": meta.get("keywords", []),
               "link": meta.get("link", ""), "video": meta.get("video"), "related": meta.get("related", [])}
        for sec in re.split(r"\n(?=## )", body):
            sec = sec.strip()
            if not sec:
                continue
            name = sec.splitlines()[0].lstrip("# ").strip()
            if name.startswith("常见问题"):
                qas = re.split(r"\n(?=\*\*问[:：])", sec)
                for qa in qas[1:] if len(qas) > 1 else qas:
                    chunks.append({**doc, "section": "常见问题", "text": qa.strip()})
            else:
                chunks.append({**doc, "section": name, "text": sec})
    toks = [tokenize(c["title"] + " " + " ".join(c["keywords"]) + " " + c["text"]) for c in chunks]
    df = Counter(t for ts in toks for t in set(ts))
    avgdl = sum(map(len, toks)) / max(len(toks), 1)
    return chunks, toks, df, avgdl


def search(query: str, top_k: int = 3) -> dict:
    chunks, toks, df, avgdl = _index()
    q = tokenize(query)
    if not q:
        return {"query": query, "hits": [], "note": "问题太短，无法检索。"}
    N = len(chunks)
    scored = []
    for c, ts in zip(chunks, toks):
        tf = Counter(ts)
        s = 0.0
        for t in set(q):
            if t not in tf:
                continue
            idf = math.log(1 + (N - df[t] + 0.5) / (df[t] + 0.5))
            s += idf * tf[t] * (K1 + 1) / (tf[t] + K1 * (1 - B + B * len(ts) / avgdl))
        title_toks = set(tokenize(c["title"]))
        kw_toks = set(tokenize(" ".join(c["keywords"])))
        s += 1.5 * len(set(q) & title_toks) + 1.0 * len(set(q) & kw_toks)
        scored.append((s, c))
    scored.sort(key=lambda x: -x[0])
    hits, seen = [], set()
    for s, c in scored:
        if s < MIN_SCORE or c["doc_id"] in seen:
            continue
        seen.add(c["doc_id"])
        snippet = re.sub(r"\s+", " ", c["text"].replace("**", ""))[:260]
        hit = {"doc_id": c["doc_id"], "title": c["title"], "section": c["section"],
               "snippet": snippet, "link": c["link"], "score": round(s, 2)}
        if c.get("video") and c["video"].get("link"):
            hit["video"] = c["video"]
        rel = _related(c.get("related") or [])
        if rel:
            hit["related"] = rel
        hits.append(hit)
        if len(hits) >= top_k:
            break
    note = (("回答时附上最相关的一篇文档链接。" if DEMO else
             "知识库内容为模拟、未经人工核验；回答时附上最相关的一篇文档链接。") if hits else
            "知识库没有找到相关内容。不要自行编造操作步骤，请告诉用户查不到，并询问是否登记问题或转人工。")
    return {"query": query, "hits": hits, "note": note}


def _related(ids: list[str]) -> list[dict]:
    """文档头里 related 指向的配套文档，比如链路总览图表，供回答时附一个“相关资料”。"""
    out = []
    for i in ids:
        p = KB_DOCS / f"{i}.md"
        if p.exists():
            meta, _ = _parse_front(p.read_text(encoding="utf-8"))
            out.append({"doc_id": i, "title": meta.get("title", i), "link": meta.get("link", "")})
    return out


def get_doc(doc_id: str) -> dict | None:
    p = KB_DOCS / f"{doc_id}.md"
    if not p.exists():
        return None
    meta, body = _parse_front(p.read_text(encoding="utf-8"))
    return {"doc_id": doc_id, "title": meta.get("title"), "link": meta.get("link"),
            "video": meta.get("video"), "related": _related(meta.get("related", [])), "content": body.strip()}
