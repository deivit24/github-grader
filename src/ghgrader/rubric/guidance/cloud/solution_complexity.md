Solution Complexity — is this production infrastructure automation, or a sandbox?
Production-oriented concerns for this discipline: composable modules with versioned
inputs and outputs, remote state with locking, multiple environments promoted through
the same code, policy and compliance enforced in the pipeline, secrets and identity
handled without hardcoding, network topology and least-privilege access, drift
detection, rollback, and automated operational checks.
  1.0  Clearly production infrastructure: several of the above handled deliberately,
       with the pipeline and the code showing how change reaches an environment.
  0.75 Real infrastructure automation with at least one substantial concern handled
       well, such as reusable modules or a genuine multi-environment pipeline.
  0.5  Working automation of limited depth: a flat set of resources for one
       environment, or a pipeline that only builds and deploys one thing.
  0.25 A tutorial follow-along, a single resource definition, or a quickstart clone.
  0.0  A scaffold, a copied example, or nothing that would provision anything.
Judge the code, not the README's claims. A `modules/` directory with variables and
outputs, an `environments/` split, a backend configuration, and a workflow that runs
plan then apply are stronger evidence than any description. Note that infrastructure
repositories are often small by line count; size is not depth, and a compact,
well-composed module set can be more sophisticated than a sprawling one.
