# Prepare a story before code search

Use `/prepare-story` for a vague feature, an ambiguous operation or a change spanning several screens. A concrete route, symbol or clear defect can go directly to normal discovery. This optional step borrows the conditional story stage and actor, action, value and acceptance pattern from [AWS Labs AI-DLC](https://github.com/awslabs/aidlc-workflows/blob/main/core/aidlc-common/stages/inception/user-stories.md) and [its story guidance](https://github.com/awslabs/aidlc-workflows/blob/main/core/knowledge/aidlc-product-agent/user-story-patterns.md).

**Start with the distinction that changes the code path.** For “Modify access token listing for a specific user”, ask whether the requester means listing a selected user's tokens or filtering a global page. Avoid asking the requester for a Java method name. If a single answer resolves the ambiguity, stop asking.

## Worked example

The following answers are illustrative. Never copy them into another change without confirmation.

> As a support analyst, I want to list the access tokens of one selected account so that I can investigate its sign-in problem.

| Item | Confirmed requirement |
|---|---|
| Location | Selected account's security panel |
| Current behavior | The panel opens a global list |
| AC1 | Given two accounts with tokens, when I open the selected account's panel, then I see only that account's tokens. |
| AC2 | Given an account with no tokens, when I open the panel, then the list is empty. |
| Preserve | Global search and permission checks stay unchanged. |

Store the original request under `## Task text` in `artifacts/changes/CR-1/change.md`. Keep that text intact through regeneration. The following is an example of the existing `clarifications.yaml` in the same folder. Keep answers short and meaningful on their own. Collect only details that affect the task. Add a blank row only for a real unresolved product choice. Use a reference to the requester or ticket instead of personal data.

```yaml
answers:
  - key: product:action
    question: Which operation should change?
    answer: list access tokens for one selected user
    answered_by: ticket-CR-1
    date: "2026-01-15"
  - key: product:surface
    question: Where?
    answer: selected account security panel
    answered_by: ticket-CR-1
    date: "2026-01-15"
  - key: product:accept_1
    question: Which tokens are visible?
    answer: Show only tokens belonging to the selected account.
    answered_by: ticket-CR-1
    date: "2026-01-15"
```

Other optional keys are `product:actor`, `product:benefit`, `product:current`, `product:preserve` and numbered `product:accept_N`. Supply the action and benefit as verb phrases, for example “list access tokens” and “investigate a failed sign-in”. For requirements supplied in prose, the agent asks for confirmation before storing a paraphrase. The local Python renderer formats existing statements. It never infers a new requirement, edits a ticket or calls a language model.

## Review and search

In an agent session, start with `/prepare-story "Improve the token list" id=CR-1`. Once the user confirms the story, use `/build-context artifacts/changes/CR-1/change.md id=CR-1 story=action mode=analyze` to review the impact without implementation. For direct use the following commands run from the installed app root.

```sh
python tools/context/manifest.py --id CR-1 --task-file artifacts/changes/CR-1/change.md --story
python tools/context/manifest.py --id CR-1 --task-file artifacts/changes/CR-1/change.md --triage
# Continue only when the recorded product questions are answered.
python tools/context/refresh.py --stale
python tools/context/manifest.py --id CR-1 --task-file artifacts/changes/CR-1/change.md --story-query action --shortlist
```

Preview is read-only. Exit 3 pauses on a pending answer. Rerun after the requester clarifies. Suggested follow-ups are optional. If a task was already approved, follow the amendment and review process before changing its meaning.

**Action** sends the original title and the confirmed action in one embedding query. **Compact** adds the surface and acceptance examples. Keep the first input concise. A long original remains long. Both modes keep all accepted decisions in the task for the ordinary lexical, policy and risk checks. With the default settings story mode changes only the code search query. Other checks may use additional resources. No story mode silently overrides an explicit seed.

The shortlist shows up to three distinct operations and their file locations before normal expansion. Read the cited code. If there is disagreement, ask a targeted business question. Use `--seed` and `--service` only after verification. Run the ordinary discovery and final build with the same story mode, without extra expansions. Do not treat a shortlist match as authorization or proof of complete impact. Raw input remains the default.

## Optional HTTP entry experiment

Use a separate pilot checkout for stories that change server behavior. In the existing `brownfield.semantic` section of `.claude/config.yaml`, set `story_entry: true`, then refresh with `python tools/context/refresh.py --stale`. The default is off. Leave it off for presentation changes, database-only requests and tasks without HTTP handlers. No model changes or new service are required.

Once the requester has confirmed the action, inspect the proposed starting point with the same task and ID.

```sh
python tools/context/manifest.py --id CR-1 --task-file artifacts/changes/CR-1/change.md --story-query action --discover
```

In the pilot, the kit separates title and answer phrases and removes generated field labels from lexical analysis. It considers up to ten already ranked candidates. The optional rule looks for a unique handler supported by both the confirmed action and the code route. Service hints, explicit seeds, named technical anchors and unresolved service conflicts take precedence. If actions tie, only a separately ranked static client or a ranked callee within two graph hops can distinguish one handler. The optional `--shortlist` can return `route_for_review` or up to three tied routes in `alternatives`. Ties return exit 3 before scope expansion. Shortlisting is a separate search when invoked. Skip it if discovery already gives enough information. Ordinary analysis still runs if discovery cannot identify a unique proposal. Ask about the difference in business behavior, for example whether the change affects all records or only a selected account.

**A proposed entry is for inspection.** A changed selection produces a blocking `confirm_story_entry` unknown. Compare the original matches under `seeds.story_entry` with the request. Read the handler, any client call and the cited implementation methods. Ask the requester about material ambiguity. Rerun with the verified `--service` and `--seed` arguments, including each required service. The reviewed result is subject to ordinary gates. Never mechanically copy a proposal into the confirmation arguments.

For a plain-language request without technical anchors, an inferred selection can also stop at `verify_story_scope` even if the original ranking included the expected handler. Verify the intent and source before passing explicit seeds. This can add a review step.

With semantic results available, inspect `dependencies.entry_check` for same-name clients calling different routes, missing callers, possible Java to MyBatis XML links and incomplete evidence. Check any `entry_boundary` warning and validate dynamic SQL and external consumers separately. A single proposed or explicitly confirmed route can show up to two relevant callees within the existing five inspection paths. These are possible implementations, including inferred dispatch. They carry no permission to edit. Check other consumers, tests and the rollout boundary separately. For the experiment results and limitations see [the updated paired replay](../audit/immediate/README.md).
