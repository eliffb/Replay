# How I turned agent failures into tests

An AI agent is a loop that calls a model and then does things: sends an e-mail,
charges a card, writes a file. When the process dies in the middle, the loop
has to continue somewhere, and the one question that matters is whether the
last thing it did happened.

I built [Replay](https://github.com/eliffb/Replay), a small engine that runs
agents durably, to find out how much of that can be answered by tests instead
of by hope. This is what I learned, in the order that it surprised me.

## A run is a log

Every step of a run (the model's request, its answer, a tool call, the result)
is an event appended to PostgreSQL with a sequence number. The state of a run
is not stored; it is computed by folding the events. A worker that dies leaves
the log behind, and another worker folds it and goes on.

This is not new (it is event sourcing), but it has a side effect that I did not
plan for: a failure becomes an *input*. If I can kill a worker at an exact point
and look at the log it left, the failure is a test case, not a story.

## Three failures, three tests

The worker dies after the side effect, before it writes the result. This is
the interesting one. The e-mail was sent; the log does not say so. Retrying
sends it twice; skipping it may lose it. Before a tool runs, the engine writes
that the call *starts*. If a new worker finds a start without a result, it asks
the tool whether the call happened (a payment can be looked up), and if the
tool cannot say, the run stops and a person decides.

The test kills real worker processes 100 times at random points while they call
a payment tool and an e-mail tool, and then counts what really happened in the
outside world (a file that stands for it):

| Tool | Run ended | Side effects | Runs |
|---|---|---:|---:|
| payment | succeeded | 1 | 22 |
| e-mail | succeeded | 1 | 14 |
| e-mail | waiting for a human | 1 | 11 |
| e-mail | waiting for a human | 0 | 6 |

No side effect happened twice. Look at the last two rows: for 17 e-mail runs the
engine could not know, and it was right to ask: in 11 of them the e-mail had
gone out, in 6 it had not. A guess in either direction would have been wrong
some of the time. That is why I call the goal *effectively once* and not
exactly once.

**A worker is frozen, not dead.** A process that stalls for a minute (a long
garbage collection, a laptop that sleeps) loses its lease, another worker takes
over, and then the first one wakes up and writes. Every lease carries a number
that only grows, and the database refuses a write with an old number. The test
freezes a worker in the middle of a model call, moves a fake clock past its
lease, lets a second worker finish the run, and then wakes the first one. Not a
single write of the first worker gets through.

**Redis is down when a run is created.** The run and its queue message are
written in one Postgres transaction (an outbox); a separate publisher copies
the message to Redis whenever it can. The test creates runs while Redis is
unreachable, brings Redis back, and checks that every message arrives and none
is left in the outbox.

## Then break everything at once

Single failures are easy to get right. The chaos test starts a whole stack and,
while new runs arrive, kills a worker, kills all workers, kills Redis and
Postgres and the model, and slows the network. Afterwards it checks seven
statements against the database, for example *no side effect happened twice*
and *every accepted run ended or asks a person*. The last full run accepted 269
runs; 264 succeeded and 5 wait for a person (their e-mail was in flight when the
worker died). Twelve runs were taken over from a dead worker.

Two things I would repeat. A check that cannot fail proves nothing, so there is
a test that breaks each statement on purpose and expects the check to say so.
And the surprise: most of my time went not into the engine but into *reading
the output*. The crash logs contained "generator didn't yield" and "event loop
stopped", which sound like bugs in my code. They were lines of source code that
a traceback formatter printed as context around an expected connection error.
I turned the formatter off, and the next run showed only the errors that were
real.

## A bug report that is also a test

Because a run is a complete recording, it can be played back without a network
(the same answer every time), or run again with a different prompt or model
while the recorded tool results are fed back. Then the first difference is the
point where behaviour changed:

```
First difference at line 1:
- call echo {"text":"The app crashes when I press save."}
- answer label: bug
+ answer label: question
```

`replay to-test <run>` turns a run into a pytest file with its recording as the
fixture. When something goes wrong in production, the run that went wrong is
the regression test, minus the secrets that the tool recognises and strips
(it cannot recognise all of them, so read the file before committing it).

## What it does not do

It has no authentication, one database and one Redis with no failover, and
every number I measured comes from a laptop and a scripted mock model. The
prompt-injection table in the README shows that an agent holding a tool that
can send data out can still be made to send it. A defence for that does not
exist yet; it is a question of how few such tools an agent gets.

The tests, the chaos run and the benchmarks are in the repository, and the
README names the test behind every claim (a test checks that the names are
real). To run it you need Docker:

```bash
cp .env.prod.example .env.prod
docker compose --env-file .env.prod -f docker-compose.prod.yml up -d --build --wait
```
