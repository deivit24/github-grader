Code Readability — is the infrastructure code clear to someone who must change it
during an incident?
Applies to HCL, YAML pipelines, and scripts alike.
  1.0  Consistent formatting throughout; resource and variable names state what the
       thing is and which environment it belongs to; values are parameterised rather
       than hardcoded; comments explain WHY a setting is what it is (a quota, a
       compliance control, a provider quirk).
  0.75 Clean and consistent; naming good; comments sparse but adequate.
  0.5  Readable but inconsistent: mixed naming conventions, magic values with no
       explanation, or comments that only restate the resource type.
  0.25 Hard to follow. Copy-pasted blocks that differ in unexplained ways, cryptic
       names, dead resources left commented out.
  0.0  Unreadable, or nothing but generated or vendored code.
Hardcoded region names, subscription IDs, or resource names repeated across files are
a readability failure, not a security one. Judge only the samples shown; if no
infrastructure code was sampled, score 0.0 and say so.
