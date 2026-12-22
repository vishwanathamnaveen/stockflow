# Linux qualification of the HTTP story pilot

**Decision** — Keep the pilot off by default. When testing an HTTP behavior change, start with the request title and one confirmed action. Keep the full acceptance criteria for scope review. The larger compact query still loses three handlers and increases the review burden on this fixture.

## What the shipping loader changed

We repeated the [16 constructed requests](../story/cases.csv) on the API, DAO and UI directories of Apache DolphinScheduler at `6670934236f7799bcdc5c60011672eb16f237225`. This is development evidence on a reused sample. Each request has one labelled server handler. A hit means it appears somewhere among selected symbols or proposals. No requester confirmed the scope.

| Input in the HTTP pilot | Top three ranks | Already among selected symbols | Review proposals matching the target | Target visible | Proposed file entries | Clarify |
|---|---:|---:|---:|---:|---:|---:|
| Title and confirmed action | 11 | 5 | 11 | 16 | 153 | 16 |
| Compact with additional context | 11 | 3 | 10 | 13 | 572 | 16 |

Title alone ranked the handler in the first three on 2 of 16 requests. Full facts and narrative each reached 12 of 16 in the ranking test. Those variants were not run through final selection here. The action pilot spent one semantic query per analysis, with at most five review paths. The compact pilot missed 01, 06 and 08. Its scope included 219 file entries for case 01 alone. In the [earlier adapter run](../immediate/README.md), compact missed 06 and 08. The action outcome held. Changing the runtime, precision and token limit together prevents attributing differences to any one factor. Output bytes, elapsed time and proposed entries cannot establish costs per accepted change.

[Rank records](shipping-ranks.csv) · [Discovery records](shipping.csv) · [Arm definitions](../story/README.md) · [Checks](checks.txt)

## Cache isolation and recovery

The installed Sentence Transformers loader used BAAI/bge-small-en-v1.5 from revision `5c38ec7c405ec4b44b94cc5a9bb96e735b38267a`, 512 tokens, CPU and 384 dimensions. The downloaded model and configuration files matched the published blob identifiers, including SHA-256 `3c9f31665447c8911517620762200d2245a2518d6e7208acc78cd9db317e21ad` for the safetensors weights. The [first build](cold.json) replaced 4,207 unlabelled adapter vectors and encoded 4,251 text windows. The [next build](warm.json) reused all 4,207 vectors. Document, vector and serialized FAISS hashes matched across builds.

Code and knowledge indexes now record a loader fingerprint, relevant package versions and the cached Hub revision when available. Legacy metadata triggers a rebuild. Local weights changed in place without a revision remain outside this check. Require a full rebuild in that case. Checksums detect torn files and do not authenticate a source. A separate synthetic returns policy was indexed and retrieved using the shipping loader. Damaging its FAISS file and rebuilding reused the saved vector and returned the same policy.

## Service boundaries and data impact

- **HTTP.** The [probe](routes.py) reads the TypeScript and Java sources separately from the kit. It joins relative paths onto the configured Axios base, substitutes 42 for interpolated values and uses Spring 5.3.27 [AntPathMatcher](SpringRoutes.java), as configured in the API. It reads the service graph only after producing expected handler names. On the original 222 sites, 219 linked handlers agreed, including all 31 previously disputed choices. The dynamic task URL and two unmatched POSTs to the task definition root and `/users/grant-file` stayed unresolved. Of two further sites, one agreed and one had a dynamic method and URL. [All sites](routes.csv) are included. A concrete path probe cannot establish proxy rewrites, authorization, alternative argument values or all runtime behavior. Independent human review is still outstanding.
- **MyBatis.** The graph contains 320 statements and [13 review rows](mapper-review.csv). Three statements belong to ResourceUserMapper, whose interface is absent from the pinned tree. TaskGroupQueueMapper declares `deleteByTaskInstanceIds` while its XML says `deleteByTaskIds`. No approximate method binding is allowed. Nine statements reference tables inside conditional branches. Two of those also have dynamic expressions. Tables remain in impact even when omitted on some paths.
- **Generated SQL.** The [MyBatis probe](ProjectSql.java) loaded the actual ProjectMapper XML using MyBatis 3.5.10, the version in MyBatis-Plus Core 3.5.2. It supplied the four permission constants from the pinned source and used map aliases for result types. Across [eight BoundSql renders](sql.csv), the permissions table appeared only for non-admin access. Only the paging query with a nonempty search added two filter parameters. No database connection, plugins, transaction or application deployment was exercised.
- **Registry.** In a separate disposable one-service Python install, an owner edit and then a description edit each re-embedded one service document and reused one code vector. Neither re-extracted code. Refresh records the changed service and field in the snapshot. The qualification test rejects a prior approval, a new record with the former sign-off and old release evidence. Host identity verification remains external.

## Reproduction

From the kit checkout run `python audit/qualification/check.py` to verify the committed records. For a fresh run use an isolated Linux x86-64 environment, Python 3.12.14 and [the pinned requirements](../../kit/scaffold/requirements-context.txt) with [constraints](../../kit/scaffold/constraints-context.txt). Install CPU PyTorch first. The environment matched 79 constrained versions including Torch 2.14.0+cpu, Transformers 5.17.0, Sentence Transformers 6.1.0, NumPy 2.5.3, Graphify 0.9.130 and FAISS CPU 1.15.1. Colorama was absent on Linux. Setuptools 84.2.1 was also installed. Dependency checks passed. This is a Linux result. Windows, Apple silicon and other stacks remain open.

Use a separate disposable copy of the [three-target fixture](../story/README.md#verification) with the original Graphify files, `story_entry: true` and the pinned Hub snapshot cached. Omit the audit adapter from the Python import path. The repeated run reused the prepared code graphs. The service graph and semantic index were rebuilt separately. No native application suite ran. With APP pointing at the fixture, run the following commands.

```sh
unset PYTHONPATH STORY_FIXTURE_ASSETS
export HF_HUB_OFFLINE=1 OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 TOKENIZERS_PARALLELISM=false
(cd "$APP" && python tools/context/service_graph.py && python tools/context/semantic_index.py build)
(cd "$APP" && python tools/context/semantic_index.py build)
python audit/story/replay.py "$APP" > shipping-ranks.csv
python audit/immediate/replay.py "$APP" action compact > shipping.csv
python audit/qualification/mappers.py "$APP" > mapper-review.csv
```

For the Java probes use JDK 8, a temporary classes directory and a classpath containing Spring Core and Spring JCL 5.3.27, plus MyBatis 3.5.10. Use a reviewed checkout of the pinned revision as DS. Run only against that XML. The probe extracts the four integer declarations from the matching constants file.

```sh
mkdir -p "$OUT"
{
  echo 'package org.apache.dolphinscheduler.common.constants; public class Constants {'
  grep -E 'public static final int (READ_PERMISSION|WRITE_PERMISSION|EXECUTE_PERMISSION|ALL_PERMISSIONS) =' \
    "$DS/dolphinscheduler-common/src/main/java/org/apache/dolphinscheduler/common/constants/Constants.java"
  echo '}'
} > "$OUT/Constants.java"
javac -cp "$JARS" -d "$OUT" "$OUT/Constants.java" audit/qualification/*.java
python audit/qualification/routes.py "$APP" "$OUT:$JARS" > routes.csv
java -cp "$OUT:$JARS" ProjectSql "$DS/dolphinscheduler-dao/src/main/resources/org/apache/dolphinscheduler/dao/mapper/ProjectMapper.xml" > sql.csv
```
