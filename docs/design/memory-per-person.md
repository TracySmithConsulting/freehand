# A memory store for each person: design note

Status: a proposal for Tracy to read and change, before any code is written.

## Now

Everyone on a FreeHand shares one Hindsight bank. Each memory is labelled with
whose it is (`person:<id>`), and with `shared` if it's for everyone. Every
search asks only for the person's own label and `shared` (`long_memory._scope`).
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

Which bank is whose is kept in the settings, with a random ending
(`freehand-sam-3f2a`). So two FreeHands on one Hindsight can't mix, and someone
added again with an old name doesn't get the old memories.

A FreeHand with one person changes nothing, apart from using the shared bank
for anything shared later.

## What it touches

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

Cut off at any point, it starts again without doubles. If it can't finish, that
person keeps the old bank and nothing is deleted. Backups from before every
update (0.1.51) are the way back. An older backup that's put back is moved again.

Hindsight's summaries don't travel with chosen documents, so it makes them again,
which may use a little AI.

## In three steps

1. **Try the move** in a throwaway Hindsight: do labels, dates, corrections and
   forgotten memories survive it? What does it cost? Nothing is built on until
   this is known.
2. **Separate banks for new memories**, the Memory page, leaving, and backups.
3. **Move the memories that are there.**

Steps 2 and 3 are released together, so nobody's memories are split between two
banks.

## What it doesn't do

- Hindsight itself has no password on the computer it runs on, so another program
  there can still read every bank. That's so today too.
- It doesn't show the owner anyone else's memories, now or later.

## To decide

1. For everyone by itself, or a setting that's off at first (the review suggested
   that)? Proposed: by itself. A setting means two ways to keep correct, and most
   people wouldn't find it.
2. When? Proposed: before the first family, office or hosted customer with more
   than one person.
