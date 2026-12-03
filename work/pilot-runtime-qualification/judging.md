# Frozen independent judge protocol

Use the same immutable assignment-blinded packet for all three requested judge configurations. No tools, private grader outcome, reference solution or other judge assessment. Five dimensions 0–4; null with reason for insufficient evidence. Total is null if any component is null, otherwise the sum. Require cited packet evidence and uncertainty. One prompt plus at most one format repair within five minutes/16 primary steps. Record actual model/session variant and all failures. The same Sol family is used as one solver and one judge; fresh contexts do not establish independent errors. Solver style may still reveal authorship.

Packet policy: exact diff and complete changed source/config files; bounded first/last public trace extract with explicit omission marker. Refuse candidate overflow rather than hiding source bytes. Packet/model-assignment mapping and private grades remain evaluator-side.
