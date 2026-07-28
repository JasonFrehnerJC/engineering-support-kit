# Engineering Support Kit Guidance

Start with `docs/engineering-workflow.md`.

When working on this repository:

- preserve the boundary between stable contracts, project configuration, and
  client adapters;
- keep the core dependency-free unless an approved contract change says
  otherwise;
- add or update fixtures for every contract behavior change;
- do not introduce project names, private paths, ticket formats, company
  domains, or client-specific bindings into the core;
- treat generated and installed files as derived artifacts;
- and require explicit human review before engineering decisions or writes to a
  consuming project.

