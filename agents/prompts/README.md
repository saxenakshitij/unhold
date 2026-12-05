# Bootstrap prompt components

These files are **version 1** of each agent's prompt. `make reset` loads them into the
`prompt_component` table, once. After that the database is the source of truth: a change
goes through a draft, a new agent version, an evaluation run and a second person's
approval (console: Agent Prompts). Editing a file afterwards changes nothing live;
`python scripts/check_agent_sheets.py --db` prints a warning when a file and the
published text differ.

## Layout

```
agents/prompts/
  _shared/            used by every agent that has no text of its own for that type
  coordinator/        one folder per agent in docs/agents
  waiver_specialist/
  ...
```

File name = component type, optionally with a language mode:
`persona.md` (all languages, `*`), `persona.hinglish.md`, `persona.hi-IN.md`,
`persona.en-IN.md`.

The ten types, in prompt order: `system`, `persona`, `objective`, `guidelines`,
`guardrails`, `tools`, `recovery`, `escalation`, `closing`, `context`. Every type has a
shared default; each agent writes its own `system`, `objective`, `guidelines` and `tools`.

## How a prompt is built

* **Pinning.** Creating an agent version resolves each type once (the agent's own text if
  it has some, otherwise the shared text) and records the exact component ids in
  `agent_version.config`. Publishing a new shared component changes no live agent; each
  agent adopts it through its own release.
* **An agent's own text always wins.** A shared language variant is used only when the
  agent has no `*` text of its own for that type.
* **Per turn** (`cms/services/prompt_manager.py`): the pinned components, then the
  program policies for the codes this agent owns (fetched fresh, so activating or
  deactivating a policy takes effect on the next turn), then a context block whose every
  line says where it came from, when, and whether it is authoritative.
* **Budgets** are estimates (characters / 4): coordinator 2,500 tokens (it also carries
  the table of request codes, built from who owns what), specialists 6,000. A version is refused when its fixed text alone exceeds 70% of that.

Keep the text short and spoken-friendly: no markdown in what the agent says, one or two
sentences a turn.

## Languages

Behavioural instructions are one English text per agent. What differs by language:

* `persona.hi-IN.md` / `persona.hinglish.md` (shared): register, script, which banking words stay in
  English, how numbers and dates are said. A variant replaces the `*` text of that type for that
  language, so it is complete on its own.
* A **PREFERRED TERMS** section built from `agents/locales/<id>/glossary.yaml` is added to the
  prompt for non-English calls.
* Everything the *harness* says (fixed phrases, read-backs, outcome sentences, request names,
  amounts, dates, reference numbers) comes from the locale pack, never from a model.

A new language is `agents/locales/<id>/` plus a `persona.<id>.md`; the registry, the prompt
manager and the coordinator contract pick it up with no code change.

