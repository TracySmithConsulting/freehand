# A memory store for each person: design note

Status: agreed with Tracy on 29 December 2026: for everyone, by itself, with no
setting. Built the same day (`core/memory_stores.py`), after a trial.

## Before

Everyone on a FreeHand shares one Hindsight bank. Each memory is labelled with
whose it is (`person:<id>`), and with `shared` if it's for everyone. Every
search asks only for the person's own label and `shared`.
That works, and was checked against a real Hindsight in November 2026.

Two weak spots:

- One forgotten or mistyped label rule in the code would show one person's
  memories to another. Hindsight's default also returns unlabelled ones.
- The owner can choose a bank that another program uses too. Then everyone's
  private memories are written where that program can read them.

## The plan

- **The owner keeps the bank they have.** Nothing in it is moved or changed,
  except what belongs to someone else (below).
- **Each other person gets a bank of their own**, made when it's first needed.
- **One more bank holds what's shared with everyone.**
- **The labels stay**, as a second lock.
- **If FreeHand can't tell whose bank to use, it uses none.** It never falls
  back to the owner's.

Which bank is whose is kept in `vault/memory_stores.json`, with a random ending
(`freehand-for-sam-3f2a91c0`). So two FreeHands on one Hindsight can't mix, and someone
added again with an old name doesn't get the old memories.

A FreeHand with one person changes nothing, apart from using the shared bank
for anything shared later.

## What it touched

| Part | Change |
| --- | --- |
| Recall | Asks the person's bank and the shared one at the same time |
| Memory page | Lists both; each memory knows its bank, for Correct and Forget |
| Choosing a bank | Changes only the owner's own |
| Bringing in chats from ChatGPT or Claude | Goes to the person's bank |
| Someone leaves | Their bank is deleted, or merged into the owner's |
| Backups | Hold every bank, not one; older backups can still be put back |

## Moving what's there

Hindsight can export chosen documents from one bank and merge them into another.
Its own description says this uses no AI. Per person:

1. Export their documents, and import them into their new bank.
2. Count both, and compare the text.
3. Only if everything matches, use the new bank, and then delete their documents
   from the old one.

This goes 50 documents at a time, in the background after a start, and only once
the backup from before the update is made. New memories go to the new bank at
once. Until everything has moved, both banks are searched, so nothing is missing
meanwhile. Cut off at any point, it starts again without doubles. If a copy isn't
the same, nothing is deleted and the old bank stays in use. Backups from before every
update (0.1.51) are the way back. An older backup that's put back is moved again.

Hindsight's summaries don't travel with chosen documents, so it makes them again,
with a little AI (see the trial).

## What the trial showed (29 December 2026)

A throwaway Hindsight 1.1.0, sealed off, with a pretend AI that counted its
requests, and 113 made-up memories of three people.

- **Nothing was lost or changed.** Facts, corrections, dates, names and labels
  were the same after the move. 40 documents took about 2 seconds.
- **Running it twice made no doubles.**
- **Deleting the originals left nothing behind:** no facts, summaries or
  forgotten ones. With no label rule at all, a search of the old bank found none
  of Sam's. Everyone else's memories were exactly as before.
- **AI:** none to move facts. About one request for every six memories to make
  the summaries again.
- **Forgotten memories stay forgotten.** They aren't moved, so they can't be
  brought back afterwards (only Hindsight's own console could). Their documents
  do travel, with the original words, so those are left out and deleted.
- **Searching two banks at once** took 0.28 seconds, against 0.24 for one.
- **A bank that isn't there** gives an error, and asking doesn't make one.

Copying the whole bank and trimming it also worked, with no AI at all. It isn't
used, because everyone's memories would be in one person's bank for a moment.

Things to know when building: the export needs `include_bank_config=false` and
`include_history=false` with `document_id`, and the import `mode=merge`. The
code uses `document_conflict=replace`, so a half-made copy is made whole. A copied
memory gets a new id.

## What the finished code showed

The same throwaway setup, with 1,620 made-up memories, while Hindsight was still
writing its summaries:

- **Killed four times partway.** After each one, everyone had exactly their own
  memories. At the end none were missing, doubled or left behind. It took about
  three minutes, with no AI for the facts.
- **A backup** of everyone's took 5 seconds, and putting it back 50.
- **Someone leaving** took 4 seconds to delete 960 memories, and 49 to give 300
  to the owner.
- **Hindsight couldn't make a new bank** once it held a few thousand memories, and
  couldn't put a backup back either. Each bank gets a search index, and Docker's
  64 MB of shared memory is too little to make one. Both compose files now give
  it 1 GB. A Hindsight without that keeps everyone in the old bank, by label.

- **Searching two stores of over a thousand memories at once** took 0.7 seconds,
  against 0.24 for one.

Not tried: a real AI.

## What it doesn't do

- Hindsight itself has no password on the computer it runs on, so another program
  there can still read every bank. That's so today too.
- It doesn't show the owner anyone else's memories, now or later.

## Decided

- **For everyone, by itself.** The review suggested a setting that's off at first.
  That means two ways to keep correct, and most people wouldn't find it.
- **When:** released before the first family, office or hosted customer with more
  than one person.
