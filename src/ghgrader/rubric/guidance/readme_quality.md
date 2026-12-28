## README Quality

Evaluate the quality and usefulness of the project's README for someone who has never seen the project before.

Consider:

* Whether it clearly explains what the project does
* Whether the architecture or major components are described
* Whether setup and usage instructions are provided
* Whether required environment variables and configuration are documented
* Whether deployment or production notes are included
* Whether the documentation accurately reflects the codebase

### Scoring

**1.0: Excellent**
Clearly explains what the project does, how it is built, how to run it, what configuration it requires, and how it is deployed. Written so that someone unfamiliar with the project can understand and use it.

**0.75: Good**
Provides a clear overview and useful setup instructions, but is missing one of the following: architecture, configuration, or deployment information.

**0.5: Adequate**
Explains what the project is but provides little additional context. Setup instructions are thin, incomplete, or largely assumed.

**0.25: Poor**
Contains only a title and brief description, or consists primarily of generic framework boilerplate that has not been meaningfully customized.

**0.0: Very Poor**
No README is provided, or the README contains no useful information.

### Copied or Inaccurate Content Concern

Look for evidence that the README was copied or generated without being adapted to the project. Examples include:

* Unedited framework scaffolding such as "Getting Started with Create React App"
* Generic documentation that does not describe the actual project
* Polished feature descriptions that are not supported by the code
* Setup or configuration instructions that do not match the repository

If content appears copied, generic, or inconsistent with the actual codebase, report it as a **CONCERN**.

**Do not automatically lower the score based on suspicion alone.** Only lower the score when the copied, generic, or inaccurate content materially reduces the README's usefulness.

### Evaluation Rule

Judge the README against the actual project evidence provided. Verify important claims against the available source code, configuration, and project structure where possible. Do not award points for documentation that describes functionality or deployment behavior that the repository does not support.
