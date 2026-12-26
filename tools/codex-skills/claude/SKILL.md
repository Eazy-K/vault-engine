---
name: claude
description: Work with Claude as a peer - partner, debate, independent eye or free run. Use on requests like "claude'a sor", "claude ile tartış", "claude'a yaptır", "ask Claude what it thinks".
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

## How to call Claude

Write the request to a file and run this in the folder Claude should work in. It needs network access and the user's Claude login, so run it outside the sandbox (ask for escalated permission):

```
claude -p --model opus --output-format json <flags> < request.md > answer.json
```

- Debate: `--tools "Read,Grep,Glob"`. Independent eye: the same, plus `--safe-mode`.
- Partner and free run: `--permission-mode acceptEdits`. Add `--allowedTools "Bash"` only when it has to run programs.
- Must not see the vault: also `--safe-mode`, which leaves out instruction files, skills and hooks.
- Next round: `--resume <session_id>` with the `session_id` from `answer.json`, and the same flags again.
- Model: `opus`, unless the user names another one. The account default can be a model that needs extra credits, and then the call fails.
- Claude cannot hear sound and sees video only as still frames. Give it frames and a transcript.
- "Failed to authenticate" in the answer: tell the user to run `claude auth login`. Do not try to sign in yourself.
