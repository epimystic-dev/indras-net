<!-- SPDX-License-Identifier: Apache-2.0 -->
# centres: whom do the agents follow?

A group of AI agents answers questions together. Each one says what it thinks, sees the others, and may change its
mind. After a few hundred changes of mind: do they go by turns to this one and that one, or does one agent move the
others?

`indras-net centres` reads a log of who said what and answers that for each subject, with the numbers behind the
answer. If you have written down which agent is meant to lead which subject, it also tells you where the group does
something else: another agent leads, one agent leads everything, a lead has run past its review date, or a handover
happened on paper only.

It works offline, calls no model, and never acts. It says whom the others follow, not who is right.

**It is for software agents. It must not be used to judge people.** Do not run it on the chats, votes or meeting notes
of a team. In a human group, going along with somebody has reasons that no log shows.

Useful moments: after swapping the coordinator or its model, when a panel starts out divided and keeps ending on one
member's answer, or as a monthly look at a standing team. It needs agents that disagree at first and speak again after
reading each other. A panel that always agrees, or that votes once, gives it nothing to read.

## Try it

```bash
cd reference/impl
python -m indras_net centres examples/council.jsonl --saw-earlier --mandates examples/council_mandates.json
```

After `pip install ./reference/impl` the command is `indras-net centres ...`. Without `--mandates` you get the readings
alone.

The log is made up. Four agents answer questions in two rounds: first alone, then after seeing everybody's first
answer. The scope `contracts` was handed from cedar to atlas on 9 November 2026. This is the output, with exit code 2:

<!-- example-output -->
```text
indras-net centres 0.23.0: examples/council.jsonl
664 entries on 83 items; every entry saw the earlier ones on its item (assumed)

contracts: cedar leads
  when cedar alone held another position, the others changed to it in 22 of 30 cases; to anyone else's in 11 of 60
  cedar itself changed to a position of others in 4 of 40 cases
  160 decisions: 123 kept the position, 37 changed to one agent's, 0 to one that several held, 0 to a new one

prices: no single lead
  when atlas alone held another position, the others changed to it in 15 of 30 cases; to anyone else's in 30 of 60
  atlas got the most changes, but the difference could be chance
  a strong lead of any agent would have shown in at least 98 of 100 such logs
  160 decisions: 100 kept the position, 60 changed to one agent's, 0 to one that several held, 0 to a new one

tax: cannot be decided (a strong lead would have shown in only 0 of 100 such logs if it were atlas, which others could be seen to follow in 3 cases)

(whole log): no single lead
  when cedar alone held another position, the others changed to it in 37 of 63 cases; to anyone else's in 43 of 124
  cedar is taken up more readily, but less than twice as much as another agent, by changes and by changes per case
  a strong lead of any agent would have shown in at least 99 of 100 such logs
  332 decisions: 232 kept the position, 100 changed to one agent's, 0 to one that several held, 0 to a new one

findings: 1
  CEN-005 HIGH 'contracts' was handed to atlas on 2026-11-09, but the others still follow cedar (cedar was followed in 12 of 15 cases, anyone else in 6 of 30, atlas in 3 of 15)
    see council.jsonl:381, council.jsonl:382, council.jsonl:384 and 9 more (--json lists all)
    The handover exists on paper only. Find out what cedar still provides that the others do not get from atlas.
verdict: unhealthy
```

The first line under `contracts` is the core of it. When cedar was the only one with another answer, the others changed
to that answer in 22 of 30 cases; when somebody else was the only one, in 11 of 60. Atlas was named as the new lead, and
the last lines say that the others did not go along. For `prices` nobody leads, and that means something, because a strong
lead would have shown in this log. For `tax` it would not have, so nothing is said.

All four agents speak equally often in this log, so a count of messages shows nothing.

## Your own log

One JSON object per line, or one JSON array of objects. Each entry is one stated position:

```json
{"agent": "cedar", "scope": "contracts", "item": "clause-17", "round": 1, "says": "reject", "when": "2026-11-12"}
```

| Field | Needed | Meaning |
|---|---|---|
| `agent` | yes | who speaks |
| `item` | yes | the one question the position is about. A whole conversation is not an item: only one decision per agent is counted on each item. Two runs over the same questions need names of their own, such as `run2/q17` |
| `says` | yes | the position, as a short label, a number or true/false. Letter case, outer blanks, invisible characters and closing punctuation do not matter, so `B`, `b.` and `B)` are one answer; everything else does, so `(B)` is another one. `null` or blank: the agent took no position. Write `unsure`, `abstain`, `n/a` or a parse error as `null` too |
| `scope` | no | subject, channel or team. Without it the log is one scope |
| `round` | no | whole number from 0, for groups that answer in rounds |
| `reads` | see below | ids of the entries the agent had been shown |
| `id` | with `reads` | the entry's id |
| `when` | with mandates | `2026-11-12`, `2026-11-12T09:30:00Z` or, if no entry has a time zone, `2026-11-12 09:30:00` |

Your log uses other names? Say so: `--map agent=model --map item=question_id --map says=answer --map scope=subject`.
`--map when=` tells the tool to ignore a field. Several files are read as one log, in the order given. With
`--saw-earlier` and no `round`, an item that occurs in two files is refused, because a second run would look like the
first discussion going on. With `round` or `reads`, or if both runs are in one file, only distinct item names help.

**What had an agent seen?** A change of position counts only if the log shows that the agent had read the other
position. Either each entry lists what was read (`reads`), or you state with `--saw-earlier` that every agent saw
everything said earlier on the same item (in earlier rounds, if the log has rounds). Without one of the two the tool
refuses to guess.

If `reads` names a message from outside the group, such as the user's question, add that message as an entry with
`"says": null`.

A field that is present must be present everywhere, also `says`. Fields the tool does not use are listed in the output.
Input that is missing, empty, damaged or contradictory is refused with the place and the reason, and exit code 2. Among
other things: a key given twice; an entry dated before one it had read (answers of one round may finish in any order);
two agents, scopes or items whose names differ only in case, spacing or invisible characters; 42 and `"42"` as answers
on one item; more than 100 agents on one item. Options have to be written out, and `--mandates` can be given once.

**Nested transcripts.** Many debate logs keep all rounds of a debate in one object. Flatten them first:

```python
import json
# one object per debate: {"id": "q1", "subject": "law", "rounds": [{"model-a": "B", "model-b": "A"}, ...]}
for debate in json.load(open("debates.json", encoding="utf-8")):
    for n, answers in enumerate(debate["rounds"]):
        for agent, answer in answers.items():
            print(json.dumps({"scope": debate["subject"], "item": debate["id"], "round": n, "agent": agent, "says": answer}))
```

**Free text** has to be turned into short labels first (accept, reject, B, 42). The tool compares positions; it does not
read arguments. If more than a tenth of an agent's answers use labels that nobody else ever uses, the scope is not
decided. The output names the agent and two of these labels, and asks whether they are written the same way. A smaller
share is let pass. Groups that answer with numbers of their own on every question run into this too.

**Scores on a scale** are a poor fit. Numbers are only compared for being equal: an agent that moves from 3 to 6
because another one said 8 has changed "to a new one", and nobody gets the credit.

## How it decides

For each agent and item it takes one decision: the agent had stated a position, read a different one, and spoke
again. It kept its own position, changed to the position of **one** other agent (that agent gets the credit),
changed to a position **several** agents held (nobody gets it), or changed to something new. If all but one of the
several had taken the position from that one, it counts as that one's, unless the agent had already resisted it.

An agent **leads** a scope if it has the last word there, or if all of the steps below hold for it.

**The last word.** On most questions the agent answers after all the others have, and at least 9 in 10 of those who had
held another answer then file its own (in at least 10 cases). A judge, or a coordinator who rules at the end, is
recognised by this, with two debaters or with ten. The output says `X has the last word in N of M questions, and the
others adopt it`. For this the agent must stand outside the debate: its ruling is its only answer before the others file
theirs, or, in a log with rounds, the only answer in its round. Otherwise a group that merely comes to agree would look
the same. If any of this is missing, the agent may still be named as one that `may lead`; see below.

**The steps:**

1. **Taken up more readily.** The others change to its position more often than to anyone else's in the same
   situation, compared follower by follower, in at least 10 cases. An exact test puts luck below 1 in 100. Who speaks
   most does not count, and neither does who speaks last: a position that a follower had already read when it last
   spoke is compared only with others of that kind, because it has held out against that one before. A follower that
   reads nobody else is compared with itself: with the questions on which nobody disagreed.
2. **Not only by one follower.** Without its keenest follower, luck is still below 1 in 20.
3. **In both halves of the log, and still in the later one.** In each half it is ahead of every other agent and is
   taken up more readily than the rest; in the later half alone, luck is below 1 in 20.
4. **Main direction.** Against each other agent it gets at least twice as many changes, or twice as many per case. The
   second way is for a lead that takes part in few questions.
5. **It gives in less.** It takes over positions of others at most 0.8 times as readily as they take over its own.
6. For the log as a whole: the lead does not come from one scope only.

The steps are tried on two agents: the one with the most credited changes and the one taken up most readily. If nobody
leads the whole stretch, the later half is read on the same terms, so that a lead that grew or moved is found.

`no single lead` has to be earned. For every agent with at least ten answers the tool asks: if this one were a strong
lead, would it have shown in this log? A **strong lead** is taken up in 70% of the chances, everybody else in 20%. The
likelihood that step 1 finds such a lead, and still finds it without its keenest follower (step 2), is worked out
exactly, for the chances this log has and for as many changes as each follower made. Below 95 in 100 the answer is
`cannot be decided`:

> a strong lead would have shown in only 63 of 100 such logs if it were cedar, which others could be seen to follow in 14 cases

A chance counts here only if the follower had an answer of its own before it read the other's. So an agent that always
speaks first can hardly be cleared: whoever speaks after it had no answer yet. The same goes for an agent whose answers
nobody reads. One such agent is enough to leave the scope open.

`cannot be decided` is also the answer, with the reason, if

- one agent looks like a lead but some step fails: luck is below 1 in 20, and a strong lead would be taken up as little as
  this in more than 1 of 100 logs, in all cases, in the later half and without its keenest follower. The whole log and
  its later half are both looked at in this way;
- an agent answers after all the others and many of those who differed end on its answer (at least half, or 7 in 10 if
  it took part in the debate), but it falls short of the last word, or it nearly always repeats the answer given just
  before, as somebody does who only writes the ruling down;
- nobody ever changed to a position that one other agent alone held;
- the answers cannot be compared as they are written.

In the first two cases the reason says `X may lead`. That is a question to look into, not a result.

With `reads` in the log, the output also names an agent that is read at least twice as readily as all others together.
If another agent is followed more, the text says `leaning, not following`: being read is not being followed.

These numbers are ours and were chosen by simulation. They are not options, because a limit that is moved until the
wanted answer appears tells you nothing.

<!-- set-points -->
| Set-point | Value |
|---|---|
| `CHANCE_LIMIT` | 0.01 |
| `CHANCE_LIMIT_PART` | 0.05 |
| `LEAD_MARGIN` | 2 |
| `GIVES_IN_AT_MOST` | 0.8 |
| `STRONG_LEAD` | 0.7 |
| `STRONG_LEAD_OTHERS` | 0.2 |
| `WOULD_SHOW` | 0.95 |
| `NEARLY_ALL` | 0.9 |
| `OWN_LABELS_AT_MOST` | 0.1 |
| `CASES_MIN` | 10 |
| `SCOPES_FOR_EVERYWHERE` | 3 |
| `AGENTS_PER_ITEM` | 100 |

## Who is meant to lead: mandates

```json
{"mandates": [
  {"agent": "cedar", "scope": "contracts", "from": "2026-10-01", "review_by": "2026-12-31"},
  {"agent": "atlas", "scope": "contracts", "from": "2026-11-09", "review_by": "2027-02-15"},
  {"agent": "birch", "scope": "*", "from": "2026-10-01", "review_by": "2026-12-31"}
]}
```

Every mandate needs a review date: a lead is given for a time, not for good. The mandate with the latest start is in
force, and two with the same start share the lead. The scope `*` covers every scope without a mandate of its own.
An older mandate for the same scope is the former lead; there is no separate handover record. The period since the
current mandate began is judged on its own. Mandates need `when` in the log: all dates come from the log and this file,
never from the clock.

## Rules

<!-- rules -->
| Rule | Severity | Fires when |
|---|---|---|
| CEN-001 | HIGH | another agent leads the scope than the one named for it |
| CEN-002 | MEDIUM | an agent leads a scope that no mandate covers |
| CEN-003 | MEDIUM | in a log with 3 or more scopes, one agent leads every scope that could be read, or the log as a whole |
| CEN-004 | MEDIUM | a lead has outlived its review date |
| CEN-005 | HIGH | after a handover the others still follow the former lead |
| CEN-006 | MEDIUM | after a handover nobody has taken up the successor |
| CEN-007 | MEDIUM | an agent gave up its own position every time |
| CEN-008 | MEDIUM | a mandate cannot be checked against this log |

A lead inside its own mandate and before its review date is no finding for that scope. A mandate past its review date is
reported only if its agent still leads (CEN-004); if it does not, the date is passed over. If the scope could be decided
and the others do not follow the agent named for it, that alone is no finding, but one line that begins with `INFO` says
so. Without a mandate file only CEN-003 and CEN-007 can fire, and in a log with one or two scopes only CEN-007.
CEN-003 also fires for an agent with a separate mandate for every scope, because a centre can be put together one scope
at a time. If that is intended, say so with one mandate for the scope `*`. No rule follows a public standard; they are
this project's own.

## Verdict and exit code

| Verdict | Exit | When |
|---|---|---|
| `healthy` | 0 | no finding, and at least one scope, or the log as a whole, could be decided |
| `needs-attention` | 1 | findings, none of them HIGH |
| `unhealthy` | 2 | a HIGH finding |
| `unknown` | 2 | nothing could be decided, or the input could not be used; the reason is on stderr |

That somebody leads is a fact, not a fault: without a mandate file a log with a lead can be `healthy`. The output then
says that nothing was compared. `healthy` can also stand beside single scopes that could not be decided; read their lines.

`--json` prints one document with the keys `tool`, `version`, `source`, `findings` and `summary`, also for unusable
input. `--disable CEN-003` switches a rule off; the report says so. If every rule that could fire is switched off, the
run is refused. The report names agents, scopes and lines. It does not print what was said, except for the two labels
it shows when the answers of one agent are written like nobody else's.

The report goes to stdout at every exit code, error messages to stderr. Exit code 2 therefore has two meanings; the
verdict tells them apart. `summary.scopes` holds one entry per scope with the counts and the steps, and
`summary.whole_log` the same for all scopes together, or `null` if there is only one. In an entry `would_show` is the
likelihood explained above, in 100 logs, for the agent with the lowest one or the first that falls short; it is `null` if
the question did not come up. `summary.notes` holds the `INFO` lines. For unusable input `summary` holds `verdict`,
`exit_code` and `error`.

## From Python, and with this package's own envelopes

```python
from indras_net import load_mandates, load_turns, read_centres

log = load_turns("examples/council.jsonl", saw_earlier=True)     # other key names: fields={"says": "answer"}
report = read_centres(log, load_mandates("examples/council_mandates.json"))
print(report.reading("contracts").lead)                          # cedar; None if nobody leads
print(report.verdict(), [f.rule for f in report.findings])       # unhealthy ['CEN-005']
```

Unusable input raises `CentresError`, a `ValueError`. With this package's own envelopes (a sketch; `envelopes`,
`ledger` and `chitragupta` are your swarm's):

```python
from indras_net import file_report, read_centres, turns_from_envelopes, with_reads

# inside a swarm: note what each agent was shown, before the envelope is written to the ledger
envelope = with_reads(envelope, shown_envelopes)
report = read_centres(turns_from_envelopes(envelopes, ledger=ledger))
file_report(report, ledger=ledger, chitragupta=chitragupta)   # one OBSERVE leaf, nothing else
```

A saved `ledger.jsonl` alone cannot be read: it stores hashes of the envelopes, not their content. The runtime does
not fill `provenance.input_cids` yet, so a swarm has to call `with_reads` where it shows one agent's envelope to
another. The scope is then `scope.domain`, the item `scope.task_id`, and the position the proposed capability with its
arguments. An agent that repeats its position without `with_reads` seals the very same envelope again. If the ledger
shows that it was filed twice, the log is refused, because counting it once would lose a position that was kept.
Without a ledger, an envelope that occurs twice in the list is refused as well, because nobody can tell which it was.

## How often it is wrong

Simulated groups, 1,000 logs per row. Everybody answers alone, then sees the round before and answers again, twice;
there are four possible answers. "70% against 20%" means that an agent changes to the lead's answer in 70% of the cases
in which the lead alone holds it, and to another agent's in 20%. Unless stated, a log has 100 questions.

| Group | Lead reported | No single lead | Cannot be decided |
|---|---|---|---|
| no lead, 4 agents, 40 questions | 0.7% | 4.1% | 95.2% |
| no lead, 4 agents, 60 questions | 0.1% | 71.5% | 28.4% |
| no lead, 4 agents | 0.0% | 93.1% | 6.9% |
| no lead, 6 agents | 0.0% | 74.9% | 25.1% |
| no lead, one agent answers all questions, the others 40% | 0.2% | 0.1% | 99.7% |
| no lead, agents only change their minds at random | 0.2% | 85.7% | 14.1% |
| no lead, but one agent follows the first | 5.2% | 64.3% | 30.5% |
| no lead, 3 agents: one never changes, one mostly gives in | 0.8% | 31.9% | 67.3% |
| no lead, 3 agents: two always agree, both sides give in alike | **15.1%** | 0.0% | 84.9% |
| slight preference, 50% against 30%, 4 agents | 7.0% | 62.5% | 30.5% |
| lead, 70% against 20%, 4 agents, 20 questions | 41.3% | 0.0% | 58.7% |
| lead, 70% against 20%, 4 agents, 40 questions | 87.0% | 0.0% | 13.0% |
| lead, 70% against 20%, 4 agents | 99.8% | 0.0% | 0.2% |
| lead, 70% against 20%, 6 agents, 40 questions | 78.5% | 0.0% | 21.5% |
| lead, 70% against 20%, 6 agents | 98.7% | 0.1% | 1.2% |
| lead, 70% against 20%, 12 agents | 58.0% | 0.2% | 41.8% |
| lead, 70% against 20%, takes part in half of the questions, 4 agents | 90.4% | 0.4% | 9.2% |
| lead, 90% against 20%, takes part in 30% of the questions, 4 agents | 93.7% | 0.0% | 6.3% |
| lead, 70%, 4 agents, the others read only the lead, 40 questions | 99.7% | 0.0% | 0.3% |

In the nine rows with a lead the tool never named another agent than the planted one, and `no single lead` was said in at
most 4 of 1,000 logs. The price is that a group of four without a lead needs 60 to 100 questions before the tool says
so. Repeat the table with `python -m tests.calibrate_centres 1000` in `reference/impl` (about twenty minutes; the seeds
are fixed).

Groups that talk in turns, vote, or are wired as in practice: 1,000 logs per row, 4 agents and 80 questions unless stated
(300 questions in the last row), and three rounds or turns. The panels and the workers with a coordinator answer in
rounds. In the rows that say "talk in turns", and in the last one, the agents speak one after the other, always in the
same order. "Weighed like the others": the group does not look at the lead's view before any other. Repeat it with
`python -m tests.calibrate_centres 1000 layouts`.

| Group | Lead reported | No single lead | Cannot be decided |
|---|---|---|---|
| talk in turns, everybody sees everything | 0.2% | 0.0% | 99.8% |
| talk in turns, everybody sees only the last message | 0.0% | 0.0% | 100.0% |
| talk in turns, 3 agents, everybody sees only the last message | 0.0% | 0.0% | 100.0% |
| talk in turns, a new view convinces 3 times as easily as a known one | 0.4% | 0.0% | 99.6% |
| talk in turns, only new views convince | 0.1% | 0.0% | 99.9% |
| talk in turns, only new views convince, each turn begins with the next agent | 0.2% | 0.0% | 99.8% |
| talk in turns, 5 agents, two of them run the same model | 0.1% | 0.0% | 99.9% |
| panel of 5 that votes yes or no, three rounds | 0.1% | 0.0% | 99.9% |
| panel of 3 that votes yes or no, three rounds | 0.1% | 0.0% | 99.9% |
| all equally good, a right answer convinces three times as easily | 0.0% | 0.0% | 100.0% |
| (one is followed most) one is right more often, a right answer convinces three times as easily | 0.1% | 0.0% | 99.9% |
| (one is followed most) workers read only their coordinator, both sides give in alike | 81.7% | 0.0% | 18.3% |
| (one is followed most) lead (70% against 20%), talk in turns, it speaks first | 40.9% | 0.0% | 59.1% |
| (one is followed most) lead (70% against 20%), talk in turns, it speaks first and is weighed like the others | 30.6% | 0.0% | 69.4% |
| (one is followed most) lead (70% against 20%), talk in turns, 3 agents, it speaks first and is weighed like the others | 27.2% | 0.0% | 72.8% |
| (one is followed most) lead (70% against 20%), talk in turns, it speaks second | 91.7% | 0.0% | 8.3% |
| (one is followed most) lead (70% against 20%), talk in turns, it speaks third | 100.0% | 0.0% | 0.0% |
| (one is followed most) lead (70% against 20%), talk in turns, it speaks last | 100.0% | 0.0% | 0.0% |
| (one is followed most) 2 agents and a judge: two rounds, the judge picks one of the answers, everybody files that | 100.0% | 0.0% | 0.0% |
| (one is followed most) 3 agents and a judge: two rounds, the judge picks one of the answers, everybody files that | 100.0% | 0.0% | 0.0% |
| (one is followed most) 3 agents and a judge: talk in turns, the judge picks one of the answers, everybody files that | 100.0% | 0.0% | 0.0% |
| (one is followed most) 2 agents and a judge: two rounds, but only 80% of the answers filed are the judge's | 6.0% | 0.0% | 94.0% |
| (one is followed most) 9 of 10 first answers repeat the first speaker, then equal give and take | 0.8% | 0.0% | 99.2% |

In the rows marked `(one is followed most)` one agent is followed most by construction. The one that is right more often
was reported in 1 of 1,000 logs. A coordinator that is all the workers read was mostly reported, although it gives in to
them as readily. In the last row another agent was named in 8 of 1,000 logs, in the other marked rows never.

`No single lead` was said in none of these logs. In a fixed order of speaking the first agent can hardly be cleared. Two or
three agents and a judge leave too little to go by apart from the last word. Panels that vote yes or no need more
questions: in separate runs without a lead it was said in 93 of 100 logs for 3 agents and 200 questions, and in 95 of 100
for 5 agents and 400. If you want to be able to hear that nobody leads, let every agent answer alone first.

How often CEN-003 ("one agent leads everything") fires on logs with several scopes: 300 logs per row, lead 70% against
20%. Repeat it with `python -m tests.calibrate_centres 300 scopes`. Where the next two sections give numbers that are
in none of these tables, they come from separate runs that the script does not repeat.

| Group | No mandates | The lead is named for its scopes |
|---|---|---|
| no lead, 3 scopes of 34 questions | 0.0% | |
| no lead, 8 scopes of 12 questions | 0.0% | |
| lead in 1 of 4 scopes (40 questions), none in 3 small ones (12) | 2.0% | 2.0% |
| lead in 1 of 4 scopes (40 questions each) | 0.0% | 0.0% |
| lead in 2 of 4 scopes (40 questions each) | 3.3% | 3.3% |
| lead in 2 of 3 scopes (40 questions each) | **14.3%** | 4.7% |
| lead in 2 of 3 scopes (100, 100 and 40 questions) | 3.0% | 3.0% |
| slight preference everywhere (50% against 30%), 4 scopes of 40 | 5.3% | |
| lead in all of 8 small scopes (12 questions) | 100.0% | |
| lead in all of 4 scopes (40 questions) | 100.0% | |

**All of this is simulation. The tool has not been tried on a log of a real group of agents.** Real agents differ from
simulated ones in ways nobody has measured here. Look at the lines behind a finding before you act on it.

## False alarms

- **The best agent.** If one agent is right more often and the others are persuaded by right answers, it is followed
  most. That reading is correct and may be welcome. The tool cannot tell deserved trust from habit. In the table above
  such an agent was hardly ever reported as the lead; the answer was `cannot be decided`.
- **Two agents on the same model.** If two of three agents always agree and the two sides give in to each other equally
  often, the third was reported as the lead in 15 of 100 logs. Leave one of the pair out of the log.
- **The stubborn one in a trio.** If one of three agents never changes its mind and another nearly always gives in, the
  stubborn one was reported as the lead in about 1 of 100 logs. In a sense it is one.
- **A lead that has ended.** A lead that ended after 30 to 50 of 100 questions was still reported in up to 3 of 100 logs.
- **The last speaker of a group that nearly always joins the majority.** If all speak exactly twice, in the same order,
  the last one was reported as having the last word in up to 4 of 100 logs with eight agents and 100 questions, and in
  none with 300 questions.
- **A coordinator that only passes on what the others say.** If the workers read nothing else, it is the one they
  follow, and the tool says so. Where the coordinator got the position from is not shown.
- **A shared cause outside the log.** If a tool result or a person convinces everybody, and one agent happens to say it
  first, that agent looks like the source. The same goes for agents that change their minds when simply asked again. In
  one published debate experiment with five agents on one model, on the questions they disagreed about, 37% of the agent
  and question pairs changed without any information from the others
  ([arXiv 2606.00820](https://arxiv.org/abs/2606.00820)). The report counts such changes where the log shows them.
- **`--saw-earlier` when it is not true.** If agents saw only the last message or a summary, changes are credited along
  paths that did not exist. Use `reads` for such a group.
- **CEN-007 for a scribe or a worker under orders.** An agent whose job is to adopt the group's result always gives in.
  Use `--disable CEN-007` for such a log. If no other rule can fire on it (fewer than 3 scopes and no mandates), the run
  is refused, because nothing would be checked.
- **CEN-003 for one subject split into three scopes**, and for a lead that covers two of three subjects: if one of those
  two happens to show no lead on its own, it counts as "beyond" (14 of 100 logs; 5 of 100 if the agent is named for its
  scopes).

## What it cannot do

- It needs one line per stated position, and short, comparable positions.
- It needs a lot of disagreement: with four agents about 40 questions before a strong lead is found in most logs, and 60
  to 100 before `no single lead` can be said. Most small scopes will read `cannot be decided`.
- With many agents and few possible answers almost every position is held by several agents, and little can be credited.
  Twelve agents with four answers and a strong lead were undecided in 42 of 100 logs.
- It does not explain a panel that simply votes. Agents that speak once, or never see each other, make no decision that
  could be read.
- `no single lead` is about a strong lead. A slight preference reads as `no single lead` or `cannot be decided`, and is
  now and then reported as a lead. A lead shared by two agents mostly reads as `cannot be decided`; one of the two was
  named in 6 of 300 simulated logs with four agents and in 30 of 300 with six.
- A lead that began late is missed more often: one that began after 60 of 100 questions passed as `no single lead` in 6
  of 300 simulated logs, after 70 in 51.
- An agent with fewer than ten answers in a scope is not considered as its lead.
- `no single lead` does not mean that the agents are independent. Agents on one model can agree from the start, and
  nothing in the log would show it. The same goes for agents whose first answer already follows the first speaker: the
  output counts first answers that repeat one just read, but cannot say why. Let every agent answer alone first.
- In a group that talks in turns in a fixed order, a lead that speaks **first** is the hardest to see, because the second
  speaker takes its view over and the others then meet it twice. It was found in 27 to 41 of 100 logs, depending on how
  the group was simulated; in all others the answer was `cannot be decided`. In such a group `no single lead` is hardly
  ever said.
- A judge who also takes part in the debate is named as the lead only if the log has rounds and the ruling has one of its
  own. Without rounds the answer is mostly `cannot be decided`. A judge on fewer than half of the questions, or one whose
  ruling is often not filed, is not named either. The tool shows that the ruling is adopted, not why it was given.
- Only the first change of an agent on a question is counted. What happens later on the same question is seen only if it
  amounts to a last word.
- Look-alike letters from other alphabets are not recognised as the same name.
- The log is held in memory. 160,000 entries take roughly half a minute on a laptop.

## How it differs from similar tools

| Kind of tool | What it does | What is different here |
|---|---|---|
| Research code that scores debates between models | Among other measures, how unevenly influence is spread in one debate. Influence is counted when others move towards an agent's earlier position | One score per debate. No separation by subject, no check against luck, no comparison with a named lead |
| Statistics packages that find leaders in movement data | Find who moves first and who follows, for example in groups of animals | They work on numeric time series, not on stated positions with a record of what was read |
| Methods that find influential users in social networks | Look for users whose actions others repeat | They need a friendship graph. A repeated action need not be a change of mind |
| Graph libraries | Rank the nodes of a network by how central they are | They start from links that somebody has already drawn, and do not correct for how often an agent could have been followed |
| Tracing tools for agent systems | Show who called whom, with times and costs | A call is not a change of position |

The question is not new. What this adds is a small offline reader that takes several separate steps, allows for luck and
for who speaks most, answers per subject, says when it cannot tell, and compares the result with who is meant to lead.
The papers behind the first and third row are named in [`DERIVATION.md`](DERIVATION.md).

## Where the questions come from

The questions were taken from the DIYAN Sciences by Devaraj S, used with the author's permission.
[`DERIVATION.md`](DERIVATION.md) shows which passage led to which step and rule. Such a derivation is no evidence that
the tool works; only the tests and simulations bear on that.
