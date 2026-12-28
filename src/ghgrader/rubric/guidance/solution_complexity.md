## Solution Complexity

Evaluate whether the project represents a **real, production-oriented system** or primarily a demo, exercise, or tutorial.

Look for production-oriented concepts such as:

* API orchestration
* Database migrations
* Asynchronous services
* Data lineage
* Authentication and authorization
* Retries and failure handling
* Background jobs
* Automated testing
* Deployment and infrastructure
* Other deliberate engineering concerns appropriate to the project's domain

### Scoring

**1.0: Excellent**
Clearly production-oriented. Several substantial engineering concerns are handled deliberately, with supporting evidence in the source code, configuration, and dependencies.

**0.75: Good**
A real, working application that goes beyond a basic demo, with at least one substantial technical concern handled well.

**0.5: Adequate**
A functional project that goes beyond a tutorial but has limited technical depth. Examples include straightforward CRUD applications, simple UIs, or thin API wrappers.

**0.25: Poor**
A small demo, exercise, coursework project, or similar project with limited evidence of production-oriented engineering.

**0.0: Very Poor**
A scaffold, tutorial followed largely verbatim, or empty starter project with little or no original engineering work.

### Evaluation Rule

Prioritize **evidence in the repository over claims in the README**.

Dependency manifests are particularly useful evidence. For example, the presence and use of a migration tool, task queue, testing framework, authentication library, or other production-oriented dependency can provide stronger evidence than README claims alone.

Do not award complexity points simply because a dependency is present. Look for evidence that the dependency or technology is actually used meaningfully in the project.

Judge complexity relative to the project's purpose. A small utility does not need the same production concerns as a web service or data pipeline, but it should demonstrate appropriate engineering depth for what it claims to be.
