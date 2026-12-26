---
name: codex
description: Work with Codex as a peer - partner, debate, independent eye or free run. Use on requests like "codexle tartış", "codex ile birlikte yap", "codexe izlet", "ask Codex what it thinks". For a code task that has an acceptance command use codex-worker instead.
---

## Pick the style

Take it from the user's words. If they are not clear, choose from the task and say in one sentence which style you picked.

**1. Partner** ("birlikte yapın", "kafa kafaya verin", "work on it together")
- The other agent is your equal, not someone working under you. Give it the goal, the user's own words, the material and the decisions that are fixed, not a list of orders.
- Get its view before you tell it your own diagnosis.
- Agree on who does what. Two agents never write the same file.
- Make a rough but complete version first, then improve it.

**2. Debate** ("tartış", "sor bakalım ne diyor", "discuss it with")
- The other agent only reads. It changes no files.
- Give your view with its reasons and ask for the strongest objection.
- Up to 3 rounds in the same session. Stop earlier when no new objection comes.
- You do not have to agree. Bring the user what you agree on, where you differ, and your own decision.

**3. Independent eye** ("bağımsız birine izlet", "hiç görmemiş biri baksın", "fresh eyes")
- Always a new session, never a resumed one.
- Copy only the file to be judged into a new empty folder outside every project folder and run there. Leave out the purpose, the history, your opinion and the answer you expect.
- Pass the answer on without softening it. What gets fixed is your decision.

**4. Free run** ("özgür bırak", "vault'u görmesin", "direkt ona yaptır", "let it do it alone")
- Pass on the user's request as it is. Add no tool, method or format of your own.
- If it must not see the vault, run it in a new empty folder outside every project folder and add to the request: "Work only in this folder. Do not list or read other folders." The folder alone does not stop it from looking around.
- Do not interrupt or correct it midway. Bring the user the first complete result.

## In every style

- Write in the request: "Do not call another agent." The called side never calls you or a third agent.
- The caller owns the branch. The called side does not push or merge.
- Send no secrets and no personal data.
- "Done" from the other side is not evidence. Open the file it made.
- The user's decisions come before the partner's suggestions.
- End with one line: the style, the number of rounds, and who did what.

## How to call Codex

Write the request to a file and run this in the background, in the folder Codex should work in:

```
codex exec -s <sandbox> --skip-git-repo-check --json -o answer.md - < request.md > events.jsonl
```

- Partner, free run and independent eye: `-s workspace-write` (it has to extract frames or sound itself). Debate: `-s read-only`.
- Must not see the vault, and every independent eye: add `--ignore-rules -c developer_instructions= -c sandbox_workspace_write.writable_roots=[]`. An empty folder is not enough: the user's Codex config can bring vault instructions with it and open the vault folder for writing.
- Next round: take `thread_id` from the first line of `events.jsonl`, then `codex exec resume <thread_id> -c sandbox_mode=<sandbox> -c approval_policy=never --skip-git-repo-check --json -o answer2.md - < request2.md`. Keep both `-c` flags: without `approval_policy=never` a resumed read-only session can still write files. Repeat the vault flags too if the first round had them.
- Open-ended work can take many minutes. Give it a long timeout; a killed run leaves `answer.md` empty.
- One call at a time per session. Wait for a round to end before you resume it.
- Model: the user's Codex default. Add `-m <model>` only when the user names one.
- Codex may be able to watch video and hear sound directly. Ask it to, instead of describing the clip.
