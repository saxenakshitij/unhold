"""Evaluation: cases, scorers, a runner over the real harness, and a rubric judge.

Cases live in ``evals/<agent>/*.yaml`` (the files are the source of truth, synced to
``eval_case``). A case is a short conversation with expectations on routing, tools,
arguments, the records left behind, and the wording. The runner plays it through the real
harness (scripted model for a regression run, Gemini for a quality run) on a fresh account
and scores six dimensions: intent, workflow, tools, policy, resolution, conversation.
"""
