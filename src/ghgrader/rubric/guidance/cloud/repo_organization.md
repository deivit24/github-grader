Repository Organization — does the layout suit an infrastructure repository?
Conventions that matter here: reusable code separated from environment-specific
configuration, a clear root module, variables and outputs declared rather than
inlined, and pipeline definitions kept with the code they deploy.
  1.0  Clean separation: `modules/` holding reusable components, per-environment
       configuration (`environments/`, `envs/`, or `*.tfvars`) kept apart from the
       modules, pipeline definitions versioned alongside, and a discoverable root.
  0.75 Conventional and sensible, with minor clutter or one odd placement.
  0.5  Some structure, but modules and environments are mixed, or configuration for
       several environments lives in one place with no clear boundary.
  0.25 Mostly flat: every resource in one or two files at the root, environments
       distinguished only by commented-out blocks or manual edits.
  0.0  No discernible structure.
Judge against what this KIND of repository needs. A single-purpose module correctly
does not need an `environments/` split; a platform repository does. A `.github/`
directory, a `Makefile`, or a `Taskfile` indicating repeatable local workflows counts
in favour.
