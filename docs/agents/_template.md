---
agent_id: example_specialist
name: Example Specialist
kind: specialist            # coordinator | specialist
status: draft               # draft | active | retired
direction: inbound          # inbound | outbound
requires_verification: true
max_turns_per_task: 8
languages:
  - en-IN
  - hi-IN
  - hinglish
owns_codes:
  - EXAMPLE_CODE
tools:
  - example_tool
---

# Example Specialist

> Front matter is machine-readable: W2 loads it into `agent_definitions`, and
> `scripts/check_agent_sheets.py` checks that every catalogue code has exactly one
> owner. Use only `key: value` scalars and `- item` lists in it.

## 1. Description
What the agent does, in two or three sentences.

## 2. Primary objective
The outcome it must reach. A single line.

## 3. Target user
Who it talks to, and in which situation.

## 4. Use cases
| Code | What the caller says | What the agent must collect | Workflow |
|---|---|---|---|

## 5. Out of scope
What it must never attempt, and where that goes instead.

## 6. Interaction profile
- Reactive or proactive:
- Transactional or informational:
- Authentication:
- Memory (in-session / across sessions):
- External systems touched:

## 7. Tools
| Tool | Exists today? | Side effects | Needs confirmation |
|---|---|---|---|

## 8. Conversation rules specific to this agent
Ordered steps, slot-filling rules, and confirmation read-backs.

## 9. Human handoff
The shared triggers in [README](README.md#shared-defaults), plus any triggers
specific to this agent.

## 10. Success criteria
| Metric | Target |
|---|---|

## 11. Open questions
Decisions still pending, each with an owner.
