## Commit Hygiene

Evaluate commit hygiene based on **message quality and message-to-file coherence only**.

The deterministic stage already measures commit cadence and commit size. **Do not re-score those factors.**

For each commit, consider:

* Whether the commit message clearly describes what changed
* Whether the message provides useful context or intent when appropriate
* Whether the files changed match what the commit subject claims
* Whether the commit history reads as a coherent narrative of the work

### Scoring

**1.0: Excellent**
Messages clearly state what changed and usually why. Each commit's changed files match its subject, and the history reads as a coherent narrative of the work.

**0.75: Good**
Messages are mostly descriptive, with only a few vague entries. Changed files generally match the commit subjects.

**0.5: Adequate**
Mixed quality. Some commits have meaningful messages, while others use vague subjects such as "update" or "fix." Some commits also touch files unrelated to what their subjects claim.

**0.25: Poor**
Most commit subjects are generic, and there is little clear relationship between the subject and the files changed.

**0.0: Very Poor**
Messages are consistently meaningless, such as "update," "asdf," or "final," or commit subjects actively misdescribe the changes they contain.

### Evaluation Rule

Check the listed files for each commit against that commit's subject. A commit titled **"add login endpoint"** that changes twenty unrelated files should be treated as a **message-to-file coherence failure**, not good commit hygiene.

Judge only the evidence provided in the commit history and changed file lists.
