"""Read-only batch parity exercise for the previous int8 DolphinScheduler adapter."""
import json
import sys
from pathlib import Path
from time import perf_counter
import faiss
import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

app, assets = map(Path, sys.argv[1:])
docs = list(map(json.loads, (app/"graphs/semantic/docs.jsonl").read_text().splitlines()))
texts = [d["text"] for d in docs if "project" in d["text"].lower()][:96]
assert len(texts) == 96
queries = ["queryProjectListPaging", "project owner", "list projects", "workflow definition"]
tok = Tokenizer.from_file(str(assets/"tokenizer.json"))
# Limit to full, short inputs to isolate CPU batch effects.
tok.no_truncation()
texts = [s for s in texts if len(tok.encode(s).ids) <= 256]
tok.enable_padding()


def run(batch, threads):
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = threads
    model = ort.InferenceSession(str(assets/"int8.onnx"), opts)
    def embed(items):
        parts = []
        for i in range(0,len(items),batch):
            b = tok.encode_batch(items[i:i+batch])
            attrs = {"input_ids":"ids","attention_mask":"attention_mask","token_type_ids":"type_ids"}
            vectors = model.run(None,{k:np.array([getattr(t,v) for t in b]) for k,v in attrs.items()})[0][:,0,:].copy()
            faiss.normalize_L2(vectors)
            parts.append(vectors)
        return np.vstack(parts)
    q = embed(queries)
    t = perf_counter()
    matrix = embed(texts)
    elapsed = round(perf_counter()-t,3)
    index = faiss.IndexFlatIP(matrix.shape[1])
    index.add(matrix)
    ranks = index.search(q,10)[1]
    assert np.array_equal(ranks, faiss.deserialize_index(faiss.serialize_index(index)).search(q,10)[1])
    return dict(batch=batch,threads=threads,seconds=elapsed,documents=len(texts),ranks=ranks.tolist())


runs = [run(b,t) for b,t in ((32,1),(16,1),(32,2),(16,2))]
print(json.dumps(dict(equal=all(r["ranks"]==runs[0]["ranks"] for r in runs), runs=runs)))
