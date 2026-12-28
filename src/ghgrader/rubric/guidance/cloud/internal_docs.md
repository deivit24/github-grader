Comments & Internal Docs — are the moving parts documented where they are used?
For infrastructure this means variable and output descriptions, module-level
documentation, and notes explaining non-obvious configuration.
  1.0  Variables and outputs carry descriptions and types; modules document their
       purpose and interface; non-obvious settings are annotated with the reason.
  0.75 Key variables and modules documented; some explanatory comments.
  0.5  Occasional descriptions, inconsistently applied.
  0.25 Almost none, or only auto-generated stubs.
  0.0  No documentation of any kind in the sampled code.
A variable declared with a type and a description is documentation; one declared bare
is not. Generated module docs count in favour.
