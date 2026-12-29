# Comments on your pages (Buffer)

FreeHand can tell you when someone comments on your Facebook, LinkedIn or
YouTube page, suggest a reply, and post it when you say yes. It works through
[Buffer](https://buffer.com), which collects the comments from your pages.
Buffer has a free plan.

## Setting it up

1. In Buffer, connect your pages, if they aren't there yet.
2. Open [Buffer's API page](https://publish.buffer.com/settings/api) and make a
   key. It needs these permissions: `account:read`, `posts:read`,
   `engagements:read` and `engagements:write`.
3. In FreeHand, go to Connections, find "Comments on your pages", paste the
   key and choose "Save the Buffer key". FreeHand checks it with Buffer and
   says which pages it reaches.
4. Go to Scheduled jobs, choose "Tell me about new comments on my pages", and
   add the job. Or ask in the chat: "Watch my pages for comments".

## What it does

- Every hour, FreeHand asks Buffer for the comments and mentions with no
  answer. That's free: no AI is used.
- The first time, it tells you about the ones already waiting. After that, it
  tells you about each new one once, and once more if it's still waiting after
  two days.
- If you chose a suggested reply, the AI is asked once for all the new
  comments together, and only when there are any.
- To answer, say for example "Answer Gary's comment". You see the comment and
  the reply, and nothing is posted before you say yes.

## Good to know

- Likes and private messages aren't included, only comments and mentions.
- Buffer calls this part of its service experimental, so it may change.
- A free Buffer plan allows 1,000 requests a month for each page. Checking every
  hour uses about 720 in all.
- Each person on a FreeHand has their own key, and only their own pages. The key
  is kept encrypted. It goes when they remove it, or leave.
- Comments are other people's words. The AI that suggests replies has no tools,
  and what you're asked to approve shows the comment as Buffer sent it.

The code is in `core/comments.py`.
