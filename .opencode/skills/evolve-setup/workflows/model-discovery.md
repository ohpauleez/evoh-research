# Model discovery task

Use `asta evolve init TASK --template model-discovery --json`. The generated
candidate defines `expression(X, theta)` and `fit(X, y) -> theta`. Execute fits on
one regime and writes predictions; score computes error on an extrapolation
regime and reports per-group `instances`. The final must use a disjoint regime,
not a random reshuffle of development data.

Record the published baseline law with a citation, parameter bounds and data
generation/split seeds. Validate a constant predictor and a hard-coded training
lookup trap. A low development error alone does not establish a physical law.
For the full cross-tool chain (literature baseline, data analysis/AutoDiscovery,
disjoint held-out evaluation, and local Theorizer explanation), follow the
`model-discovery` workflow in asta-evolve:evolve-inspect.
