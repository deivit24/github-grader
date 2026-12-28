## Repository Organization

Evaluate whether the repository layout is appropriate for the **type and scope of the project**.

Consider:

* Whether the folder and module structure makes the project's shape easy to understand
* Whether source code, configuration, tests, and assets are logically separated
* Whether related functionality is grouped appropriately
* Whether the structure follows common conventions for the project's language, framework, and ecosystem
* Whether the organization is proportional to the project's complexity

### Scoring

**1.0: Excellent**
The structure makes the project's shape immediately obvious. Configuration, source code, tests, and assets are clearly organized, and the repository consistently follows the conventions of its language and ecosystem.

**0.75: Good**
Sensible and conventional structure with only minor clutter, an occasional odd placement, or a small organizational inconsistency.

**0.5: Adequate**
Some organization is present, but there are flat areas, mixed concerns, or an ad hoc layout that makes parts of the project harder to navigate.

**0.25: Poor**
Mostly flat structure with source code, configuration, assets, and other concerns mixed together.

**0.0: Very Poor**
No discernible structure, or the repository is effectively a dump of unrelated files at the root.

### Evaluation Rule

Judge the layout based on what **this type of project actually needs**.

Do not penalize a small or simple project for lacking unnecessary hierarchy. For example, a single-purpose script does not need a package hierarchy simply for the sake of organization.

Conversely, projects with greater complexity should have an organization that supports that complexity. A web service, for example, should generally provide clearer separation between application code, configuration, tests, and other concerns.

Evaluate the repository against the conventions of its specific language, framework, and project type rather than applying one universal folder structure to every repository.
