README Quality — could an engineer safely run this against a real subscription?
An infrastructure README carries different weight to an application one: applying it
changes real cloud resources and costs money.
  1.0  States what it provisions, the prerequisites (provider versions, credentials,
       permissions), how state is configured, the required variables, how to plan and
       apply, and how to destroy or roll back.
  0.75 Clear overview and usage, missing one of state configuration, variables, or
       teardown.
  0.5  Says what the project is and little else; running it would require reading the
       code first.
  0.25 A title and a sentence, or unedited `terraform init` boilerplate.
  0.0  No README, or one with no useful information.
Documented inputs and outputs, or generated module documentation, count strongly in
favour. Deduct where the README describes resources the code does not create, and
note it as a concern.
