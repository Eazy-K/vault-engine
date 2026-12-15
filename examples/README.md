# Examples

`demo-vault/` is a small sample vault about an invented project called Pebble (a job queue library). `init --demo` copies it into a new data folder. The notes are English; keywords are English and Turkish, so queries in either language work. The README lives here, not in `demo-vault/`, so it is never copied into your vault as a note.

## Four sample queries

Run them with `VAULT_DATA` pointing at your data folder (set for this terminal as in the main README, or saved by `setup` and visible in a new terminal). The command is `python <engine>/tools/graph.py context "<query>"`, so `context "..."` below is shorthand for it.

| Query | What it shows |
|-------|---------------|
| `context "jobs run twice after a worker crash"` | Graph beats keywords: `research-idempotency-keys` shares no word with the query. It arrives through a 0.9 link from `0002-at-least-once-delivery`. |
| `context "how do we retry failed jobs"` | Several kinds of notes together: a decision, an open inbox task, an error-code reference, and the project status. |
| `context "iş kuyruğu neden SQLite kullanıyor"` | Turkish query on English notes: Turkish keywords match the decision and the research notes. |
| `context "sürüm çıkarma adımları nelerdir"` | Standards plus the decision behind them: the release checklist pulls in the versioning decision by link. |

## Reinforce and watch a weight change

1. Run `python <engine>/tools/graph.py context "jobs run twice after a worker crash"`. Note the task id in the last line (`reinforce --task <id>`).
2. Tell the graph which notes helped: `python <engine>/tools/graph.py reinforce --task <id> decisions/0002-at-least-once-delivery notes/research-idempotency-keys --outcome ok`. It prints the old and new weight (0.900 to 0.910).
3. Run `python <engine>/tools/graph.py show decisions/0002-at-least-once-delivery`. The line for `research-idempotency-keys` now reads `base 0.900, learned +0.010`. Repeat steps 1-2 and the learned part grows; unused links fade over time.
