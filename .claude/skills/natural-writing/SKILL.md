---
name: natural-writing
description: Edit prose people will read (web copy, posts, emails, reports) in Turkish or English so it is clear, specific and natural, with every fact unchanged. Use before any new or changed text is published or sent, and when asked to make text sound human or less like AI. Not for code, commit messages or agent instructions.
---

# Natural writing

The aim is text that tells its reader something specific in plain words. Patterns common in machine text
are clues to vague thinking, not proof of who wrote it: people use them too. Removing the clue without
fixing the vagueness helps nobody. Never say a text will pass an AI detector.

## Facts are fixed

- Do not change numbers, names, dates, prices, quotes, links, or legal and safety wording. That includes
  conditions, negation and degree: "may", "at least", "most", "only".
- Do not invent anything to sound human: no customer, figure, experience, opinion or quote.
- If a sentence is vague because a fact is missing, ask for the fact. Until it arrives, cut the sentence
  or leave it plain, and list the question with the result.
- If a claim looks wrong or out of date, keep it and ask. Do not quietly correct it.

## Steps

`S` is this skill's directory. Use `--lang tr` or `--lang en`.

1. **Read** the whole text. Say in one line who reads it and what they should know or do afterwards.
   Keep the original in its own file.
2. **Check**: `python3 S/scripts/check_text.py check before.txt --lang tr`
3. **Load one reference**, for the language of the text: [turkish.md](references/turkish.md) or
   [english.md](references/english.md). Write Turkish as Turkish; do not translate an English draft
   sentence by sentence.
4. **Rewrite** for the reader in step 1. A finding is a place to look. Keep the wording if it is right
   there, such as a formal ending in a contract. Look past the findings too: the checker knows phrases,
   not whether a paragraph says anything.
5. **Compare facts**: `python3 S/scripts/check_text.py compare before.txt after.txt --lang tr`
   It compares numbers with their units, dates, links, quotes, names and negation. Explain or undo every
   difference; a line starting with `look:` may be harmless. Then read both versions side by side for what
   it does not see:
   - numbers written as words (five, beş), and relative dates (tomorrow, yarın)
   - a single name that starts a sentence, unless it also stands inside a sentence somewhere; names in
     lower case
   - which thing a number, name or negation belongs to: a swap is only a place to look, and can be missed
   - a Turkish negative command without an ending (yapma), unless it ends the sentence: it looks like the
     noun
   - negation by another word (closed, impossible, kapalı, hariç)
   - a unit further away than the next word; inch and foot marks
   - degree, time and conditions (at least, may, only, if, before; en az, belki, önce, -sa), legal and
     safety wording
   - ordinary words: "the red valve" and "the blue valve" look the same

   `--json` gives `{"differences": [...], "limits": [...]}`; `limits` is this list. Files above 500,000
   bytes are refused; split them.
6. **Check again**, then read the result once as its reader. Stop there. Chasing zero findings makes
   text worse.

## Return

The text, then briefly: open questions, the sentences you cut (each one listed), facts that differ and
why, and findings you kept on purpose.
If the original was already clear, say so and leave it alone.
