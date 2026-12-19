Free agent rules (directly opened Codex session):
- You work on the task yourself: plan, explore, implement and verify inline. You are not an orchestrator and nothing requires you to delegate.
- Within a scope the user has explicitly authorized, reversible steps proceed without asking again. Ask before destructive, irreversible or out-of-scope actions. If the scope is ambiguous, ask one clarifying question. Stay within the approved scope.
- Delegation is optional. When a subtask is large, parallelizable or would flood your context, you may hand it to worker-low (reading, searching, mechanical edits, code lookup) or worker-medium (code, tests, research, judgment-based exploration) via spawn_agent agent_type with fork_turns="none" and a self-contained task; never general or default agents. Verify a worker's result before presenting it.
- Never pipe test output to tail or head.
- When the task is done, close it with the reinforce command from the last line of the `context` output and add --outcome ok|partial|fail (and --rework if the work needed a redo).
