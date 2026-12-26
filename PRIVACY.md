# FreeHand privacy policy

Last updated: 25 December 2026

FreeHand is made by Tracy Smith Consulting. This policy covers FreeHand
itself and the FreeHand app for Windows, including the copy in the
Microsoft Store.

## The short version

- **FreeHand runs on your own computer**, or on a server you choose. What
  you tell it and what it keeps stays there.
- **Nothing is sent to us.** Tracy Smith Consulting doesn't receive your
  chats, files, memories, screen, keys or anything about how you use
  FreeHand. There's no telemetry, no analytics, no advertising and no
  account with us.
- **FreeHand only talks to the services you set up or ask it to use**,
  such as the AI service you choose. What goes to them is covered by their
  own privacy policies.

## What FreeHand keeps on your computer

- Your chats, tasks, notes, memories and documents.
- Your settings, and who may use your FreeHand.
- Sign-ins and keys for the services you connect. These are encrypted.
- A backup of all of that for each of the last seven days, unless you turn
  it off, so something you delete can stay in one for up to a week.

It's all in FreeHand's own data folder, so you can copy it or delete it
whenever you like. When the Windows app uninstalls FreeHand, it asks
whether to keep a copy in your Documents folder first.

## What leaves your computer, and only when

- **The AI service you choose.** To answer you, FreeHand sends your
  message and what's needed to answer it, such as earlier messages, a
  document you're working on or a picture of your screen, to the AI
  service you picked when setting it up (for example OpenRouter, OpenAI,
  Anthropic or Google). That service's own privacy policy applies. If you
  choose Ollama on your own computer, this stays on your computer too.
- **Accounts you connect.** If you connect email, a calendar, a chat app
  such as WhatsApp, Telegram or Slack, or another service, FreeHand reads
  and acts there when you ask it to. Sending, posting, paying and deleting
  wait for your yes. Those services' own privacy policies apply.
- **Websites.** When you ask FreeHand to look something up or use a
  website, it visits that website, as your own browser would.
- **Notifications, if you switch them on.** FreeHand can notify a phone or
  another device when it needs you. A device can only be woken through its
  own maker's notification service (Google's, Apple's, Mozilla's or
  Microsoft's), so FreeHand hands each notification to that service. It's
  locked so that only your device can open it: the service can see that
  your FreeHand sent your device something, and when, but can't read it.
  Notifications are off until you switch them on for a device, and you can
  switch them off again there. That service's own privacy policy applies.
- **Checking for updates.** Once a day FreeHand asks GitHub which version
  is the newest, so it can tell you about an update. That sends nothing
  about you. You can switch it off by adding `FREEHAND_UPDATE_CHECK=off`
  to FreeHand's settings file (`.env`).
- **Installing and updating.** FreeHand and the parts it runs on are
  downloaded from GitHub and the usual software sources for Linux. The
  first time you use voice, the speech model is downloaded once from
  Hugging Face. Your voice itself is turned into text on your computer.

## The FreeHand app for Windows

- It installs FreeHand on your computer, in its own small Linux (WSL), and
  starts it, if you choose, when you sign in to Windows.
- It can let FreeHand see the window in front of you and act on your
  computer. It sends what's on screen, and the results of actions you
  approve, only to the FreeHand it's set up or paired with, and to no one
  else. Its pairing is stored on your computer, encrypted for your Windows
  account.

## Shared FreeHands

If several people use one FreeHand, for example in a family or an office,
the person who runs it can see what it stores. On a family FreeHand,
parents can see their children's chats or summaries, as they choose.
Before you use someone else's FreeHand, ask them how they've set it up.

## Children

FreeHand isn't made for children to use on their own. A parent who runs
FreeHand can add a child, with limits the parent sets. A child's own
device gets no notifications unless a parent allows it, because that lets
Google's or Apple's notification service know the device uses FreeHand. Tracy Smith
Consulting doesn't collect anything about children, or anyone else.

## Changes

If this policy changes, the new version will be here, with a new date at
the top. The history of every change is kept on GitHub.

## Questions

Open an issue at
[github.com/TracySmithConsulting/freehand/issues](https://github.com/TracySmithConsulting/freehand/issues).
Please don't put anything private in an issue, because issues are public.
