"""The public court library: 230 judgments, eight saved outputs, two retrieval profiles.

Evidence is always cited by sentence number in the clean_v1 text. Code, never the model, turns a
sentence number into a quotation and its offsets, so a quotation cannot be misremembered and
offsets are never carried from one text version to another.
"""
import json
import math
import re
import sqlite3
from collections import Counter, defaultdict
from functools import cached_property, lru_cache

import numpy as np

from .config import DATA, RUNTIME, jsonl

UNITS = ("metadata", "document_type", "ner", "citations", "rhetorical_roles", "extractive_summaries",
         "abstractive_summaries", "conclusions")
ROLE_HINT = {"ARG_PETITIONER": "a party's argument", "ARG_RESPONDENT": "a party's argument", "FAC": "facts",
             "PRE_RELIED": "precedent relied on", "PRE_NOT_RELIED": "precedent not relied on", "RLC": "lower court's ruling",
             "RPC": "this court's ruling", "RATIO": "this court's reasoning (ratio)", "ANALYSIS": "this court's analysis",
             "STA": "statute", "ISSUE": "issue framed", "PREAMBLE": "heading", "NONE": "unlabelled"}
WORD = re.compile(r"[a-z0-9]+")
STOP = set("a an and are as at be by for from has have in is it of on or that the this to was were which with not no "
           "vs v versus ltd limited pvt private co company corporation corpn m s ms messrs ors anr others another "
           "through state union india govt government p".split())


def words(text):
    return WORD.findall(text.lower())


def squash(text):
    return " ".join(words(text))


class BM25:
    def __init__(self, texts):
        self.tf = [Counter(w for w in words(t) if w not in STOP) for t in texts]
        self.length = np.array([sum(c.values()) or 1 for c in self.tf], dtype=float)
        self.post = defaultdict(list)
        for i, counts in enumerate(self.tf):
            for w, n in counts.items():
                self.post[w].append((i, n))
        self.n, self.avg = len(texts), self.length.mean() if len(texts) else 1

    def scores(self, query):
        out = np.zeros(self.n)
        for w in set(words(query)) - STOP:
            hits = self.post.get(w)
            if not hits:
                continue
            idf = math.log(1 + (self.n - len(hits) + 0.5) / (len(hits) + 0.5))
            for i, n in hits:
                out[i] += idf * n * 2.2 / (n + 1.2 * (0.25 + 0.75 * self.length[i] / self.avg))
        return out


class Library:
    @cached_property
    def judgments(self):
        return {d["document_id"]: d for d in jsonl(DATA / "documents/judgments.jsonl")}

    @cached_property
    def sentences(self):
        return {d["document_id"]: d["sentences"] for d in jsonl(DATA / "documents/sentences.jsonl")}

    @lru_cache(maxsize=8)
    def _unit(self, unit):
        return {d["document_id"]: d for d in jsonl(DATA / f"annotations/{unit}.jsonl")}

    def unit(self, unit, document_id):
        """One of the eight independent outputs, with its identity and source version."""
        if unit not in UNITS:
            raise KeyError(f"unknown unit '{unit}'; choose from {', '.join(UNITS)}")
        record = self._unit(unit).get(document_id)
        if not record:
            raise KeyError(f"no {unit} output for {document_id}")
        return {"unit_id": unit, **record}

    @lru_cache(maxsize=2)
    def _profile(self, profile):
        if profile not in ("plain", "metadata"):
            raise KeyError("profile must be 'plain' or 'metadata'")
        chunks = jsonl(DATA / f"rag/{profile}/chunks.jsonl")
        vectors = np.load(DATA / f"rag/{profile}/embeddings.npy", allow_pickle=False)
        vectors = vectors / np.linalg.norm(vectors, axis=1, keepdims=True)
        return chunks, vectors, BM25([c["embedding_text"] for c in chunks])

    def search(self, query, profile="plain", k=5, per_case=1):
        """Dense and keyword rankings fused by reciprocal rank. Keyword-only if the encoder is unavailable."""
        chunks, vectors, bm25 = self._profile(profile)
        lexical = np.argsort(-bm25.scores(query))[:60]
        fused = defaultdict(float)
        for rank, i in enumerate(lexical):
            fused[int(i)] += 1 / (60 + rank)
        from .encoder import encode
        vector, method = encode(query)
        if vector is not None:
            for rank, i in enumerate(np.argsort(-(vectors @ vector))[:60]):
                fused[int(i)] += 1.3 / (60 + rank)
        hits, seen = [], Counter()
        for i in sorted(fused, key=fused.get, reverse=True):
            chunk = chunks[i]
            family = self.judgments[chunk["document_id"]]["case_family_id"]
            if seen[family] >= per_case:
                continue
            seen[family] += 1
            hits.append({"document_id": chunk["document_id"], "chunk_id": chunk["chunk_id"], "score": round(fused[i], 5),
                         "title": self.judgments[chunk["document_id"]]["title"],
                         "date": self.judgments[chunk["document_id"]]["decision_date"],
                         "sentences": self.anchor_chunk(chunk)})
            if len(hits) == k:
                break
        return hits, ("dense+keyword" if vector is not None else "keyword only") + f" ({method})"

    def anchor_chunk(self, chunk):
        """Which clean_v1 sentences appear in a retrieval chunk. Matched by wording, not by offsets."""
        body = squash(chunk["text"])
        return [s["sentence_id"] for s in self.sentences[chunk["document_id"]]
                if len(s["text"]) > 40 and squash(s["text"]) in body]

    def passage(self, document_id, ids, spread=0):
        """Numbered sentences with their generated role labels, ready for a prompt."""
        if document_id not in self.sentences:
            raise KeyError(f"no judgment {document_id}")
        rows = self.sentences[document_id]
        wanted = {j for i in ids for j in range(i - spread, i + spread + 1)}
        roles = {r["sentence_id"]: r["label"] for r in self._unit("rhetorical_roles")[document_id]["data"]}
        return [{"s": r["sentence_id"], "role": roles.get(r["sentence_id"], "NONE"), "text": r["text"]}
                for r in rows if r["sentence_id"] in wanted]

    def quote(self, document_id, ids):
        """Exact text and offsets for cited sentence numbers, or None if any number does not exist."""
        rows = {r["sentence_id"]: r for r in self.sentences.get(document_id, [])}
        ids = sorted({int(i) for i in ids if str(i).isdigit()})
        if not ids or any(i not in rows for i in ids):
            return None
        judgment = self.judgments[document_id]
        return {"document_id": document_id, "source_version": "clean_v1", "title": judgment["title"],
                "date": judgment["decision_date"], "sentence_ids": ids,
                "spans": [[rows[i]["start"], rows[i]["end"]] for i in ids],
                "text": " ".join(rows[i]["text"] for i in ids), "source_text_sha256": judgment["text_sha256"]}

    def sentences_in(self, document_id, start, end):
        return [r["sentence_id"] for r in self.sentences.get(document_id, []) if r["start"] < end and r["end"] > start]

    # ---- citations
    @cached_property
    def _cite_index(self):
        """Reporter citations such as '(2009) 1 SCC 267' reduced to (year, volume, reporter, page)."""
        index = defaultdict(set)
        for doc_id, d in self.judgments.items():
            for key in reporter_keys(d.get("citations") or ""):
                index[key].add(doc_id)
        return index

    def follow(self, document_id):
        """Library judgments this one cites. A link needs a reporter match, or both parties plus a plausible year."""
        links, seen = [], set()
        for c in self.unit("citations", document_id)["data"]:
            if c.get("scope") != "cited_case":
                continue
            label = (squash(c.get("case_name") or ""), c.get("text"))
            if label in seen:
                continue
            seen.add(label)
            target, how = self.resolve(c.get("case_name"), c.get("text"), exclude=document_id)
            links.append({"cites": c.get("case_name") or c.get("text"), "reporter": c.get("text"),
                          "at_sentence": (c.get("evidence_ids") or [None])[0], "document_id": target, "resolved_by": how})
        return links

    def resolve(self, name, reporter, exclude=None):
        for key in reporter_keys(reporter or ""):
            found = self._cite_index.get(key, set()) - {exclude}
            if len(found) == 1:
                return next(iter(found)), "reporter citation"
        sides = re.split(r"\b(?:vs?\.?|versus)\b", name or "", maxsplit=1, flags=re.I)
        if len(sides) != 2:
            return None, "unresolved"
        left, right = (set(words(s)) - STOP for s in sides)
        year = next((int(y) for y in re.findall(r"\b(1[89]\d\d|20\d\d)\b", reporter or "")), None)
        found = []
        for doc_id, d in self.judgments.items():
            parts = re.split(r"\bvs?\.?\b", d["title"], maxsplit=1, flags=re.I)
            if doc_id == exclude or len(parts) != 2:
                continue
            a, b = (set(words(p)) - STOP for p in parts)
            strong = lambda x, y: bool(x and y) and len(x & y) / min(len(x), len(y)) >= 0.6  # noqa: E731
            # A side made only of words like "State" or "Union of India" cannot identify a case, so it must be empty on both.
            fits = (strong(left, a) or (not left and not a)) and (strong(right, b) or (not right and not b)) and (left or right)
            if fits and (year is None or abs(int(d["decision_date"][:4]) - year) <= 2):
                found.append(doc_id)
        families = {self.judgments[d]["case_family_id"] for d in found}
        return (found[0], "party names and year") if len(families) == 1 else (None, "ambiguous" if found else "not in library")


def reporter_keys(text):
    keys = set()
    for m in re.finditer(r"\(?(\d{4})\)?\s*\(?(\d{1,3})\)?\s*(SCC|SCR|SCALE)\s*\(?(\d{1,4})\)?", text.upper().replace("SSC", "SCC")):
        keys.add(m.groups())
    for m in re.finditer(r"AIR\s*(\d{4})\s*(SC|SUPREME COURT)\s*(\d{1,4})", text.upper()):
        keys.add((m[1], "", "AIR", m[3]))
    return keys


@lru_cache(maxsize=1)
def library():
    return Library()
