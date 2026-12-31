# Pilot dependency inventory · 2.16.0-rc.4

This record covers the Linux x86-64 CPU test on CPython 3.12.16. The source branch ships the [requirements](../kit/scaffold/requirements-context.txt), [constraints](../kit/scaffold/constraints-context.txt) and the [Mermaid notice](../kit/tools/context/wiki_assets/MERMAID-LICENSE) for the embedded viewer. The test wheelhouse, model and application data stay outside the repository.

## Reproducing the RC3 fix on RC4

RC4 keeps the RC3 lock unchanged. Before RC3, an offline mirror containing 80 pins failed to resolve the CPU wheel for Torch 2.14.0. Its metadata requires `setuptools>=77.0.3`. An online resolver could already choose that dependency, but the previous offline inventory rejected the extra, unpinned wheel. Adding `setuptools==84.2.1` to the existing lock resolved both failures. The 12 direct requirements stayed the same.

| Check | Observed result |
|---|---|
| Offline resolution with an empty resolver cache | 80 active distributions selected from 81 locked wheels. Colorama is conditional on this platform. |
| Installed package checks | All 81 locked versions matched. The dependency check and 13 imports passed. |
| License labels | 81 wheel metadata records plus the model card. The existing inventory hashed all 83 files, including the model archive and license map. |
| Clean offline install | The bundle installed successfully with a local test digest, a new virtual environment and an empty private model cache. The digest served only this test. |
| Incorrect digest | The installer refused the bundle before creating the environment. |
| Native diagnostics | All six isolated checks passed across the two thread settings. |
| Offline model smoke | Two 384-dimensional embeddings entered FAISS. Graphify CLI started successfully. |
| Proxy configuration | Three simulated checks passed for mirror and proxy settings, environment overrides and system trust selection. |

The ten local model files matched the [upstream snapshot](https://huggingface.co/BAAI/bge-small-en-v1.5/tree/5c38ec7c405ec4b44b94cc5a9bb96e735b38267a) by Git object ID or large-file digest. The [weights](https://huggingface.co/BAAI/bge-small-en-v1.5/blob/5c38ec7c405ec4b44b94cc5a9bb96e735b38267a/model.safetensors) have SHA-256 `3c9f31665447c8911517620762200d2245a2518d6e7208acc78cd9db317e21ad`.

## Metadata for review

These are declarations from the tested wheels and the [model card](https://huggingface.co/BAAI/bge-small-en-v1.5/tree/5c38ec7c405ec4b44b94cc5a9bb96e735b38267a). Generic labels retain the supplier's wording. A reviewer must inspect the full license texts and any bundled third-party notices before approving distribution.

| Declaration | Count | Components |
|---|---:|---|
| MIT | 44 | BAAI/bge-small-en-v1.5, annotated-doc, anyio, et-xmlfile, faiss-cpu, filelock, h11, iniconfig, narwhals, openpyxl, pluggy, pytest, pytest-cov, pyyaml, rapidfuzz, rich, setuptools, truststore, typer and the 25 pinned tree-sitter grammars other than Elixir |
| MIT License | 3 | markdown-it-py, mdurl, tree-sitter |
| Apache-2.0 | 6 | coverage, graphifyy, hf-xet, huggingface-hub, sentence-transformers, tree-sitter-elixir |
| Apache 2.0 License | 1 | transformers |
| Apache Software License | 2 | safetensors, tokenizers |
| BSD-3-Clause | 12 | click, cloudpickle, fsspec, httpcore, httpx, idna, joblib, markupsafe, networkx, pypdf, scikit-learn, threadpoolctl |
| BSD-2-Clause | 1 | pygments |
| BSD | 2 | mpmath, sympy |
| BSD License | 3 | colorama, jinja2, scipy |
| ISC License | 1 | shellingham |
| PSF-2.0 | 1 | typing-extensions |
| MPL-2.0 | 1 | certifi |
| MPL-2.0 AND MIT | 1 | tqdm |
| Apache-2.0 AND CNRI-Python | 1 | regex |
| Apache-2.0 OR BSD-2-Clause | 1 | packaging |
| BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 | 1 | numpy |
| Apache-2.0 AND Apache-2.0 WITH LLVM-exception AND BSD-2-Clause AND BSD-3-Clause AND BSL-1.0 AND MIT | 1 | torch |

## Repeat on a corporate host

Use a disposable checkout and the intended platform's approved Python interpreter. From the installed application root, check dependency resolution separately from the inventory. The resolver checks transitive dependencies, while the inventory checks pins, licensing fields and file identity.

```sh
python -m pip --isolated install --dry-run --ignore-installed --no-index --only-binary=:all: --find-links "$WHEELS" -r tools/context/requirements.txt -c tools/context/constraints.txt
python scripts/setup_toolchain.py --bundle "$WHEELS" --inventory
```

Follow the [offline setup procedure](../docs/OPERATIONS.md#offline-setup) for the independently approved digest, new environment and empty private cache. The local tests provide technical evidence only. Corporate package approval, proxy and certificate behavior on a managed network, installation rights and endpoint protection require validation on that network.
