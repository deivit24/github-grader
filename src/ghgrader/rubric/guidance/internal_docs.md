## Comments & Internal Docs

Evaluate how well the **code itself is documented** through docstrings, comments, schema explanations, and workflow notes.

The deterministic stage already counted markdown files. **Do not use the number of markdown files as part of this score.**

Consider:

* Whether functions and modules have useful docstrings
* Whether docstrings explain contracts, inputs, outputs, or important behavior
* Whether complex or non-obvious logic has explanatory comments
* Whether data shapes, schemas, or workflows are clearly described
* Whether documentation is useful rather than simply repeating what the code does

### Scoring

**1.0: Excellent**
Functions and modules carry useful docstrings that explain their contracts. Complex logic is appropriately annotated, and important data shapes or schemas are clearly described.

**0.75: Good**
Key functions are documented, with some useful explanatory comments for complex or non-obvious logic.

**0.5: Adequate**
There are occasional docstrings or comments, but documentation is inconsistent or incomplete.

**0.25: Poor**
There is almost no meaningful documentation, or the available documentation consists primarily of auto-generated stubs.

**0.0: Very Poor**
There is no documentation of any kind in the sampled code.

### Evaluation Rule

Judge the documentation visible in the **sampled source code only**. Do not award points based on markdown files, README files, or documentation that was not included in the sampled code.
